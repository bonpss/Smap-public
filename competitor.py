import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from mistralai.client.sdk import Mistral
from dotenv import load_dotenv
from typesafe_sdk import (
    Noul,
    TypeSafeAPIConnectionError,
    TypeSafeAPITimeoutError,
    TypeSafeClient,
    TypeSafeInternalServerError,
    TypeSafeRateLimitError,
)

from retry import build_retry, is_mistral_retryable, log_retry_attempt, mistral_json
from storage import (
    BATCH_TIMEOUT_MS,
    COMPETITOR_THRESHOLD,
    CURRENT_API_CALL_CONTEXT,
    INTERACTIVE_REQUEST,
    INTERACTIVE_TIMEOUT_MS,
    RETRY_INTERACTIVE_STOP,
    RETRY_INTERACTIVE_WAIT,
    get_by_subsectors,
    get_company_by_id,
    get_known_competitors,
    log_api_call,
    relationship_exists,
    save_link,
    save_relationships,
)

load_dotenv()

CHUNK_SIZE = 20
_retry = build_retry(
    is_mistral_retryable,
    wait_multiplier=2,
    wait_min=4,
    wait_max=60,
    stop_attempts=7,
    before_sleep=log_retry_attempt,
)
_CHUNK_PACING_SECONDS = 1.1

SYSTEM_PROMPT = """
These company pairs have already been filtered to share the same sector and subsector.
Your ONLY job is to determine if their descriptions confirm they are true competitors.
Judge each PAIR symmetrically — the score must be the same whichever company comes first.
Read the description field carefully and score based exclusively on what the product does,
who it serves, and what problem it solves.

Two companies are TRUE competitors ONLY if their descriptions show they:
1. Solve the exact same problem
2. Sell to the same type of customer
3. A customer would buy one INSTEAD OF the other

For each candidate assign a score:
- 0.9-1.0 : direct substitutes — a customer would choose one OR the other
- 0.75-0.89 : significant overlap, a customer might compare both
- below 0.75 : not competitors

Examples of NON-competitors despite shared subsector:
- An AI phone assistant (Sono) vs a CRM platform (Zero):
  different product, different buyer intent → score 0.2
- An LLM provider (Mistral) vs an AI governance tool (palma.ai):
  different layer in the stack → score 0.3
- A generic, individual-use tool for freelancers/small teams (e.g. an AI email
  assistant for Gmail) vs a governed enterprise platform with compliance/audit
  features targeting mid-to-large companies: different buyer (individual
  professional vs a compliance-conscious enterprise buying committee),
  different core value prop (personal convenience vs auditability/policy
  control) → NOT substitutes even if both are broadly "AI automation" →
  score 0.2-0.3. Company size/buyer sophistication implied by the description
  (individuals/startups vs mid-market/enterprise, self-serve vs governed
  rollout) is itself a strong signal of "different customer" — weigh it
  as heavily as the product category.

Examples of TRUE competitors:
- Two LLM providers (Anthropic vs Mistral):
  same product, same buyer → score 0.9
- Two IAM platforms targeting enterprise:
  same problem, same customer → score 0.85

Return ALL candidates with their id and score.
Return ONLY a JSON array of {id, score}. No explanation, no markdown.
""".strip()

_mistral: Mistral | None = None
_mistral_lock = threading.Lock()


def _client() -> Mistral:
    """Lazily create and cache a single Mistral client. Locked for the same reason
    as storage.py's _client(): main.py's ingest() now runs its synchronous pipeline
    (including compare() -> this function) via asyncio.to_thread(), so concurrent
    /api/ingest requests can race on the first call, each constructing a client.
    """
    global _mistral
    if _mistral is None:
        with _mistral_lock:
            if _mistral is None:
                _mistral = Mistral(os.environ["MISTRAL_API_KEY"], timeout_ms=BATCH_TIMEOUT_MS)
    return _mistral


@_retry
def _chat_json_core(timeout_ms: int, call_type: str, item_count: int | None, **kwargs):
    r = _client().chat.complete(timeout_ms=timeout_ms, **kwargs)
    usage = r.usage
    log_api_call(
        call_type,
        kwargs.get("model", "unknown"),
        usage.prompt_tokens or 0,
        usage.completion_tokens or 0,
        item_count=item_count,
    )
    return mistral_json(r.choices[0].message.content)


_chat_json_core_interactive = _chat_json_core.retry_with(
    wait=RETRY_INTERACTIVE_WAIT,
    stop=RETRY_INTERACTIVE_STOP,
)


def _chat_json(call_type: str = "competitor_score", item_count: int | None = None, **kwargs):
    if INTERACTIVE_REQUEST.get():
        return _chat_json_core_interactive(timeout_ms=INTERACTIVE_TIMEOUT_MS, call_type=call_type, item_count=item_count, **kwargs)
    return _chat_json_core(timeout_ms=BATCH_TIMEOUT_MS, call_type=call_type, item_count=item_count, **kwargs)


def _slim(company: dict) -> dict:
    """Keep only the fields the LLM needs — everything else is wasted tokens."""
    return {k: company.get(k) for k in ("id", "name", "description", "sectors", "subsectors")}


# Embedding pre-filter chantier (2026-09-01/02 conversation): score_candidates()
# sends EVERY same-sector/subsector candidate to mistral-large-latest in
# chunks of CHUNK_SIZE -- for a company in a dense subsector (100+ candidates
# isn't rare, some pools hit 150-170), that's several full chunk calls just to
# find the handful of real competitors. mistral-embed is ~15x cheaper per
# token than Large, so ranking candidates by embedding similarity first and
# only sending the top EMBEDDING_PREFILTER_CAP to the expensive step cuts the
# number of chunk calls without touching the scoring prompt/logic itself.
#
# Wired into compare() 2026-09-02 after validating against all 5885 saved
# competitors rows (pool > 40, both sides embedded): cap=40 would have wrongly
# excluded 587/4540 (13%) of already-validated relationships -- too aggressive.
# Full rank distribution: median true-match rank is 11, but the tail is long
# enough that cap=40 cuts into it; cap=100 keeps 99.1% (only 42 excluded, and
# those skew toward the 0.85 score floor -- the least confident tier already).
# Re-validate against the (by-then-larger) competitors table before ever
# lowering this further.
EMBEDDING_PREFILTER_CAP = 100


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def prefilter_by_embedding(
    company_embedding: list[float] | None,
    candidates: list[dict],
    cap: int = EMBEDDING_PREFILTER_CAP,
) -> list[dict]:
    """Rank candidates by embedding similarity to company_embedding and keep
    only the top `cap` -- unless there are already <= cap candidates, in which
    case nothing is filtered (no reason to add risk for a pool that was
    already going to fit in 1-2 chunk calls).

    A candidate with no embedding yet (backfill_embeddings.py hasn't reached
    it, or it predates this column) is always kept, never excluded on account
    of missing data -- this is a best-effort cost optimization, not a
    correctness filter, so an unscored candidate should fail open.
    """
    if not company_embedding or len(candidates) <= cap:
        return candidates

    scored, unscored = [], []
    for c in candidates:
        emb = c.get("embedding")
        if emb:
            scored.append((_cosine_similarity(company_embedding, emb), c))
        else:
            unscored.append(c)

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [c for _, c in scored[:cap]] + unscored


def _score_chunk(company: dict, chunk: list[dict]) -> list[dict]:
    payload = json.dumps(
        {"new_company": _slim(company), "candidates": [_slim(c) for c in chunk]},
        ensure_ascii=False,
    )
    raw = _chat_json(
        item_count=len(chunk),
        model="mistral-large-4",  # pinned: -latest got silently re-pointed to Large 4 on 2026-11-12
        reasoning_effort="low",  # Large 4 minimum; low/medium/high benchmark tracked in Chantiers
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": payload},
        ],
        response_format={"type": "json_object"},
    )
    if isinstance(raw, dict):
        raw = next((v for v in raw.values() if isinstance(v, list)), [])

    # Only accept scores for actual candidates, clamped to [0, 1]. Correlated
    # by id, not name -- two candidates in the same chunk could share a
    # display name (e.g. "Corma" at corma.io and corma.ai), and a name-keyed
    # lookup here would silently conflate them.
    id_to_name = {c["id"]: c["name"] for c in chunk}
    results = []
    for item in raw:
        if not isinstance(item, dict) or item.get("id") not in id_to_name:
            continue
        try:
            score = float(item.get("score", 0))
        except (TypeError, ValueError):
            continue
        results.append({"id": item["id"], "name": id_to_name[item["id"]], "score": min(max(score, 0.0), 1.0)})
    return results


def score_candidates(company: dict, candidates: list[dict]) -> list[dict]:
    """Score company against candidates, CHUNK_SIZE at a time.

    The pair score is symmetric: no separate reverse-direction call is needed.
    """
    results: list[dict] = []
    for i in range(0, len(candidates), CHUNK_SIZE):
        if i > 0:
            time.sleep(_CHUNK_PACING_SECONDS)
        results.extend(_score_chunk(company, candidates[i:i + CHUNK_SIZE]))
    return sorted(results, key=lambda r: r["score"], reverse=True)


def compare(new_company: dict) -> list[dict]:
    """Return all same-sector/subsector candidates with their competition score."""
    candidates = get_by_subsectors(
        new_company.get("subsectors") or [],
        new_company.get("sectors") or [],
        new_company.get("name"),
        new_company.get("sub_subsectors") or [],
        include_embedding=True,
        exclude_id=new_company.get("id"),
    )
    if not candidates:
        return []
    candidates = prefilter_by_embedding(new_company.get("embedding"), candidates)
    return score_candidates(new_company, candidates)


def save_competitors(company_a: dict, scored_results: list[dict]) -> list[dict]:
    """Save A↔B for pair scores >= COMPETITOR_THRESHOLD, skipping existing links.

    Returns list of {company_a_id, company_a, company_b_id, company_b, score} rows inserted.
    """
    a_id, a_name = company_a["id"], company_a.get("name")
    already_linked_ids = {c["id"] for c in get_known_competitors(a_id)}
    to_save = [
        r for r in scored_results
        if r["score"] >= COMPETITOR_THRESHOLD and r["id"] not in already_linked_ids
    ]
    return save_relationships(a_id, a_name, to_save)


def explore_transitive(company_a: dict, direct_competitors: list[dict]) -> list[dict]:
    """Discover A's indirect competitors via A's direct competitors' known relationships.

    For each direct competitor U of A, looks at U's known competitors X.
    If A↔X not yet linked AND X shares sector+subsector with A → scores A vs X.
    direct_competitors: rows returned by save_competitors (carrying company_b_id/company_b).
    Returns list of newly saved {company_a_id, company_a, company_b_id, company_b, score} rows.
    """
    a_id = company_a["id"]
    a_sectors = set(company_a.get("sectors") or [])
    a_subsectors = set(company_a.get("subsectors") or [])
    a_sub_subsectors = set(company_a.get("sub_subsectors") or [])

    seen_ids = {c["company_b_id"] for c in direct_competitors}
    seen_ids.add(a_id)

    x_candidates = []
    for u in direct_competitors:
        for x in get_known_competitors(u["company_b_id"]):
            x_id = x["id"]
            if x_id in seen_ids:
                continue
            seen_ids.add(x_id)

            if relationship_exists(a_id, x_id) or relationship_exists(x_id, a_id):
                continue

            x_data = get_company_by_id(x_id)
            if not x_data:
                continue

            x_sectors = set(x_data.get("sectors") or [])
            x_subsectors = set(x_data.get("subsectors") or [])
            x_sub_subsectors = set(x_data.get("sub_subsectors") or [])

            sector_match = bool(a_sectors & x_sectors)
            subsector_match = bool(a_subsectors & x_subsectors)
            sub_sub_match = not a_sub_subsectors or bool(a_sub_subsectors & x_sub_subsectors)

            if sector_match and subsector_match and sub_sub_match:
                x_candidates.append(x_data)

    if not x_candidates:
        return []

    results = score_candidates(company_a, x_candidates)
    return save_competitors(company_a, results)


# ── Jev client (TypeSafe) ───────────────────────────────────────────────────
# Shared by the multi-question link scorer below and by pipeline_v3.py
# (classification), which imports _jev_client/_is_typesafe_retryable.

_JEV_MAX_CONCURRENCY = 10  # Jev has no batching (measured: ~0.33s/pair
                           # sequential) -- concurrency limit chosen conservatively;
                           # no documented TypeSafe rate limit to size it against.

_typesafe: TypeSafeClient | None = None
_typesafe_lock = threading.Lock()


def _jev_client() -> TypeSafeClient:
    """Lazily create and cache a single TypeSafeClient -- same singleton-with-
    lock pattern as _client() above, needed for the same reason (concurrent
    /api/ingest requests can race on the first call).
    """
    global _typesafe
    if _typesafe is None:
        with _typesafe_lock:
            if _typesafe is None:
                _typesafe = TypeSafeClient(api_key=os.environ["TYPESAFE_API_KEY"])
    return _typesafe


def _is_typesafe_retryable(exc: BaseException) -> bool:
    """Transient TypeSafe API failures only -- same scoping as is_mistral_retryable
    above (connection drops, timeouts, rate limits, 5xx are worth retrying;
    a bad request or validation error would just fail again identically).
    """
    return isinstance(exc, (
        TypeSafeAPIConnectionError,
        TypeSafeAPITimeoutError,
        TypeSafeRateLimitError,
        TypeSafeInternalServerError,
    ))


_jev_retry = build_retry(
    _is_typesafe_retryable,
    wait_multiplier=2, wait_min=4, wait_max=60, stop_attempts=5,
)


def _jev_state(company_a: dict, company_b: dict) -> str:
    return (
        f"Company A: {company_a['name']}\n"
        f"Description: {company_a.get('description') or '(no description available)'}\n\n"
        f"Company B: {company_b['name']}\n"
        f"Description: {company_b.get('description') or '(no description available)'}"
    )


# ── Multi-question link scorer (2026-09-25) ──────────────────────────────────
# Replaced the single yes/no "are they competitors?" question (the "noul"
# scorer, retired 2026-10-25) for new ingestions. Built with the owner on
# 41 hand-judged pairs: the single question was a good filter (every "no" was
# below 0.15) but couldn't separate a real competitor from an adjacent player
# and was asymmetric (A-vs-B and B-vs-A often disagreed). Jev is reliable on
# concrete questions, so a pair is judged on several, asked in both directions
# and averaged. A fourth question, "substitute", was added on 2026-10-07: it
# rides along in the same system_one call (so it costs ~75 extra input tokens
# per direction, not an extra call) and is answered and stored for every pair,
# but only rule C below reads it. The rule in place:
#   related  if same core problem >= LINK_PROBLEM_MIN
#            or (both in DEEP_TECH_SECTORS and same core technology race >= LINK_TECH_RACE_MIN)
#   linked   if related and same scope/segment/stage >= DIRECT_SCOPE_MIN
# The technology race only counts in deep tech (owner's rule: in business
# software nearly everyone "does AI" -- it linked a German accounting tool to
# fund administrators). A geography question and a second "proche" link level
# were tried and dropped by the owner on 2026-09-25: only direct links are
# stored.

LINK_PROBLEM_MIN = 0.35
LINK_TECH_RACE_MIN = 0.55
DIRECT_SCOPE_MIN = 0.4
LINK_SCORER = "jev_links"

# ── Rule C (2026-10-07, behind COMPETITOR_LINK_RULE=c) ───────────────────────
# The rule above leaves 42% of compspro with no competitor shown (1379/3309,
# measured on prod 2026-10-07). The 2026-09-28 diagnostic found the cause is
# not pool size (median pool is 24 candidates, and only 34 of the 1368
# linkless startups have an empty pool) but the "scope" question: it stacks
# five conditions (suite vs point solution, component vs product, customer
# size, industry, stage) and rejects pairs that do share the problem.
#
# Rule C drops scope to a weak sanity check and asks instead whether a
# customer would pick one INSTEAD OF the other:
#   linked if problem >= LINK_PROBLEM_MIN and scope >= RULE_C_SCOPE_MIN
#          and substitute >= RULE_C_SUBSTITUTE_MIN
#
# Made the default on 2026-10-07 after the owner judged 10 pairs where C and
# the previous rule disagree. On the 60 judged pairs the candidate pool can
# still produce, counting his verdicts:
#   rule in place   8/20 real competitors linked, 2/23 "adjacent", 0/17 "no"
#   C >= 0.65      15/20                          7/23                0/17
# So C roughly doubles the true links found, and the share of displayed links
# he calls real competitors falls from 80% to 68%. Neither rule ever links a
# pair he judged "no" until substitute drops to 0.55, where three appear --
# hence 0.65 rather than 0.60, which sits one step from that cliff while Jev
# moves ~3% of near-threshold answers between identical runs.
#
# What C does NOT do (measured on a 50-startup dry run, 2026-10-07): it does
# not reach the startups with no competitor at all. 14 of the 16 linkless
# startups in that sample stay linkless under C, because no candidate in their
# pool shares their problem (8 of them: the pool's best "problem" answer is
# 0.04-0.25) or is a substitute (the other 6: substitute tops out at 0.30-0.52).
# That is a candidate-pool limit, not a rule limit -- don't expect a threshold
# to fix it.
#
# Alternatives already tested and beaten by C (don't retry them): a weighted
# score over the answers, and the "Choice/portal" prototype keyed on product
# type. The technology-race escape hatch is NOT part of C: C was measured
# without it, so adding it here would make the measurement meaningless.
RULE_C_SCOPE_MIN = 0.2
RULE_C_SUBSTITUTE_MIN = 0.65
DEEP_TECH_SECTORS = {
    "AI & Machine Learning", "Quantum Computing", "SpaceTech", "Energy", "CleanTech", "Life Sciences",
    "Robotics", "Hardware", "Aerospace & Defense",
}

LINK_QUESTIONS = {
    "problem": Noul(
        instructions="Do Company A and Company B solve the same core problem for their customers?",
        criteria={"true": "Their products address the same core problem or job to be done.",
                  "false": "They address different problems, even if the field or buzzwords are similar."}),
    "tech_race": Noul(
        instructions="Are Company A and Company B building the same kind of core technology, even if they sell it to different customers?",
        criteria={"true": "Same core technology or research race (e.g. both build world models, both build small modular reactors).",
                  "false": "Different core technologies."}),
    "scope": Noul(
        instructions="Do Company A and Company B sell a product of the same scope, at the same stage, to the same customer segment?",
        criteria={"true": ("Same scope and segment: neither is a broader suite or a narrower subset of the other, "
                           "neither is a component or building block the other could use, both sell a product today, "
                           "and they target the same size and type of customer."),
                  "false": ("Different scope or segment: horizontal vs vertical, suite vs point solution, managed "
                            "service vs underlying engine, research lab vs commercial product, or different customer "
                            "size or industry.")}),
    "substitute": Noul(
        instructions="Could a customer pick Company A INSTEAD OF Company B to get the job done?",
        criteria={"true": ("The two products are alternatives for the same purchase: a customer evaluating one "
                           "could buy the other instead and stop there."),
                  "false": ("They are complementary or they stack: a customer could buy both, one feeds or sits on "
                            "top of the other (e.g. a SIEM and an AI SOC agent, synthetic data generation and data "
                            "annotation), or they are bought by different teams for different purposes.")}),
}


def active_link_rule() -> str:
    """COMPETITOR_LINK_RULE: "c" (default since 2026-10-07, rule C below) or
    "current" (the previous three-question rule, kept for rollback). Read on
    every call, so setting the variable and restarting rolls back without a
    deploy."""
    value = os.environ.get("COMPETITOR_LINK_RULE", "c").strip().lower()
    return value if value in ("current", "c") else "c"


def decide_link(avg: dict, deep_tech: bool = False, rule: str | None = None) -> str | None:
    """"direct" or None from the averaged answers (see above).
    deep_tech: both companies' primary sector is in DEEP_TECH_SECTORS -- only
    read by the "current" rule; C has no technology-race clause.
    rule: "current" or "c", defaulting to active_link_rule()."""
    if (rule or active_link_rule()) == "c":
        return "direct" if (
            avg.get("problem", 0) >= LINK_PROBLEM_MIN
            and avg.get("scope", 0) >= RULE_C_SCOPE_MIN
            and avg.get("substitute", 0) >= RULE_C_SUBSTITUTE_MIN
        ) else None
    same_problem = avg.get("problem", 0) >= LINK_PROBLEM_MIN
    same_race = deep_tech and avg.get("tech_race", 0) >= LINK_TECH_RACE_MIN
    if (same_problem or same_race) and avg.get("scope", 0) >= DIRECT_SCOPE_MIN:
        return "direct"
    return None


def _is_deep_tech(company: dict) -> bool:
    return bool(company.get("sectors")) and company["sectors"][0] in DEEP_TECH_SECTORS


@_jev_retry
def _assess_direction(company_a: dict, company_b: dict) -> dict:
    response = _jev_client().system_one(state=_jev_state(company_a, company_b), questions=LINK_QUESTIONS)
    log_api_call("competitor_link_jev", response.model,
                 response.usage.input_tokens or 0, response.usage.output_tokens or 0, item_count=1)
    return {k: response.answers[k].noul for k in LINK_QUESTIONS}


def assess_pair(company_a: dict, candidate: dict, call_ctx: dict | None = None) -> dict:
    """Both directions, averaged -> {id, name, link_type, score, assessment}.
    call_ctx: assess_pair runs in a ThreadPoolExecutor worker (compare_links),
    and a plain ThreadPoolExecutor does NOT propagate contextvars into its
    workers. compare_links reads CURRENT_API_CALL_CONTEXT once in the calling
    thread and passes it here, so log_api_call() keeps its ingestion_queue_id
    attribution (each worker has its own Context, so this can't leak).
    score (the edge weight in the graph) is the averaged "same problem"."""
    if call_ctx is not None:
        CURRENT_API_CALL_CONTEXT.set(call_ctx)
    a_to_b = _assess_direction(company_a, candidate)
    b_to_a = _assess_direction(candidate, company_a)
    avg = {k: round((a_to_b.get(k, 0.0) + b_to_a.get(k, 0.0)) / 2, 4) for k in set(a_to_b) | set(b_to_a)}
    return {
        "id": candidate["id"], "name": candidate["name"],
        "link_type": decide_link(avg, deep_tech=_is_deep_tech(company_a) and _is_deep_tech(candidate)),
        "score": avg.get("problem", 0.0),
        "assessment": {**avg, "a_to_b": a_to_b, "b_to_a": b_to_a},
    }


def compare_links(new_company: dict) -> list[dict]:
    """Assess new_company against its whole candidate pool (same
    get_by_subsectors pool as the older scorers), in parallel. Every pool
    candidate is assessed, so the transitive second-degree exploration of the
    older path is not needed: its candidates already had to share a sector
    and a subsector with the company, i.e. they are in this pool.
    """
    candidates = get_by_subsectors(
        new_company.get("subsectors") or [],
        new_company.get("sectors") or [],
        new_company.get("name"),
        new_company.get("sub_subsectors") or [],
        exclude_id=new_company.get("id"),
    )
    if not candidates:
        return []
    call_ctx = CURRENT_API_CALL_CONTEXT.get()
    results = []
    failures = []
    with ThreadPoolExecutor(max_workers=_JEV_MAX_CONCURRENCY) as pool:
        futures = {pool.submit(assess_pair, new_company, c, call_ctx): c for c in candidates}
        for future in as_completed(futures):
            try:
                results.append(future.result())
            except Exception as exc:
                # One pair that still fails after the retry must not throw
                # away every other (already paid) pair: log it and keep going.
                cand = futures[future]
                failures.append(exc)
                print(
                    f"  [Jev] link pair skipped: {new_company.get('name')!r} vs "
                    f"{cand.get('name')!r} (id={cand.get('id')}) -- {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
    if failures and not results:
        # Every pair failed: a total outage, keep it visible to the caller.
        raise failures[0]
    if failures:
        print(f"  [Jev] {len(failures)}/{len(candidates)} link pairs failed for "
              f"{new_company.get('name')!r}; saving the other {len(results)}", file=sys.stderr)
    return sorted(results, key=lambda r: (r["link_type"] is None, -r["score"]))


def save_links(company_a: dict, results: list[dict]) -> list[dict]:
    """Store every linked result via storage.save_link -- inserted, or
    refreshed if the pair already has a row. Unlinked pairs are not written,
    and existing links are never deactivated here: cleaning old links is the
    job of the full recompute."""
    saved = []
    for r in results:
        if not r["link_type"]:
            continue
        action = save_link(company_a["id"], company_a.get("name"), r["id"], r["name"],
                           r["link_type"], r["score"], r["assessment"], LINK_SCORER)
        saved.append({**r, "action": action})
    return saved
