import contextvars
import hashlib
import json
import math
import os
import random
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
import httpx
from postgrest.exceptions import APIError
from supabase import create_client
from supabase.lib.client_options import SyncClientOptions
from dotenv import load_dotenv
from tenacity import stop_after_attempt, wait_exponential

from native_names import different_company
from pricing import compute_cost_usd
from retry import build_retry
import taxonomy as _taxonomy_v1
import taxonomy_v3 as _taxonomy_v3

load_dotenv()

# Minimum pair score for two companies to be saved as competitors.
# Validation showed 0.75-0.84 pairs are mostly false positives; 0.85+ all held up.
#
# MISTRAL-SCALE ONLY. This constant governs the legacy Mistral scoring path
# (competitor.py::score_candidates/save_competitors, used by
# backfill_competitors.py, no longer called from main.ingest()) and
# save_relationships()'s default `threshold` param below. Jev's link scorer
# (competitor.compare_links) does not use a score threshold: see decide_link().
COMPETITOR_THRESHOLD = 0.85

# Set by main.ingest(url, interactive=...) for the duration of a single ingest,
# read by competitor.py and extractor.py to pick a tighter Mistral retry/timeout
# budget than the batch/backfill scripts use. Since Story 6.1, no live caller
# passes interactive=True anymore -- the CLI and the web UI's background worker
# both pass False -- so this currently always reads as False in production;
# the flag/budget stay available for a future synchronous caller. Lives here
# (not in main.py) because both competitor.py and extractor.py already import
# from storage.py -- main.py importing back from either would be circular.
# asyncio.to_thread() propagates the calling coroutine's contextvars.Context into
# the worker thread, so a flag set in ingest() before its to_thread() call is
# visible inside _ingest_sync() -> extract()/compare() with no parameter threaded
# through every intermediate function signature.
INTERACTIVE_REQUEST: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "interactive_request", default=False
)

# Set by main.ingest() for the duration of a single ingest (same asyncio.to_thread
# propagation as INTERACTIVE_REQUEST above), read by log_api_call() below so every
# Mistral call site in extractor.py/competitor.py/embeddings.py can attribute its
# cost to the right ingestion_queue row without an extra parameter threaded through
# every function signature. {"ingestion_queue_id": int | None, "label": str} --
# label is the url (known before the startup's name is), a fallback for reading
# raw api_call_log rows with no ingestion_queue_id, not used by the dashboard's
# aggregation itself. None (the default) for any call made outside main.ingest() --
# a backfill/fix-up script importing these modules directly -- log_api_call()
# still logs the call, just with ingestion_queue_id=None.
CURRENT_API_CALL_CONTEXT: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "current_api_call_context", default=None
)

# Shared interactive-vs-batch Mistral retry/timeout config, read by both
# competitor.py's and extractor.py's chat-call dispatch (Story 5.2). Defined once
# here rather than duplicated per module, so a future budget tuning can't be
# applied to one file and silently miss the other. The batch-side wait/stop
# numbers stay local to each module (competitor.py's/extractor.py's own
# build_retry(...) calls) -- only the
# *construction pattern* is shared (retry.py, Story 5.3), not these numbers.
RETRY_INTERACTIVE_WAIT = wait_exponential(multiplier=2, min=4, max=20)
RETRY_INTERACTIVE_STOP = stop_after_attempt(3)
BATCH_TIMEOUT_MS = 120_000
INTERACTIVE_TIMEOUT_MS = 30_000

# Same rationale as competitor.py's Mistral retry: transient connection-level
# failures (e.g. RemoteProtocolError from a dropped HTTP/2 stream) shouldn't
# abort a whole ingest run -- retry them instead. Scoped to GET/HEAD only (see
# _execute below) on the general "only retry idempotent requests" principle --
# NOT because it mirrors postgrest-py's own retry: the installed postgrest-py
# (2.30.1) retries a different failure class entirely (HTTP 503/520 responses,
# not httpx.TransportError), and its own idempotency check has a bug (compares
# against the literal string "HTTP", not "HEAD" -- verified in
# postgrest/base_request_builder.py:102), so it doesn't actually retry HEAD
# either. Coincidentally similar scoping, unrelated mechanism.
_retry = build_retry(
    lambda exc: isinstance(exc, httpx.TransportError),
    wait_multiplier=1, wait_min=2, wait_max=20, stop_attempts=5,
)


@_retry
def _execute_retryable(query):
    return query.execute()


def _execute(query):
    """Run a postgrest query. Retries transient httpx.TransportError, but only for
    idempotent (GET/HEAD) requests -- a write (POST/PATCH/DELETE) is not retried.

    Retrying a write risks a silent duplicate: httpx.RemoteProtocolError (a
    TransportError subtype) can fire after the server already committed the
    request but before the response was read back -- an "in-doubt write". Since
    quality_review_log deliberately has no unique constraint on
    (review_type, subject) (history, not dedup -- see Story 1.1), a retried
    duplicate insert would be silently indistinguishable from a real one. A
    visible failure the caller can re-run manually is safer than that.
    """
    if query.request.http_method in ("GET", "HEAD"):
        return _execute_retryable(query)
    return query.execute()

# quality_review_log contract (AD-4, AD-7): review_type is a small, fixed,
# application-validated vocabulary -- not a DB enum, so scraping_diagnostic's
# still-evolving failure-type verdicts aren't blocked by a premature schema constraint.
# See ARCHITECTURE-SPINE.md AD-1/AD-2/AD-4/AD-7/AD-8 for the full rationale.
_KNOWN_REVIEW_TYPES = {"taxonomy_split", "scraping_diagnostic", "redundant_uncategorized_cleanup", "empty_subsectors_backfill"}
_TAXONOMY_SPLIT_VERDICTS = {"isolated mis-tag", "structural gap", "scraping artifact", "ambiguous"}
# Union of the v1 (taxonomy.py) and v3 subsector names on purpose, even with the
# v1 classifier retired: quality_review_log rows of type taxonomy_split written
# under v1 carry v1 subsector names, and get_quality_reviews() validates its
# subject filter against this set on the read path too.
_TAXONOMY_SUBSECTORS = {
    sub for tax in (_taxonomy_v1.TAXONOMY, _taxonomy_v3.TAXONOMY) for sector_subs in tax.values() for sub in sector_subs
}


# Admission categories that keep a company out of the graph, search results and
# competitor pools (admission.py; migration 021). Rows are kept, never deleted.
REFUSED_ADMISSIONS = frozenset({"agency", "non_tech", "forbidden", "fraudulent"})


def is_admitted(row: dict) -> bool:
    """False for companies refused by the admission gate. Rows not assessed
    yet (admission NULL) count as admitted."""
    return row.get("admission") not in REFUSED_ADMISSIONS


_supabase = None
_supabase_lock = threading.Lock()


def _client():
    """Lazily create and cache a single Supabase client. Locked because
    graph_app.py's sync route handlers run concurrently in Starlette's thread
    pool -- without the lock, two threads racing on the very first call could
    each construct a client, one silently discarded. httpx.Client itself is
    documented thread-safe, so the cached client is safe to share once built;
    only the lazy-init check+set needed synchronizing.
    """
    global _supabase
    if _supabase is None:
        with _supabase_lock:
            if _supabase is None:
                key = os.environ.get("SUPABASE_SERVICE_KEY") or os.environ["SUPABASE_KEY"]
                _supabase = create_client(os.environ["SUPABASE_URL"], key,
                                          options=SyncClientOptions(httpx_client=_http1_client()))
    return _supabase


def _http1_client() -> httpx.Client:
    """The HTTP client every Supabase call goes through: HTTP/1.1, not postgrest-py's default HTTP/2.

    postgrest-py multiplexes the whole process (page requests, ingestion worker, Jev threads) over ONE HTTP/2
    connection. When Supabase's edge ends it (GOAWAY -- journald shows `ConnectionTerminated error_code:1`),
    every in-flight stream dies at once with httpx.RemoteProtocolError "Server disconnected": a 500 on
    /api/search, a lost api_call_log row per concurrent Jev call, and a funding publish that wrote nothing
    (6 startups' rounds missing, Oct 2026). Over a pool of HTTP/1.1 keep-alive connections a dropped
    connection takes down only its own request. Timeout matches postgrest's DEFAULT_POSTGREST_CLIENT_TIMEOUT."""
    return httpx.Client(http2=False, timeout=httpx.Timeout(120.0), follow_redirects=True,
                        limits=httpx.Limits(max_connections=20, max_keepalive_connections=10,
                                            keepalive_expiry=30.0))


def normalize_domain(url: str) -> str:
    """Extract and normalize just the domain from a URL: strip scheme, userinfo,
    path, query, port, IPv6 brackets, and leading www.; lowercase. AD-8 -- the
    one place domain normalization happens, so quality_review_log lookups never
    silently miss an entry because two URLs of the same site (e.g. with
    different paths, or one missing a scheme) produce different subjects.
    Uses urlparse().hostname (not .netloc) so userinfo/port/IPv6 are stripped
    correctly rather than hand-rolled -- .netloc alone mishandles all three.
    """
    url = url.strip()
    if url.startswith("//"):
        # Protocol-relative ("//example.com/path") -- prepending "https://" would
        # produce "https:////..." (a malformed URL whose .hostname is None); only
        # the scheme itself is missing here, not the "//" authority marker.
        url = "https:" + url
    elif not re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://", url):
        # Checks whether url STARTS WITH a scheme, not whether "://" appears
        # anywhere in it -- a scheme-less URL with a redirect/next-URL query
        # param (e.g. "example.com/path?redirect=http://other.com") contains
        # "://" but isn't itself schemed, and "://" not in url would wrongly
        # skip prepending "https://", leaving urlparse() unable to find a host.
        url = "https://" + url
    netloc = urlparse(url).hostname or ""
    if netloc.startswith("www."):
        netloc = netloc[len("www."):]
    # Strip a trailing "." (valid absolute-FQDN DNS notation, e.g. "example.com.")
    # so it normalizes identically to "example.com".
    return netloc.rstrip(".")


def _normalize_subject(review_type: str, subject: str) -> str:
    """Normalize/validate `subject` per review_type's identifier contract (AD-4,
    AD-7). Shared by the write path (_validate_review -> save_quality_review)
    and the read path (get_quality_reviews) so the two can't drift into two
    independently-maintained copies of the same contract (Story 5.3).

    Returns the normalized subject. Raises ValueError on any violation.
    No I/O -- safe to unit test without a Supabase connection.
    """
    if review_type == "taxonomy_split":
        # Exact subsector match, no normalization -- deliberately opposite
        # leniency from scraping_diagnostic below: these are different kinds
        # of identifier (a closed taxonomy vocabulary vs. a free-form URL).
        if subject not in _TAXONOMY_SUBSECTORS:
            raise ValueError(f"subject must be an exact TAXONOMY subsector name for taxonomy_split, got {subject!r}")
        return subject

    if review_type in ("redundant_uncategorized_cleanup", "empty_subsectors_backfill"):
        # subject is a compspro startup name, not a domain -- no normalization
        if not subject or not subject.strip():
            raise ValueError("subject must not be blank")
        return subject.strip()

    # scraping_diagnostic: subject is a normalized domain, verdict is free text (AD-4)
    normalized = normalize_domain(subject)
    if not normalized:
        raise ValueError(f"could not extract a domain from subject: {subject!r}")
    return normalized


def _validate_review(review_type: str, subject: str, verdict: str) -> str:
    """Validate the quality_review_log write contract (AD-4, AD-7).

    Returns the normalized subject. Raises ValueError on any violation.
    No I/O -- safe to unit test without a Supabase connection.
    """
    if review_type not in _KNOWN_REVIEW_TYPES:
        raise ValueError(f"Unknown review_type: {review_type!r}. Must be one of {sorted(_KNOWN_REVIEW_TYPES)}")

    if not verdict or not verdict.strip():
        raise ValueError("verdict must not be blank")

    subject = _normalize_subject(review_type, subject)

    if review_type == "taxonomy_split" and verdict not in _TAXONOMY_SPLIT_VERDICTS:
        raise ValueError(f"verdict must be one of {sorted(_TAXONOMY_SPLIT_VERDICTS)} for taxonomy_split, got {verdict!r}")

    return subject


def save_quality_review(
    review_type: str,
    subject: str,
    verdict: str,
    source_snapshot: dict | None = None,
    resolution: str | None = None,
    notes: str | None = None,
) -> dict:
    """Insert a row into quality_review_log. Validates the review_type/subject/verdict
    contract before touching the database (AD-4, AD-7) -- extends the single Supabase
    access point in this module (AD-1, AD-2).
    """
    subject = _validate_review(review_type, subject, verdict)

    payload = {"review_type": review_type, "subject": subject, "verdict": verdict}
    if source_snapshot is not None:
        payload["source_snapshot"] = source_snapshot
    if resolution is not None:
        payload["resolution"] = resolution
    if notes is not None:
        payload["notes"] = notes

    client = _client()
    response = _execute(client.table("quality_review_log").insert(payload))
    return response.data[0] if response.data else {}


def get_quality_reviews(review_type: str, subject: str | None = None) -> list[dict]:
    """Query quality_review_log by review_type (+ optional subject, normalized
    the same way as writes). Validates review_type/subject as strictly as the
    write path (AD-7) -- a typo here should raise, not silently return [].
    """
    if review_type not in _KNOWN_REVIEW_TYPES:
        raise ValueError(f"Unknown review_type: {review_type!r}. Must be one of {sorted(_KNOWN_REVIEW_TYPES)}")

    if subject is not None:
        subject = _normalize_subject(review_type, subject)

    client = _client()
    query = client.table("quality_review_log").select("*").eq("review_type", review_type)
    if subject is not None:
        query = query.eq("subject", subject)
    return _execute(query).data or []


def _fine_subsector_own_labels(
    sectors: list[str], subsectors: list[str], own_sub_subsectors: list[str]
) -> dict[str, set[str]]:
    """Subsectors in `subsectors` that TAXONOMY further breaks into
    sub_subsectors for at least one of `sectors` ("fine" subsectors), mapped
    to the subset of `own_sub_subsectors` that belongs to each -- an empty
    set means the subsector is fine but nothing survived step2c's confidence
    threshold for it. Subsectors with no sub_subsectors defined anywhere in
    TAXONOMY are absent from the result entirely (not "fine").

    Reads TAXONOMY dynamically -- no subsector name is hardcoded, so this
    keeps working as the taxonomy grows new fine-grained subsectors.
    """
    own = set(own_sub_subsectors or [])
    result: dict[str, set[str]] = {}
    for sub in subsectors:
        defined: set[str] = set()
        for sec in sectors:
            defined |= set(_taxonomy_v3.TAXONOMY.get(sec, {}).get(sub, []))
        if defined:
            result[sub] = own & defined
    return result


_CANDIDATE_POOL_CAP = 100


def _cap_candidate_pool(candidates: list[dict], query_subsectors: list[str], startup_name: str) -> list[dict]:
    """Cap an oversized candidate pool at _CANDIDATE_POOL_CAP, keeping the
    candidates that share the most subsectors with the querying startup.

    Ties at the cap boundary are broken with a Random seeded on startup_name
    (not unseeded randomness) so re-running the same startup's ingestion/
    reprocess always yields the same kept set.
    """
    if len(candidates) <= _CANDIDATE_POOL_CAP:
        return candidates

    qs = set(query_subsectors)
    scored = [(len(set(c.get("subsectors") or []) & qs), c) for c in candidates]
    scored.sort(key=lambda pair: pair[0], reverse=True)

    boundary_score = scored[_CANDIDATE_POOL_CAP - 1][0]
    kept = [c for score, c in scored if score > boundary_score]
    tied = [c for score, c in scored if score == boundary_score]
    remaining_slots = _CANDIDATE_POOL_CAP - len(kept)

    # Sort tied candidates by name first so the sample doesn't depend on the
    # DB's (arbitrary) row order, then sample deterministically off a seed
    # tied to the querying startup.
    tied_sorted = sorted(tied, key=lambda c: c.get("name") or "")
    rng = random.Random(startup_name)
    kept.extend(rng.sample(tied_sorted, remaining_slots))

    print(f"[get_by_subsectors] candidate pool cap activated for {startup_name!r}: {len(candidates)} -> {len(kept)}")
    return kept


def get_by_subsectors(
    subsectors: list[str],
    sectors: list[str],
    exclude_name: str,
    sub_subsectors: list[str] = [],
    exclude_id: str | None = None,
) -> list[dict]:
    """Return rows from compspro overlapping both subsectors AND sectors.

    For "fine" subsectors -- ones TAXONOMY further breaks into sub_subsectors,
    e.g. "Productivity Tools" -- matching is tightened per subsector:
    - if the querying startup has its own sub_subsectors for that fine
      subsector, a candidate must share at least one of them via that same
      subsector to count as a match through it. A candidate with an empty
      sub_subsectors list no longer gets a free pass just because it has
      none (that was letting through e.g. Fluidstack/Rad AI/Garner Health --
      sharing "Productivity Tools" with Freestyle but nothing else -- as
      false-positive competitor candidates).
    - if the querying startup itself has no sub_subsectors for that fine
      subsector (nothing survived step2c), that subsector contributes no
      candidates at all until the startup is reprocessed with a real
      sub_subsector -- chosen policy is to exclude rather than fall back to
      the full subsector pool.

    Subsectors with no sub_subsectors defined in TAXONOMY (the majority) are
    unaffected -- matching stays at the subsector level, exactly as before.

    exclude_id, when given, excludes the querying startup by compspro.id
    instead of by name -- two startups can legitimately share a display name
    (e.g. "Corma" at corma.io and corma.ai), so a name-based exclude would
    wrongly hide a real candidate. exclude_name is still required (used by
    _cap_candidate_pool's deterministic tie-break seed) and is the fallback
    exclusion key for callers that don't yet have an id (backfill_competitors.py).
    """
    if not subsectors or not sectors:
        return []
    client = _client()
    columns = "id, name, sectors, subsectors, sub_subsectors, description, admission"
    query = (
        client.table("compspro")
        .select(columns)
        .overlaps("sectors", sectors)
        .overlaps("subsectors", subsectors)
    )
    query = query.neq("id", exclude_id) if exclude_id is not None else query.neq("name", exclude_name)
    rows = [r for r in (_execute(query).data or []) if is_admitted(r)]

    fine_own = _fine_subsector_own_labels(sectors, subsectors, sub_subsectors)
    if not fine_own:
        return _cap_candidate_pool(rows, subsectors, exclude_name)

    coarse_subsectors = set(subsectors) - set(fine_own)

    kept = []
    for r in rows:
        r_subsectors = set(r.get("subsectors") or [])
        if r_subsectors & coarse_subsectors:
            kept.append(r)
            continue
        r_sub_subs = set(r.get("sub_subsectors") or [])
        for sub, own_labels in fine_own.items():
            if not own_labels or sub not in r_subsectors:
                continue
            if own_labels & r_sub_subs:
                kept.append(r)
                break
    return _cap_candidate_pool(kept, subsectors, exclude_name)


def get_known_competitors(company_id: str) -> list[dict]:
    """Return [{id, name}, ...] for every company linked to company_id in
    competitors (either direction) -- keyed by company_a_id/company_b_id,
    never the company_a/company_b name-text columns (two unrelated startups
    can share a display name, e.g. "Corma" at corma.io and corma.ai)."""
    client = _client()
    as_a = _execute(client.table("competitors").select("company_b_id, company_b").eq("company_a_id", company_id))
    as_b = _execute(client.table("competitors").select("company_a_id, company_a").eq("company_b_id", company_id))
    return (
        [{"id": r["company_b_id"], "name": r["company_b"]} for r in (as_a.data or []) if r["company_b_id"] is not None]
        + [{"id": r["company_a_id"], "name": r["company_a"]} for r in (as_b.data or []) if r["company_a_id"] is not None]
    )


def get_startup_funding_rounds(startup_id: str) -> list[dict]:
    """Every non-retracted funding round for one startup, for the reroll review panel to offer as a real
    'update this round' choice instead of defaulting every candidate round to 'new' (which silently
    duplicated an identical round, 2026-11-05)."""
    client = _client()
    rows = _execute(client.table("funding_rounds")
                    .select("id, round_type, amount, amount_raw, currency, announced_date, confidence, status")
                    .eq("startup_id", startup_id).is_("retracted_at", "null")
                    .order("announced_date", desc=True)).data or []
    return rows


def get_company_by_id(company_id: str) -> dict | None:
    """Fetch a single startup's data from compspro by id -- unambiguous even
    when two rows share a display name."""
    client = _client()
    response = _execute(
        client.table("compspro")
        .select("id, name, sectors, subsectors, sub_subsectors, description, website, flaticon_url, domain")
        .eq("id", company_id)
        .limit(1)
    )
    return response.data[0] if response.data else None


def relationship_exists(company_a_id: str, company_b_id: str) -> bool:
    """Check if the exact (company_a_id, company_b_id) row exists in competitors."""
    client = _client()
    response = _execute(
        client.table("competitors")
        .select("id")
        .eq("company_a_id", company_a_id)
        .eq("company_b_id", company_b_id)
        .limit(1)
    )
    return bool(response.data)


def save_relationships(company_a_id: str, company_a_name: str, results: list[dict], threshold: float = COMPETITOR_THRESHOLD, scorer: str | None = None) -> list[dict]:
    """Insert (company_a_id, company_b_id) rows for results with score >= threshold.

    threshold defaults to COMPETITOR_THRESHOLD (Mistral's scale, the existing
    call site in competitor.py::save_competitors doesn't pass it explicitly).

    scorer, when given, is stamped onto competitors.scorer ('mistral' or
    'jev', migration 2026-09-17). None (the default) leaves the column NULL
    -- the existing Mistral call site doesn't pass it, so its rows stay NULL
    (implicitly mistral) rather than every historical row needing a backfill.

    Skips if the exact (company_a_id, company_b_id) pair already exists.
    company_a/company_b (name) are written alongside the ids as human-readable
    labels only -- never read back for lookups, so a later rename or a shared
    display name can't cause a mismatch.
    Returns list of dicts {company_a_id, company_a, company_b_id, company_b, score} that were inserted.
    """
    candidates = [r for r in results if r.get("score", 0) >= threshold]
    if not candidates:
        return []

    client = _client()
    saved = []

    for r in candidates:
        company_b_id = r["id"]
        if not relationship_exists(company_a_id, company_b_id):
            row = {
                "company_a_id": company_a_id,
                "company_a": company_a_name,
                "company_b_id": company_b_id,
                "company_b": r["name"],
                "score": r["score"],
            }
            if scorer is not None:
                row["scorer"] = scorer
            _execute(client.table("competitors").insert(row))
            saved.append(row)

    return saved


def save_link(company_a_id: str, company_a_name: str, company_b_id: str, company_b_name: str,
              link_type: str, score: float, assessment: dict, scorer: str) -> str:
    """Insert or refresh one competitor link from the multi-question scorer
    (competitor.assess_pair, migration 020). A pair is stored once, in
    whichever direction it was first created -- so the existing row is looked
    up in BOTH directions, unlike relationship_exists(). An existing row
    (including an older single-question link or a deactivated one) is
    updated in place: new link_type, score and assessment, active again.
    Returns "inserted" or "updated".
    """
    client = _client()
    fields = {"link_type": link_type, "score": score, "assessment": assessment, "scorer": scorer, "active": True}
    for a_id, b_id in ((company_a_id, company_b_id), (company_b_id, company_a_id)):
        existing = _execute(
            client.table("competitors").select("id").eq("company_a_id", a_id).eq("company_b_id", b_id).limit(1)
        ).data
        if existing:
            _execute(client.table("competitors").update(fields).eq("id", existing[0]["id"]))
            return "updated"
    _execute(client.table("competitors").insert({
        "company_a_id": company_a_id, "company_a": company_a_name,
        "company_b_id": company_b_id, "company_b": company_b_name, **fields,
    }))
    return "inserted"


# ── fields the owner set by hand (migration 039) ──────────────────────────────
# compspro.manual_fields lists the columns the owner edited from the startup page in edit mode. Every pipeline
# writer (save_startup for ingestion / re-ingestion / reprocess_list, backfill_linkedin_urls.py) passes its update
# through respect_manual_fields() so those columns are never overwritten. Generic on purpose: description, country,
# sectors... join by being added to LOCKABLE_FIELDS and given an edit endpoint.
MANUAL_FIELDS_COLUMN = "manual_fields"
LOCKABLE_FIELDS = frozenset({"linkedin_url"})


def locked_fields(row: dict | None) -> set[str]:
    return set((row or {}).get(MANUAL_FIELDS_COLUMN) or [])


def respect_manual_fields(update: dict, existing: dict | None) -> dict:
    """`update` minus the columns `existing` (a compspro row read with manual_fields) marks as set by hand."""
    locked = locked_fields(existing)
    kept = {k: v for k, v in update.items() if k not in locked}
    dropped = sorted(set(update) - set(kept))
    if dropped:
        print(f"[manual_fields] {existing.get('id')}: kept the owner's {', '.join(dropped)}", flush=True)
    return kept


def is_missing_column(exc: Exception, column: str) -> bool:
    """PostgREST's answer to a select/update naming a column the table lacks (42703 / PGRST204) -- i.e. a
    migration not applied yet."""
    text = f"{getattr(exc, 'code', '')} {getattr(exc, 'message', '')} {exc}"
    return column in text and any(c in text for c in ("42703", "PGRST204", "does not exist", "Could not find"))


def _is_missing_rpc(exc: Exception, function_name: str) -> bool:
    """Recognize only errors meaning that an RPC has not been installed."""
    code = str(getattr(exc, "code", "") or "")
    message = " ".join(
        str(getattr(exc, field, "") or "")
        for field in ("message", "details", "hint")
    ) + f" {exc}"
    lowered = message.lower()
    if code in {"PGRST202", "42883"}:
        return function_name.lower() in lowered
    return function_name.lower() in lowered and (
        "could not find the function" in lowered
        or ("function" in lowered and "does not exist" in lowered)
        or ("function" in lowered and "not found" in lowered)
    )


def _select_compspro_with_lock(client, columns: str, where):
    """`select <columns>, manual_fields` from compspro filtered by `where(query)`. Before migration 039 the column
    does not exist: the same select without it, so ingestion keeps working (nothing can be locked yet anyway)."""
    try:
        return _execute(where(client.table("compspro").select(f"{columns}, {MANUAL_FIELDS_COLUMN}")))
    except Exception as e:
        if not is_missing_column(e, MANUAL_FIELDS_COLUMN):
            raise
        return _execute(where(client.table("compspro").select(columns)))


def get_startup_edit_state(domain: str) -> dict | None:
    """The owner's edit view of one startup: its LinkedIn URL and locked fields. None if the domain is unknown.
    Raises when manual_fields is missing (migration 039 not applied)."""
    client = _client()
    rows = _execute(client.table("compspro").select(f"id, linkedin_url, {MANUAL_FIELDS_COLUMN}")
                    .eq("domain", normalize_domain(domain)).limit(1)).data or []
    if not rows:
        return None
    return {"linkedin_url": rows[0].get("linkedin_url") or "", "manual_fields": sorted(locked_fields(rows[0]))}


def set_manual_field(domain: str, field: str, value) -> dict | None:
    """The owner's hand edit: write `field` and add it to manual_fields so the pipeline leaves it alone from now on.
    None if the domain is unknown. Raises when the write fails (migration 039 not applied included)."""
    if field not in LOCKABLE_FIELDS:
        raise ValueError(f"{field} is not a lockable field")
    client = _client()
    rows = _execute(client.table("compspro").select(f"id, {MANUAL_FIELDS_COLUMN}")
                    .eq("domain", normalize_domain(domain)).limit(1)).data or []
    if not rows:
        return None
    fields = sorted(locked_fields(rows[0]) | {field})
    _execute(client.table("compspro").update({field: value, MANUAL_FIELDS_COLUMN: fields}).eq("id", rows[0]["id"]))
    return {field: value, MANUAL_FIELDS_COLUMN: fields}


def apply_startup_reroll_profile(startup_id: str, domain: str, candidate: dict) -> dict:
    """Apply only non-empty extracted profile fields; preserve owner locks and absent baseline values."""
    if not isinstance(candidate, dict) or candidate.get("id") != startup_id:
        raise ValueError("reroll profile identity does not match its startup")
    domain = normalize_domain(domain)
    if not domain or normalize_domain(candidate.get("website") or "") != domain:
        raise ValueError("reroll profile website does not match its startup domain")
    allowed = {"name", "name_native", "description", "website", "sectors", "subsectors", "sub_subsectors",
               "tags", "ai_usage", "taxonomy_version", "country", "founding_year", "linkedin_url", "flaticon_url"}
    update = {key: value for key, value in candidate.items()
              if key in allowed and value is not None and value != "" and value != [] and value != {}}
    client = _client()
    selected = _select_compspro_with_lock(
        client, "*", lambda query: query.eq("id", startup_id).eq("domain", domain).limit(1)
    ).data or []
    if not selected:
        raise ValueError("startup disappeared before reroll profile acceptance")
    update = respect_manual_fields(update, selected[0])
    if not update:
        return {"updated": False, "locked_or_empty": True}
    if "flaticon_url" in update:  # a new favicon brings its own backdrop, None included (no backdrop needed)
        update["favicon_bg"] = candidate.get("favicon_bg")
    rows = _execute(client.table("compspro").update(update).eq("id", startup_id)
                    .eq("domain", domain).select("id")).data or []
    if not rows:
        raise ValueError("startup profile update returned no row")
    _refresh_news_matching_row(startup_id)
    return {"updated": True, "fields": sorted(update)}


def _forget_funding(client, startup_id: str) -> None:
    """The press was collected under another company's name (an acquired startup's site, first read as its
    acquirer's): hide those rounds and drop the completion marker, so the funding worker collects again."""
    _execute(client.table("funding_rounds").update({"retracted_at": datetime.now(timezone.utc).isoformat()})
             .eq("startup_id", startup_id).eq("origin", "pipeline").is_("retracted_at", "null"))
    _execute(client.table("funding_collect_attempts").delete().eq("startup_id", startup_id))
    _execute(client.table("funding_checks").delete().eq("startup_id", startup_id))


def save_startup(data: dict, added_by_user_id: int | None = None) -> tuple[str, str, str]:
    """Insert or update a startup, keyed by normalized domain -- NEVER by name.

    Two startups can legitimately share a display name (e.g. "Corma" at
    corma.io vs corma.ai); matching by name used to silently overwrite one
    with the other's data. No match on domain -> always INSERT, never a
    name-based fallback.

    Returns (action, id, domain): action is 'saved' or 'updated', id is the
    compspro.id (uuid) of the affected row, domain is the normalized value
    written -- callers use both instead of re-deriving/re-looking-up by name.

    added_by_user_id is only written on first insert -- a re-ingestion of an
    already-existing startup (the 'updated' branch) never overwrites its
    original attribution, even if a different user happens to trigger the
    update.
    """
    name = data.get("name")
    if not name:
        raise ValueError("Cannot save startup without a name")

    website = data.get("website")
    if not website:
        raise ValueError("Cannot save startup without a website")

    domain = normalize_domain(website)
    if not domain:
        raise ValueError(f"Could not extract a domain from website: {website!r}")

    client = _client()
    # taxonomy_version comes from extract() ("v2" for the v1 classifier, "v3"
    # for v3); "v2" stays the default for callers that don't set it.
    payload = {"taxonomy_version": "v2", **data, "domain": domain}

    # The pipeline never writes the lock itself; only set_manual_field() does.
    payload.pop(MANUAL_FIELDS_COLUMN, None)

    existing = _select_compspro_with_lock(client, "id, name", lambda q: q.eq("domain", domain).limit(1))
    if existing.data:
        row = existing.data[0]
        row_id = row["id"]
        # A page without explicit foundation evidence must not erase a year established earlier.
        # Omit the field on UPDATE; INSERT still stores NULL for a genuinely unknown year.
        if payload.get("founding_year") is None:
            payload.pop("founding_year", None)
        # A field the owner set by hand (migration 039) is never overwritten by a re-ingestion.
        update = respect_manual_fields(payload, row)
        if different_company(row.get("name"), update.get("name")):
            _forget_funding(client, row_id)   # before the rename: a failure here is retried by the next ingestion
        _execute(client.table("compspro").update(update).eq("id", row_id))
        _refresh_news_matching_row(row_id)
        return "updated", row_id, domain

    # The same official LinkedIn organization plus the same normalized name is stronger identity evidence than a
    # submitted domain. Do this before INSERT so an alternate official domain cannot create a second fiche.
    linkedin_url = data.get("linkedin_url")
    if linkedin_url:
        incoming_name = re.sub(r"[\\W_]+", "", str(name).casefold())
        linked = _select_compspro_with_lock(
            client, "id, name, domain", lambda q: q.eq("linkedin_url", linkedin_url).limit(5)
        )
        for row in linked.data or []:
            linked_name = re.sub(r"[\\W_]+", "", str(row.get("name") or "").casefold())
            linked_domain = normalize_domain(row.get("domain") or "")
            if incoming_name and incoming_name == linked_name and linked_domain and linked_domain != domain:
                return "already_exists", row["id"], linked_domain

    response = _execute(
        client.table("compspro").insert({**payload, "added_by_user_id": added_by_user_id})
    )
    if not response.data:
        raise ValueError("compspro insert returned no row")
    _refresh_news_matching_row(response.data[0]["id"])
    return "saved", response.data[0]["id"], domain


# ingestion_queue contract (Epic 6, Story 6.1): status is a small, fixed,
# application-validated vocabulary -- not a DB enum/check constraint, same
# choice as quality_review_log.verdict (AD-4, AD-7).
_KNOWN_INGESTION_STATUSES = {"queued", "processing", "done", "error"}


def _now_iso() -> str:
    """UTC timestamp for ingestion_queue.updated_at -- no DB trigger sets this
    column (see migration 004's comment), so every status transition must set
    it explicitly, same convention as quality_review_log.updated_at.
    """
    return datetime.now(timezone.utc).isoformat()


_REROLL_STATUSES = frozenset({"pending", "running", "review", "applying", "accepted", "rejected", "failed", "expired"})
_REROLL_ACTIVE = ("pending", "running", "review", "applying")
_REROLL_TRANSITIONS = {
    "pending": {"running", "failed", "expired"},
    "running": {"review", "failed", "expired"},
    "review": {"applying", "rejected", "expired"},
    "applying": {"accepted", "failed"},
}
_REROLL_JSON_MAX_BYTES = 256 * 1024


def _reroll_json(value, label: str) -> tuple[object, str]:
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"{label} must be finite JSON-serializable data") from exc
    if len(encoded.encode("utf-8")) > _REROLL_JSON_MAX_BYTES:
        raise ValueError(f"{label} exceeds {_REROLL_JSON_MAX_BYTES} bytes")
    return json.loads(encoded), encoded


def create_startup_reroll_run(domain: str, startup_id: str, owner_user_id: int,
                              baseline_snapshot: dict, candidate_results: list | None = None) -> dict:
    """Create an immutable baseline/candidate snapshot for the startup owner."""
    domain = normalize_domain(domain)
    if not domain or not startup_id or isinstance(owner_user_id, bool) or not isinstance(owner_user_id, int):
        raise ValueError("valid domain, startup_id, and integer owner_user_id are required")
    baseline, encoded = _reroll_json(baseline_snapshot, "baseline_snapshot")
    candidates, _ = _reroll_json(candidate_results if candidate_results is not None else [], "candidate_results")
    if not isinstance(baseline, dict) or not isinstance(candidates, list):
        raise ValueError("baseline_snapshot must be an object and candidate_results a list")
    payload = {"domain": domain, "startup_id": startup_id, "owner_user_id": owner_user_id,
               "baseline_snapshot": baseline, "baseline_hash": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
               "candidate_results": candidates}
    response = _execute(_client().table("startup_reroll_runs").insert(payload))
    if not response.data:
        raise ValueError("startup_reroll_runs insert returned no row")
    return response.data[0]


def get_startup_reroll_run(run_id: str, domain: str, owner_user_id: int) -> dict | None:
    query = (_client().table("startup_reroll_runs").select("*").eq("id", run_id)
             .eq("domain", normalize_domain(domain)).eq("owner_user_id", owner_user_id).limit(1))
    rows = _execute(query).data or []
    return rows[0] if rows else None


def list_active_startup_reroll_runs(domain: str, owner_user_id: int) -> list[dict]:
    return _execute(_client().table("startup_reroll_runs").select("*")
                    .eq("domain", normalize_domain(domain)).eq("owner_user_id", owner_user_id)
                    .in_("status", list(_REROLL_ACTIVE)).order("created_at", desc=True)).data or []


def reconcile_orphaned_startup_rerolls() -> int:
    """Fail only running rerolls with no candidate or applied stage marker after a restart."""
    rows = (_execute(_client().table("startup_reroll_runs")
                     .select("id,domain,owner_user_id,status,candidate_results,profile_applied_at,funding_applied_at")
                     .eq("status", "running")).data or [])
    reconciled = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        run_id = row.get("id")
        domain = row.get("domain")
        owner_user_id = row.get("owner_user_id")
        if (not isinstance(run_id, str) or not run_id or not isinstance(domain, str) or not domain
                or not isinstance(owner_user_id, int) or isinstance(owner_user_id, bool)):
            continue
        if (row.get("status") != "running" or row.get("candidate_results") not in (None, [])
                or row.get("profile_applied_at") is not None or row.get("funding_applied_at") is not None):
            continue
        if update_startup_reroll_run(run_id, domain, owner_user_id,
                                     "running", "failed", "service_restarted"):
            reconciled += 1
    return reconciled


def update_startup_reroll_run(run_id: str, domain: str, owner_user_id: int,
                              expected_status: str, new_status: str, error_code: str | None = None) -> dict | None:
    """CAS lifecycle state only; snapshot and candidate JSON cannot be overwritten."""
    if new_status not in _REROLL_TRANSITIONS.get(expected_status, set()):
        raise ValueError("Invalid startup reroll lifecycle transition")
    if error_code is not None and (not isinstance(error_code, str) or not re.fullmatch(r"[a-z0-9_]{1,64}", error_code)):
        raise ValueError("error_code must be a sanitized lowercase code")
    values = {"status": new_status, "error_code": error_code, "updated_at": _now_iso()}
    query = (_client().table("startup_reroll_runs").update(values).eq("id", run_id)
             .eq("domain", normalize_domain(domain)).eq("owner_user_id", owner_user_id)
             .eq("status", expected_status))
    rows = _execute(query).data or []
    return rows[0] if rows else None


def complete_startup_reroll_run(run_id: str, domain: str, owner_user_id: int,
                                candidate_results: list) -> dict | None:
    """Atomically store the one completed candidate and make it reviewable; baseline stays immutable."""
    candidates, _ = _reroll_json(candidate_results, "candidate_results")
    if not isinstance(candidates, list):
        raise ValueError("candidate_results must be a list")
    values = {"candidate_results": candidates, "status": "review", "error_code": None,
              "updated_at": _now_iso()}
    query = (_client().table("startup_reroll_runs").update(values).eq("id", run_id)
             .eq("domain", normalize_domain(domain)).eq("owner_user_id", owner_user_id)
             .eq("status", "running"))
    rows = _execute(query).data or []
    return rows[0] if rows else None


def mark_startup_reroll_stage_applied(run_id: str, domain: str, owner_user_id: int, stage: str) -> bool:
    """Record one completed acceptance stage. A lost write response is resolved by an exact scoped read-back."""
    columns = {"profile": "profile_applied_at", "competitors": "competitors_applied_at", "funding": "funding_applied_at"}
    column = columns.get(stage)
    if column is None:
        raise ValueError("Unknown startup reroll apply stage")
    now = _now_iso()
    query = (_client().table("startup_reroll_runs").update({column: now, "updated_at": now})
             .eq("id", run_id).eq("domain", normalize_domain(domain))
             .eq("owner_user_id", owner_user_id).eq("status", "applying").is_(column, "null"))
    rows = _execute(query).data or []
    if rows:
        return True
    current = get_startup_reroll_run(run_id, domain, owner_user_id)
    return bool(current and current.get("status") == "applying" and current.get(column))


def record_reroll_round_id(run_id: str, domain: str, owner_user_id: int,
                           candidate_index: int, round_id: int) -> bool:
    """Atomically record a newly-inserted round id in the run's accepted_round_map, indexed by candidate position.
    Returns True when the row was updated or the id was already there (idempotent replay guard)."""
    index_key = str(candidate_index)
    now = _now_iso()
    # CAS: only update if the slot is still absent; prevents double-insert on replay
    query = (_client().table("startup_reroll_runs")
             .update({"accepted_round_map": {index_key: round_id}, "updated_at": now})
             .eq("id", run_id).eq("domain", normalize_domain(domain))
             .eq("owner_user_id", owner_user_id).eq("status", "applying"))
    # PostgREST can't conditionally patch a jsonb key; use the read-back guard pattern
    rows = _execute(query).data or []
    if rows:
        return True
    current = get_startup_reroll_run(run_id, domain, owner_user_id)
    return bool(current and isinstance(current.get("accepted_round_map"), dict)
                and str(candidate_index) in current["accepted_round_map"])


# ingestion_queue.requested_by_agent (migration 041): who queued a row when no user did. 'agent' = site_finder.auto_add's
# automatic add; 'review-agent' = the scheduled review agent's Ajouter (migration 069); 'portfolio-agent' = the portfolio
# endpoint's batch enqueue; 'portfolio-drain' = the nightly portfolio backlog drain (migration 081). The CHECK holds the same set.
REQUESTED_BY_AGENT_COLUMN = "requested_by_agent"
INGESTION_AGENTS = {"agent", "review-agent", "portfolio-agent", "portfolio-drain"}
# What the owner's panels show for such a row, where a human requester's email would be.
AGENT_REQUESTER_LABEL = "Agent Kinn"


def requester_label(row: dict, emails_by_user_id: dict) -> str | None:
    """Who queued an ingestion_queue row, for the owner's panels: the requester's email, else "Agent Kinn" for a
    row the agent queued itself (requested_by_agent), else None (a CLI run or a recovery re-enqueue)."""
    email = emails_by_user_id.get(row.get("requested_by_user_id"))
    if email:
        return email
    return AGENT_REQUESTER_LABEL if row.get(REQUESTED_BY_AGENT_COLUMN) else None


def _insert_ingestion_row(client, values: dict):
    """INSERT one ingestion_queue row. Before migration 041 requested_by_agent does not exist: the same insert
    without it (the failed one wrote nothing), so the automatic add keeps queueing -- unattributed, as before."""
    try:
        return _execute(client.table("ingestion_queue").insert(values))
    except Exception as e:
        if REQUESTED_BY_AGENT_COLUMN not in values or not is_missing_column(e, REQUESTED_BY_AGENT_COLUMN):
            raise
        print(f"[ingestion queue] {REQUESTED_BY_AGENT_COLUMN} missing (migration 041 not applied): "
              f"queued {values.get('url')!r} without it", flush=True)
        return _execute(client.table("ingestion_queue").insert(
            {k: v for k, v in values.items() if k != REQUESTED_BY_AGENT_COLUMN}))


def enqueue_ingestion(url: str, requested_by_user_id: int | None = None,
                      requested_by_agent: str | None = None) -> tuple[dict, bool]:
    """Insert a new ingestion_queue row with status='queued', or reuse the
    existing queued/processing row for the same *domain* if one already
    exists. Returns (row, is_new) -- the caller must only push onto the
    in-process worker queue when is_new is True, so a reused row (already
    queued or actively being processed) isn't picked up and run a second time.

    requested_by_user_id is only stored on a genuinely new row -- a reused
    row keeps whichever user originally submitted it.

    requested_by_agent (one of INGESTION_AGENTS) marks a row no user
    submitted: site_finder.auto_add's automatic add (migration 041). Same rule
    as requested_by_user_id: written only on a genuinely new row, a reused one
    keeps its original requester. The column is only named in the INSERT when
    set, and an INSERT that fails because it does not exist yet is retried
    without it (_insert_ingestion_row).

    Code review (2026-08-28): prevents a double-click on "Ajouter" or a
    resubmission of the same URL from enqueueing two independent rows and
    running the full pipeline twice.

    Code review (2026-08-29 #1): the SELECT-then-INSERT above is a check-then-act
    race -- two concurrent calls for the same domain can both pass the SELECT
    before either INSERT commits. Closed at the DB level by a unique partial
    index (migrations/007, formerly migrations/006) on domain where status in
    ('queued','processing'): a second concurrent insert now fails with a
    unique_violation (23505), which is caught here and turned into a reuse of
    the row the other call just inserted, instead of two independent rows
    running the pipeline twice.

    Code review (2026-08-29 #2): dedup keys on normalize_domain(url), not the
    raw url string -- "acme.com", "https://acme.com/", and "http://acme.com"
    are the same startup and must collapse to one row (migrations/006's
    original url-keyed index missed this). url itself is still stored
    unchanged and is what gets scraped (main.ingest() needs the full path);
    only the dedup key changed.

    Code review (2026-08-29 #3): raises ValueError if normalize_domain(url)
    is empty (e.g. url="https://" or any other host-less/malformed URL that
    survives api_ingest's minimal scheme-prefix check) -- otherwise every
    such malformed submission would silently collapse onto the same
    domain="" row instead of being rejected as its own bad request. Mirrors
    _normalize_subject's existing guard for the same normalize_domain()
    empty-result case.
    """
    if requested_by_agent is not None and requested_by_agent not in INGESTION_AGENTS:
        raise ValueError(f"Unknown requested_by_agent: {requested_by_agent!r}. Must be one of {sorted(INGESTION_AGENTS)}")
    domain = normalize_domain(url)
    if not domain:
        raise ValueError(f"URL invalide, aucun domaine n'a pu en être extrait : {url!r}")
    client = _client()
    existing = _execute(
        client.table("ingestion_queue")
        .select("*")
        .eq("domain", domain)
        .in_("status", ["queued", "processing"])
        .limit(1)
    )
    if existing.data:
        return existing.data[0], False

    try:
        values = {"url": url, "domain": domain, "status": "queued", "requested_by_user_id": requested_by_user_id}
        if requested_by_agent is not None:
            values[REQUESTED_BY_AGENT_COLUMN] = requested_by_agent
        response = _insert_ingestion_row(client, values)
    except APIError as e:
        if e.code != "23505":
            raise
        existing = _execute(
            client.table("ingestion_queue")
            .select("*")
            .eq("domain", domain)
            .in_("status", ["queued", "processing"])
            .limit(1)
        )
        if not existing.data:
            raise ValueError(f"ingestion_queue unique_violation on domain {domain!r} (url {url!r}) but no active row found on re-fetch") from e
        return existing.data[0], False

    if not response.data:
        raise ValueError("ingestion_queue insert returned no row")
    return response.data[0], True


def _set_ingestion_status(row_id, status: str, **fields) -> None:
    """Shared status-transition writer for mark_processing/mark_done/
    mark_error. Validates status against _KNOWN_INGESTION_STATUSES (code
    review, 2026-08-28: the constant existed but nothing checked against it)
    and raises if the update matched zero rows instead of silently no-op'ing.

    Code review (2026-08-29): retried via _execute_retryable despite being a
    write, unlike _execute()'s general POST/PATCH policy -- this specific
    update is safe to retry because it's keyed by row_id and reapplies the
    exact same status/fields, so an in-doubt retry after a dropped response
    just re-sets the same values rather than risking a duplicate row (the
    concern that keeps inserts from being retried). Without this, a transient
    error on mark_done/mark_error after ingest_startup already succeeded left
    the row stuck at 'processing' forever with no requeue.
    """
    if status not in _KNOWN_INGESTION_STATUSES:
        raise ValueError(f"Unknown ingestion status: {status!r}. Must be one of {sorted(_KNOWN_INGESTION_STATUSES)}")
    client = _client()
    response = _execute_retryable(
        client.table("ingestion_queue")
        .update({"status": status, "updated_at": _now_iso(), **fields})
        .eq("id", row_id)
    )
    if not response.data:
        raise ValueError(f"ingestion_queue row {row_id} not found (update matched zero rows)")


def get_ingestion(row_id, requested_by_user_id: int | None = None) -> dict | None:
    """Fetch a single ingestion_queue row by id, or None if it doesn't exist
    (or -- see requested_by_user_id below -- doesn't belong to the caller).
    Used by the retry/delete endpoints (graph_app.py) to re-validate the
    row's URL (SSRF guard) and check the daily quota before retry_ingestion()
    flips the row back to 'queued' -- checking after that transition would
    leave a rejected row stuck at 'queued' with no worker ever picking it up.

    requested_by_user_id, when given, restricts the SELECT itself to rows
    owned by that user -- a mismatched or NULL (orphaned) row simply isn't
    returned, indistinguishable from "no such id". This is the ownership
    check for non-owner callers (graph_app.py passes None for the owner, who
    is unrestricted, and their own id otherwise); it must be a query-level
    filter, not a fetch-then-compare in Python, so a non-owner's read of
    someone else's row never round-trips its data out of the DB layer at all.
    """
    client = _client()
    query = client.table("ingestion_queue").select("*").eq("id", row_id)
    if requested_by_user_id is not None:
        query = query.eq("requested_by_user_id", requested_by_user_id)
    response = _execute(query.limit(1))
    return response.data[0] if response.data else None


def retry_ingestion(row_id, requested_by_user_id: int | None = None) -> dict:
    """Reset an errored ingestion_queue row back to status='queued' so the
    worker (Story 6.1) picks it up again from scratch (Story 6.3 -- no
    partial/per-step retry, full main.ingest() re-run, per the v1 scope
    decision). Clears error_message.

    Unlike _set_ingestion_status(), the WHERE clause also requires
    status='error' so the transition is atomic (not a separate read-then-
    write) and can't race a row that already left 'error' -- e.g. two browser
    tabs both showing the same stale error state, both clicking "Relancer".
    If zero rows match, the caller can't tell "no such row" from "not in
    error" without another query, so this just raises ValueError either way;
    the caller (the retry endpoint) turns that into a 404.

    requested_by_user_id, when given, is ANDed into the same WHERE clause as
    an ownership guard -- a non-owner's retry on someone else's (or an
    orphaned) row matches zero rows and raises the same ValueError as a
    nonexistent id, giving the endpoint no way to distinguish "not found"
    from "not yours" (by design: 404, not 403, per the spec). This mirrors
    get_ingestion()'s query-level filter above rather than trusting a
    Python-side check done by the caller after a separate read, so the
    UPDATE itself can never touch a row it isn't authorized to touch.

    Code review (2026-08-29): NOT routed through _execute_retryable, unlike
    _set_ingestion_status(). That function's update is safe to retry because
    its only WHERE clause is `id=row_id` -- reapplying the same values is a
    true no-op. This update's WHERE clause also requires `status='error'`,
    which is state-dependent: if the first attempt actually commits
    server-side but the response is lost (a dropped-stream TransportError),
    a retry re-evaluates `status='error'` against the row's *new* status
    ('queued') and matches zero rows -- raising a false "not found" even
    though the retry succeeded. Using the unretried _execute() means a
    transient error surfaces as a clean transport exception instead of a
    misleading 404.

    Can raise a postgrest APIError with code 23505: migrations/007's unique
    partial index on ingestion_queue(domain) where status in
    ('queued','processing') means this UPDATE can collide with a fresh
    queued/processing row for the same domain (e.g. resubmitted via the
    normal "Ajouter" flow while this row was still in 'error'). Deliberately
    not caught here -- unlike enqueue_ingestion's 23505 case, there's no row
    to usefully reuse, so the caller decides how to surface the conflict (a
    409, not a 404 or 502).
    """
    client = _client()
    query = (
        client.table("ingestion_queue")
        .update({"status": "queued", "error_message": None, "updated_at": _now_iso()})
        .eq("id", row_id)
        .eq("status", "error")
    )
    if requested_by_user_id is not None:
        query = query.eq("requested_by_user_id", requested_by_user_id)
    response = _execute(query)
    if not response.data:
        raise ValueError(f"ingestion_queue row {row_id} not found, not in 'error' status, or not owned by user {requested_by_user_id}")
    return response.data[0]


def delete_ingestion(row_id, requested_by_user_id: int | None = None) -> dict:
    """Permanently remove an errored ingestion_queue row so the "En attente"
    tab can be cleared of stale failures. Restricted to status='error', same
    as retry_ingestion -- deleting a queued/processing row would silently
    drop work still in flight, and a done row is the record of a real
    ingestion having happened.

    requested_by_user_id: same query-level ownership guard as
    retry_ingestion() -- see that function's docstring.
    """
    client = _client()
    query = (
        client.table("ingestion_queue")
        .delete()
        .eq("id", row_id)
        .eq("status", "error")
    )
    if requested_by_user_id is not None:
        query = query.eq("requested_by_user_id", requested_by_user_id)
    response = _execute(query)
    if not response.data:
        raise ValueError(f"ingestion_queue row {row_id} not found, not in 'error' status, or not owned by user {requested_by_user_id}")
    return response.data[0]


def mark_processing(row_id) -> None:
    """Transition an ingestion_queue row to status='processing'. Called by the
    worker right before it calls main.ingest(url) for this row.
    """
    _set_ingestion_status(row_id, "processing")


def mark_done(row_id, result: dict) -> None:
    """Transition an ingestion_queue row to status='done', storing the
    result dict main.ingest() returned. Normal ingests include
    {"id","name","domain","action","competitors_found"}; a same-brand
    canonical alias is an idempotent no-op with action='already_exists' and
    still carries the canonical id so the worker can link waiting articles.
    """
    _set_ingestion_status(row_id, "done", result=result)


def mark_done_if_timeout_error(row_id, timeout_message: str, result: dict) -> bool:
    """Repair a late timeout only while the exact timeout failure still owns the row."""
    response = _execute(
        _client().table("ingestion_queue")
        .update({"status": "done", "result": result, "error_message": None, "updated_at": _now_iso()})
        .eq("id", row_id)
        .eq("status", "error")
        .eq("error_message", timeout_message)
    )
    return bool(response.data)


def mark_error(row_id, error_message: str) -> None:
    """Transition an ingestion_queue row to status='error', storing the
    failure message (a ValueError's message, or str(e) for anything else), and
    put the articles waiting on it back on /review (best effort: the status stands).
    """
    _set_ingestion_status(row_id, "error", error_message=error_message)
    try:
        reopen_news_items_for_ingestion(row_id)
    except Exception as e:
        print(f"[ingestion] row {row_id}: waiting article(s) not put back on /review: {type(e).__name__}: {e}", flush=True)


def get_forwarding_ingestion(row_id) -> dict | None:
    """The row whose redirect queued row_id (its result.forwarded_to_queue_id, web/background.py), else None."""
    rows = _execute(_client().table("ingestion_queue").select("id, url")
                    .eq("result->>forwarded_to_queue_id", str(row_id)).limit(1)).data
    return rows[0] if rows else None


def get_pending_ingestions() -> list[dict]:
    """Rows still status in ('queued', 'processing') from a previous run,
    oldest first. Read once at app startup to re-enqueue onto the worker's
    in-process queue -- a crash between items must not silently strand a row
    forever (Story 6.1, AC #4). The in-memory queue is disposable; this table
    is the source of truth.
    """
    client = _client()
    query = (
        client.table("ingestion_queue")
        .select("*")
        .in_("status", ["queued", "processing"])
        .order("created_at")
    )
    return _execute(query).data or []


def list_ingestions(limit: int = 50, status: str | None = None, requested_by_user_id: int | None = None) -> list[dict]:
    """All ingestion_queue rows (no status filter by default), most recent
    first, for the "En attente" tab (Story 6.2) -- unlike get_pending_ingestions(),
    this also surfaces done/error rows so their terminal badge stays visible.

    `limit` is a placeholder to keep the unfiltered panel from rendering an
    ever-growing list, not a considered retention policy -- Story 6.1's code
    review flagged that ingestion_queue has no retention/cleanup policy yet
    (deferred).

    status, when given, filters to just that status and is NOT subject to
    `limit` -- unlike the default view, a status filter (currently only
    'error', from the "En attente" panel's Échecs tab) exists specifically so
    an old failure never silently drops out of view once enough newer rows of
    any status push it past the default cap. Mirrors get_ingestion_summary's
    error_count, which already counts every error row with no cap -- before
    this, the header badge and the list it was supposed to explain could
    disagree (badge says 4 errors, list -- capped to the 50 most recent rows
    of ANY status -- shows none of them).

    requested_by_user_id, when given, restricts the result to that user's own
    rows (query-level .eq(), not a Python-side filter after the fact) --
    graph_app.py passes the caller's own id for a non-owner (who can never
    see anyone else's rows, including orphaned ones with no
    requested_by_user_id at all -- NULL never matches .eq()) or None for the
    owner viewing everything (unchanged/legacy behavior, the only path that
    still surfaces orphaned rows).
    """
    if status is not None and status not in _KNOWN_INGESTION_STATUSES:
        raise ValueError(f"Unknown ingestion status: {status!r}. Must be one of {sorted(_KNOWN_INGESTION_STATUSES)}")
    client = _client()
    query = client.table("ingestion_queue").select("*").order("created_at", desc=True)
    if requested_by_user_id is not None:
        query = query.eq("requested_by_user_id", requested_by_user_id)
    query = query.eq("status", status) if status is not None else query.limit(limit)
    return _execute(query).data or []


def mark_done_rows_seen(requested_by_user_id: int | None = None, include_orphaned: bool = False) -> int:
    """Bulk-marks currently-done-and-unseen rows as seen (Story 6.4) -- called
    once when the "En attente" tab opens, not per-row. Returns the number of
    rows updated (not required by any caller today, just an honest return
    value instead of None).

    requested_by_user_id, when given, restricts this to that user's own rows
    -- each user's "seen" state is theirs alone, so one user opening the
    drawer must never dismiss another user's unseen-done badge.
    include_orphaned additionally covers rows with no requested_by_user_id
    at all (NULL) -- graph_app.py only ever sets this for the owner, since
    an orphaned row is only ever visible to the owner in the first place
    (see list_ingestions), so nobody else could otherwise ever clear its
    "unseen" flag.

    Code review (2026-08-29): NOT routed through _execute_retryable, despite
    looking like the same "blind re-apply is a no-op" shape as
    _set_ingestion_status(). Its WHERE clause filters on `seen=false`, which
    is state-dependent: if the first attempt commits server-side but the
    response is lost (a dropped-stream TransportError), a retry re-evaluates
    `seen=false` against rows already flipped to `seen=true` and matches zero
    of them -- silently under-reporting the count (same class of bug as
    retry_ingestion()'s state-dependent WHERE clause). Using the unretried
    _execute() surfaces a transient error as a clean exception instead of a
    silently-wrong count.
    """
    client = _client()
    query = (
        client.table("ingestion_queue")
        .update({"seen": True})
        .eq("status", "done")
        .eq("seen", False)
    )
    if requested_by_user_id is not None:
        if include_orphaned:
            query = query.or_(f"requested_by_user_id.eq.{requested_by_user_id},requested_by_user_id.is.null")
        else:
            query = query.eq("requested_by_user_id", requested_by_user_id)
    response = _execute(query)
    return len(response.data or [])


# users (spec-public-demo-auth.md): capped-signup email/password accounts.
# password_hash is a bcrypt hash produced by auth.py -- this module never
# hashes/verifies passwords itself, same separation as taxonomy validation
# living in auth.py's caller rather than here.

def create_user(email: str, password_hash: str, is_owner: bool = False) -> dict:
    """Insert a new users row. Raises postgrest APIError (code 23505) on a
    duplicate email -- the caller (graph_app.py's POST /api/signup) turns that
    into a 409, per the I/O matrix's 'Signup, duplicate email' row. Not
    wrapped in _execute's retry (a write), for the same in-doubt-write reason
    other inserts in this module aren't retried.
    """
    client = _client()
    response = _execute(client.table("users").insert({
        "email": email,
        "password_hash": password_hash,
        "is_owner": is_owner,
    }))
    return response.data[0] if response.data else {}


def get_user_by_email(email: str) -> dict | None:
    """Fetch a single users row by exact email match, or None if no account
    exists. Callers normalize (trim/lowercase) email before calling this --
    matching is exact here, same division of responsibility as
    _normalize_subject vs. the raw DB lookup elsewhere in this module.
    """
    client = _client()
    response = _execute(
        client.table("users")
        .select("id, email, password_hash, is_owner, onboarded_at")
        .eq("email", email)
        .limit(1)
    )
    return response.data[0] if response.data else None


def mark_user_onboarded(user_id: int) -> None:
    """Record that the user finished or skipped the first-login tour
    (migration 023). Only the first time counts -- a replay from the "?"
    button leaves the original timestamp alone.
    """
    client = _client()
    _execute(client.table("users").update({"onboarded_at": _now_iso()}).eq("id", user_id).is_("onboarded_at", "null"))


def count_non_owner_users() -> int:
    """Count of users where is_owner=false, for the /admin overview.
    count='exact', head=True issues an
    HTTP HEAD request with no row payload, same pattern as
    get_ingestion_summary()'s two counts below.
    """
    client = _client()
    response = _execute(
        client.table("users")
        .select("id", count="exact", head=True)
        .eq("is_owner", False)
    )
    return response.count or 0


# invites (migration 022): single-use signup links generated by the owner.
# Status (active/used/expired/revoked) is derived by auth.invite_status(),
# not stored.

def create_invite(token: str, expires_at: str, label: str | None = None) -> dict:
    client = _client()
    response = _execute(client.table("invites").insert({
        "token": token,
        "expires_at": expires_at,
        "label": label,
    }))
    return response.data[0] if response.data else {}


def get_invite_by_token(token: str) -> dict | None:
    client = _client()
    response = _execute(
        client.table("invites")
        .select("id, token, label, created_at, expires_at, used_at, used_by_user_id, revoked_at")
        .eq("token", token)
        .limit(1)
    )
    return response.data[0] if response.data else None


def claim_invite(token: str) -> dict | None:
    """Mark an invite used in one conditional UPDATE (unused, not revoked, not
    expired), so two signups racing on the same link can't both pass --
    the loser matches zero rows and gets None. Unretried _execute(), same
    state-dependent-WHERE reasoning as retry_ingestion() above.
    """
    now = _now_iso()
    client = _client()
    response = _execute(
        client.table("invites")
        .update({"used_at": now})
        .eq("token", token)
        .is_("used_at", "null")
        .is_("revoked_at", "null")
        .gt("expires_at", now)
    )
    return response.data[0] if response.data else None


def release_invite(invite_id: int) -> None:
    """Undo claim_invite() when the account insert that followed it failed
    (duplicate email, DB error), so the invitee can retry with the same link.
    """
    client = _client()
    _execute(client.table("invites").update({"used_at": None}).eq("id", invite_id).is_("used_by_user_id", "null"))


def set_invite_user(invite_id: int, user_id: int) -> None:
    client = _client()
    _execute(client.table("invites").update({"used_by_user_id": user_id}).eq("id", invite_id))


def revoke_invite(invite_id: int) -> dict | None:
    """Revoke a still-pending invite. Returns None if it was already used or
    revoked (nothing to revoke).
    """
    client = _client()
    response = _execute(
        client.table("invites")
        .update({"revoked_at": _now_iso()})
        .eq("id", invite_id)
        .is_("used_at", "null")
        .is_("revoked_at", "null")
    )
    return response.data[0] if response.data else None


def list_invites(limit: int = 50) -> list[dict]:
    client = _client()
    response = _execute(
        client.table("invites")
        .select("id, token, label, created_at, expires_at, used_at, used_by_user_id, revoked_at")
        .order("created_at", desc=True)
        .limit(limit)
    )
    return response.data or []


def list_non_owner_users() -> list[dict]:
    """Every non-owner account (id, email), newest first -- the picker for
    generating a password reset link on /invites."""
    client = _client()
    response = _execute(
        client.table("users").select("id, email").eq("is_owner", False).order("created_at", desc=True)
    )
    return response.data or []


def get_user_by_id(user_id: int) -> dict | None:
    client = _client()
    response = _execute(client.table("users").select("id, email, is_owner, onboarded_at").eq("id", user_id).limit(1))
    return response.data[0] if response.data else None


def get_user_edit_mode(user_id: int) -> bool | None:
    """users.edit_mode (migration 039), or None when it cannot be read -- column missing, Supabase down. Read on
    every page the owner opens (cached in web/edit_mode.py), so a single attempt, not _execute's retries."""
    try:
        rows = _client().table("users").select("edit_mode").eq("id", user_id).limit(1).execute().data or []
    except Exception as e:
        print(f"[edit_mode] read for user {user_id}: {type(e).__name__}: {e}", flush=True)
        return None
    return bool(rows[0].get("edit_mode")) if rows else None


def set_user_edit_mode(user_id: int, on: bool) -> None:
    """Raises on failure (migration 039 not applied included): the caller reports it rather than pretending."""
    _execute(_client().table("users").update({"edit_mode": bool(on)}).eq("id", user_id))


def update_user_password(user_id: int, password_hash: str) -> None:
    client = _client()
    _execute(client.table("users").update({"password_hash": password_hash}).eq("id", user_id))


# password_resets (migration 025): single-use reset links generated by the
# owner, same claim/release model as invites above.

def create_password_reset(user_id: int, token: str, expires_at: str) -> dict:
    """Revokes the user's still-pending links first, so only the newest one
    works."""
    client = _client()
    _execute(
        client.table("password_resets")
        .update({"revoked_at": _now_iso()})
        .eq("user_id", user_id)
        .is_("used_at", "null")
        .is_("revoked_at", "null")
    )
    response = _execute(client.table("password_resets").insert({
        "user_id": user_id,
        "token": token,
        "expires_at": expires_at,
    }))
    return response.data[0] if response.data else {}


def get_password_reset_by_token(token: str) -> dict | None:
    client = _client()
    response = _execute(
        client.table("password_resets")
        .select("id, token, user_id, created_at, expires_at, used_at, revoked_at")
        .eq("token", token)
        .limit(1)
    )
    return response.data[0] if response.data else None


def claim_password_reset(token: str) -> dict | None:
    """Same conditional-UPDATE race guard as claim_invite()."""
    now = _now_iso()
    client = _client()
    response = _execute(
        client.table("password_resets")
        .update({"used_at": now})
        .eq("token", token)
        .is_("used_at", "null")
        .is_("revoked_at", "null")
        .gt("expires_at", now)
    )
    return response.data[0] if response.data else None


def release_password_reset(reset_id: int) -> None:
    client = _client()
    _execute(client.table("password_resets").update({"used_at": None}).eq("id", reset_id))


def count_user_ingestions_since(user_id: int, since_iso: str) -> int:
    """Count of ingestion_queue rows requested by `user_id` created at/after
    since_iso -- backs auth.ingestion_quota_reached()'s rolling-24h per-user
    cap (cost/abuse guardrail on /api/ingest, non-owner users only). Every
    submission (queued/processing/done/error alike) counts, including one
    that's since errored out -- a user retrying a URL that keeps failing
    still consumed real scrape/LLM cost each time, so it still counts against
    the cap.
    """
    client = _client()
    response = _execute(
        client.table("ingestion_queue")
        .select("id", count="exact", head=True)
        .eq("requested_by_user_id", user_id)
        .gte("created_at", since_iso)
    )
    return response.count or 0


def count_agent_ingestions_since(since_iso: str) -> int:
    """Count of ingestion_queue rows the review agent queued (requested_by_agent='review-agent') at/after since_iso -- backs
    api_ingest's daily cap on the scheduled agent's Ajouter. Every status counts, as for the per-user quota."""
    response = _execute(
        _client().table("ingestion_queue")
        .select("id", count="exact", head=True)
        .eq(REQUESTED_BY_AGENT_COLUMN, "review-agent")
        .gte("created_at", since_iso)
    )
    return response.count or 0


def count_agent_ingestions_since_tag(since_iso: str, tag: str) -> int:
    """Count queue rows for one agent tag in a rolling window."""
    response = _execute(
        _client().table("ingestion_queue")
        .select("id", count="exact", head=True)
        .eq(REQUESTED_BY_AGENT_COLUMN, tag)
        .gte("created_at", since_iso)
    )
    return response.count or 0


def get_ingestion_summary(requested_by_user_id: int | None = None, unseen_owner_id: int | None = None) -> dict:
    """Counts backing the "En attente" tab's two notification badges (Story
    6.4): error_count (status='error', regardless of seen -- a failure is
    never silently dismissed) and unseen_done_count (status='done' AND
    seen=false). Three count="exact", head=True queries avoid fetching row
    payloads, since PostgREST caps returned rows at 1000 and has no single
    query way to count these different filters.

    requested_by_user_id, when given, scopes both counts to that user's own
    rows -- same query-level filter as list_ingestions(), so a non-owner's
    badges only ever reflect rows they can actually see (never someone
    else's, never an orphaned row with no requested_by_user_id).
    """
    client = _client()
    error_query = (
        client.table("ingestion_queue")
        .select("id", count="exact", head=True)
        .eq("status", "error")
    )
    unseen_query = (
        client.table("ingestion_queue")
        .select("id", count="exact", head=True)
        .eq("status", "done")
        .eq("seen", False)
    )
    active_query = (
        client.table("ingestion_queue")
        .select("id", count="exact", head=True)
        .in_("status", ["queued", "processing"])
    )
    if requested_by_user_id is not None:
        error_query = error_query.eq("requested_by_user_id", requested_by_user_id)
        unseen_query = unseen_query.eq("requested_by_user_id", requested_by_user_id)
        active_query = active_query.eq("requested_by_user_id", requested_by_user_id)
    elif unseen_owner_id is not None:
        unseen_query = unseen_query.or_(f"requested_by_user_id.eq.{unseen_owner_id},requested_by_user_id.is.null")
    error_response = _execute(error_query)
    unseen_response = _execute(unseen_query)
    active_response = _execute(active_query)
    return {
        "error_count": error_response.count or 0,
        "unseen_done_count": unseen_response.count or 0,
        "active_count": active_response.count or 0,
    }


# api_call_log (owner-only /admin dashboard, 2026-09-04 conversation): one row per
# Mistral API call, written by log_api_call() below and read back by dashboard.py's
# aggregation functions.

def log_api_call(call_type: str, model: str, prompt_tokens: int, completion_tokens: int, item_count: int | None = None) -> None:
    """Best-effort usage/cost log for one Mistral API call. Reads
    CURRENT_API_CALL_CONTEXT (set by main.ingest()) for the ingestion_queue_id/
    label to attribute this call to -- see that contextvar's docstring above.

    Never raises: this is instrumentation for the admin dashboard, not part of
    the ingestion pipeline's correctness -- a transient DB error here must not
    fail (or retry-slow) the Mistral call it's just finished logging.
    """
    ctx = CURRENT_API_CALL_CONTEXT.get() or {}
    try:
        client = _client()
        _execute(client.table("api_call_log").insert({
            "ingestion_queue_id": ctx.get("ingestion_queue_id"),
            "label": ctx.get("label"),
            "call_type": call_type,
            "model": model,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "item_count": item_count,
            "cost_usd": compute_cost_usd(model, prompt_tokens, completion_tokens),
        }))
    except Exception as e:
        print(f"[log_api_call] failed to log usage ({call_type}, {model}): {e}")


# ── /admin dashboard data access (2026-09-04 conversation) ─────────────────────
# Every function below is a plain fetch -- no server-side aggregation (Postgrest/
# the supabase-py client has none to offer beyond count="exact"), so dashboard.py
# does the grouping/summing in Python once the rows are back. Table sizes here
# (thousands of rows, not millions) make that the right tradeoff for a solo admin
# page checked occasionally, over adding a second DB-access pattern (raw SQL) that
# nothing else in this project uses.

def select_all(make_query, order_by: tuple[str, ...], page_size: int = 1000) -> list[dict]:
    """Every row a filtered select matches, page by page: PostgREST answers at
    most 1000 rows per request and drops the rest without an error.

    make_query: a zero-argument callable returning a fresh builder (table +
    select + filters) -- a fresh one per page, since postgrest builders are
    mutable. order_by: columns that make the order total (the primary key), so
    no row is skipped or repeated across page boundaries. A table smaller than
    one page costs the single request it did before."""
    rows: list[dict] = []
    start = 0
    while True:
        query = make_query()
        for column in order_by:
            query = query.order(column)
        request = query.range(start, start + page_size - 1)
        response = _execute(request) if hasattr(request, "request") else request.execute()
        batch = response.data or []
        rows.extend(batch)
        if len(batch) < page_size:
            return rows
        start += page_size


def _ordered_query(query, order_by: tuple[str, ...]):
    for column in order_by:
        query = query.order(column)
    return query


def _paginated_select(
    table: str,
    columns: str,
    page_size: int = 1000,
    order_by: tuple[str, ...] = ("id",),
) -> list[dict]:
    """Fetch every row of `table` across range pages, in a stable total order.

    ``order_by`` defaults to the primary-key ``id``. A total order is required
    because rows must not move between pages while PostgREST is being read.
    """
    client = _client()
    rows: list[dict] = []
    start = 0
    while True:
        query = _ordered_query(client.table(table).select(columns), order_by)
        batch = _execute(query.range(start, start + page_size - 1)).data or []
        rows.extend(batch)
        if len(batch) < page_size:
            break
        start += page_size
    return rows


def get_compspro_match_rows() -> list[dict]:
    """Read-only, stable projection used by offline portfolio matching.

    The explicit three-column total order keeps PostgREST range pages
    reproducible and avoids loading heavy compspro fields. This function has no
    insert/update/upsert path by design.
    """
    return _paginated_select("compspro", "id, name, domain", order_by=("id", "name", "domain"))


def count_compspro() -> int:
    response = _execute(_client().table("compspro").select("id", count="exact", head=True))
    return response.count or 0


def count_admitted_startups(since_iso: str | None = None) -> int:
    """compspro rows the admission gate let through (the same rule as is_admitted: NULL or anything but a
    refusal), optionally only those created since `since_iso` -- the home page's \"N startups en base, +M cette
    semaine\" line. A HEAD request with count=exact: PostgREST counts, no row comes back."""
    refused = ",".join(sorted(REFUSED_ADMISSIONS))
    query = (
        _client().table("compspro")
        .select("id", count="exact", head=True)
        .or_(f"admission.is.null,admission.not.in.({refused})")
    )
    if since_iso:
        query = query.gte("created_at", since_iso)
    return _execute(query).count or 0


_SOURCE_TIER_RANK = {"primary": 0, "trusted": 1, "unrated": 2, "headline_only": 3}


def list_home_rounds(since: str | None, until: str, sort: str, limit: int = 100) -> tuple[list[dict], int]:
    """The home page's « Levées » (2026-12-10): verified rounds (confirmed, not retracted, dated to the day) of
    admitted startups, optionally announced from `since` through `until` ('YYYY-MM-DD', inclusive; announced_date is
    text so the comparison is a string one). -> (rows, total). The admission filter rides on the inner join, so it is
    applied before the limit and the exact count covers the same set. Each row carries ONE source to read (an article
    first, then the best tier), named after its news_sources media when the URL is a watched article, else its host.
    Three round-trips, no press title/quote/summary selected anywhere."""
    refused = ",".join(sorted(REFUSED_ADMISSIONS))
    client = _client()
    query = client.table("funding_rounds").select(
        "id, round_type, currency, amount_eur_approx, announced_date, first_seen_at, "
        "compspro!inner(name, domain, sectors, flaticon_url, favicon_bg, admission)", count="exact"
    ).eq("confidence", "confirmed").is_("retracted_at", "null").eq("date_precision", "day")
    if since:
        query = query.gte("announced_date", since)
    query = query.lte("announced_date", until)
    query = query.or_(f"admission.is.null,admission.not.in.({refused})", reference_table="compspro")
    if sort == "big":
        query = query.order("amount_eur_approx", desc=True, nullsfirst=False).order("announced_date", desc=True)
    else:
        query = query.order("announced_date", desc=True).order("first_seen_at", desc=True)
    response = _execute(query.order("id", desc=True).limit(limit))
    rows, total = response.data or [], response.count or 0
    best = {}
    if rows:
        for link in _execute(
            client.table("funding_fact_sources").select("fact_id, funding_sources(url, host, kind, tier)")
            .eq("fact_type", "round").in_("fact_id", [r["id"] for r in rows])
        ).data or []:
            s = link.get("funding_sources") or {}
            if not str(s.get("url") or "").startswith(("https://", "http://")):
                continue
            key = (s.get("kind") != "article", _SOURCE_TIER_RANK.get(s.get("tier"), 9), s["url"])
            if link["fact_id"] not in best or key < best[link["fact_id"]][0]:
                best[link["fact_id"]] = (key, s)
    media = {}
    if best:
        media = {n["url"]: (n.get("news_sources") or {}).get("name") for n in _execute(
            client.table("news_items").select("url, news_sources(name)")
            .in_("url", [s["url"] for _, s in best.values()])).data or []}
    out = []
    for r in rows:
        co = r.pop("compspro") or {}
        s = best.get(r["id"], (None, None))[1]
        host = (s or {}).get("host") or (urlparse(s["url"]).hostname if s else "") or ""
        out.append({
            "id": r["id"], "round_type": r["round_type"], "currency": r.get("currency"),
            "amount_eur_approx": r.get("amount_eur_approx"), "announced_date": r["announced_date"],
            "first_seen_at": r.get("first_seen_at"),
            "startup": {"name": co.get("name"), "domain": co.get("domain"), "sector": (co.get("sectors") or [None])[0],
                        "flaticon_url": co.get("flaticon_url"), "favicon_bg": co.get("favicon_bg")},
            "source": {"url": s["url"], "media": media.get(s["url"]) or host.removeprefix("www.")} if s else None,
        })
    return out, total


def count_competitors() -> int:
    response = _execute(_client().table("competitors").select("id", count="exact", head=True))
    return response.count or 0


def _count_visible_investor_pages_by_type(type_filter: str | None) -> int:
    """Count enriched investor pages (enriched_at NOT NULL, slug set), optionally filtered by
    type. type_filter='angel' counts business angels; type_filter=None counts all types; any
    other value counts investors of exactly that type.

    A 'same' alias only has its own serving URL when its root has no enriched slug. Read the
    eligible rows for linked keys only to discount aliases whose root already owns the canonical
    page; never download the whole investors table.
    """
    import investor_links

    client = _client()

    def eligible(query):
        q = query.not_.is_("enriched_at", "null").not_.is_("slug", "null").neq("slug", "")
        if type_filter == "angel":
            q = q.eq("type", "angel")
        elif type_filter is None:
            pass  # all types
        else:
            q = q.eq("type", type_filter)
        return q

    total = _execute(eligible(client.table("investors").select("id", count="exact", head=True))).count or 0
    if not total:
        return 0
    links = investor_links.load_links(client)
    same_keys = {key for key, link in links.items() if link["relation"] == "same"}
    if not same_keys:
        return total
    keys = sorted(same_keys | {link["parent_key"] for link in links.values() if link["relation"] == "same"})
    present = set()
    # Bound the IN clause / response to linked investors (not all ~7k rows).
    for start in range(0, len(keys), 100):
        rows = _execute(eligible(client.table("investors").select("canonical_key")
                                 .in_("canonical_key", keys[start:start + 100]))).data or []
        present.update(r["canonical_key"] for r in rows)
    aliases_by_root = {}
    for key in same_keys & present:
        root = investor_links.resolve_root(key, links)
        aliases_by_root[root] = aliases_by_root.get(root, 0) + 1
    # If the root has no enriched slug, one alias hosts the page instead.
    duplicates = sum(n if root in present else n - 1 for root, n in aliases_by_root.items())
    return total - duplicates


def count_visible_investor_pages() -> int:
    """Count enriched investor pages that are NOT business angels.

    NULL type is treated as a fund (not angel): `neq` in PostgREST excludes NULLs,
    so we use or_ to keep rows where type IS NULL or type != 'angel'.
    """
    import investor_links

    client = _client()

    def eligible(query):
        return (query.not_.is_("enriched_at", "null")
                .not_.is_("slug", "null").neq("slug", "")
                .or_("type.is.null,type.neq.angel"))

    total = _execute(eligible(client.table("investors").select("id", count="exact", head=True))).count or 0
    if not total:
        return 0
    links = investor_links.load_links(client)
    same_keys = {key for key, link in links.items() if link["relation"] == "same"}
    if not same_keys:
        return total
    keys = sorted(same_keys | {link["parent_key"] for link in links.values() if link["relation"] == "same"})
    present = set()
    for start in range(0, len(keys), 100):
        rows = _execute(eligible(client.table("investors").select("canonical_key")
                                 .in_("canonical_key", keys[start:start + 100]))).data or []
        present.update(r["canonical_key"] for r in rows)
    aliases_by_root = {}
    for key in same_keys & present:
        root = investor_links.resolve_root(key, links)
        aliases_by_root[root] = aliases_by_root.get(root, 0) + 1
    duplicates = sum(n if root in present else n - 1 for root, n in aliases_by_root.items())
    return total - duplicates


def count_visible_angel_pages() -> int:
    """Count enriched business angel investor pages (type='angel', enriched_at NOT NULL, slug set)."""
    return _count_visible_investor_pages_by_type("angel")


def count_users() -> int:
    response = _execute(_client().table("users").select("id", count="exact", head=True))
    return response.count or 0


def get_data_completeness() -> dict:
    """Missing-field counts for compspro's dashboard "completeness" card. Missing
    means NULL OR empty string/array -- extractor.py's own defaults are '' and
    '{}', not NULL, so a NULL-only check would undercount every field. Same
    definition used in the 2026-09-03 manual audit this card reuses.
    """
    client = _client()

    def missing_text(col: str) -> int:
        r = _execute(client.table("compspro").select("id", count="exact", head=True).or_(f"{col}.is.null,{col}.eq."))
        return r.count or 0

    def missing_array(col: str) -> int:
        r = _execute(client.table("compspro").select("id", count="exact", head=True).or_(f"{col}.is.null,{col}.eq.{{}}"))
        return r.count or 0

    embedding_missing = _execute(client.table("compspro").select("id", count="exact", head=True).is_("embedding", "null"))

    return {
        "total":           count_compspro(),
        "linkedin_url":    missing_text("linkedin_url"),
        "logo_url":        missing_text("logo_url"),
        "flaticon_url":    missing_text("flaticon_url"),
        "description":     missing_text("description"),
        "country":         missing_text("country"),
        "sub_subsectors":  missing_array("sub_subsectors"),
        "embedding":       embedding_missing.count or 0,
    }


def get_all_compspro_sectors() -> list[list[str]]:
    """Every compspro row's `sectors` array, for the dashboard's sector-breakdown
    card (Counter'd in dashboard.py) -- fetches only that one column, not the
    full row, since compspro also holds heavy columns (embedding) this doesn't need.
    """
    rows = _paginated_select("compspro", "sectors", order_by=("id",))
    return [r.get("sectors") or [] for r in rows]


def get_ingestion_health_rows() -> list[dict]:
    """status/created_at/updated_at for every ingestion_queue row (any status,
    no cap), for the dashboard's ingestion-health card (success/error rate, avg
    processing time). Unlike list_ingestions(), never fetches `result`/
    `error_message` (unbounded text/jsonb) since this only needs the three
    columns above.
    """
    return _paginated_select("ingestion_queue", "status, created_at, updated_at", order_by=("id",))


def get_recent_done_ingestions(limit: int = 25) -> list[dict]:
    """The `limit` most recently completed ingestions, for the dashboard's
    "recent additions" feed -- unlike list_ingestions(), filtered to status='done'
    only and ordered by updated_at (completion time), not created_at (submission
    time), since a feed of "what got added" cares about when it finished.
    """
    client = _client()
    columns = "id, url, result, requested_by_user_id, created_at, updated_at"

    def query(cols):
        return (client.table("ingestion_queue").select(cols)
                .eq("status", "done").order("updated_at", desc=True).limit(limit))

    try:
        return _execute(query(f"{columns}, {REQUESTED_BY_AGENT_COLUMN}")).data or []
    except Exception as e:
        # Before migration 041: no agent rows to tell apart yet, so the same feed without the column.
        if not is_missing_column(e, REQUESTED_BY_AGENT_COLUMN):
            raise
        return _execute(query(columns)).data or []


def get_compspro_by_names(names: list[str]) -> dict[str, dict]:
    """name -> {sectors, flaticon_url} for a given set of startup names.

    Caveat: two rows can share a display name, in which case one silently
    overwrites the other in the returned dict. Kept only as a fallback for
    dashboard.get_recent_additions() rows whose stored ingestion result
    predates the "id" key (see get_compspro_by_ids, the unambiguous version).
    """
    unique = list(set(names))
    if not unique:
        return {}
    client = _client()
    rows = _execute(client.table("compspro").select("name, sectors, flaticon_url").in_("name", unique)).data or []
    return {r["name"]: r for r in rows}


def get_compspro_by_ids(ids: list[str]) -> dict[str, dict]:
    """id -> {sectors, flaticon_url, favicon_bg} for a given set of startup ids, for the
    dashboard's "recent additions" feed to show sector badges/logos without a
    per-row round trip, and without get_compspro_by_names()'s name-collision
    risk. Empty dict for an empty input, no query.
    """
    unique = [i for i in set(ids) if i is not None]
    if not unique:
        return {}
    client = _client()
    rows = _execute(client.table("compspro").select("id, sectors, flaticon_url, favicon_bg").in_("id", unique)).data or []
    return {r["id"]: r for r in rows}


def get_users_by_ids(ids: list[int]) -> dict[int, str]:
    """id -> email for a given set of user ids, for the dashboard's "added by"
    column (ingestion_queue.requested_by_user_id / compspro.added_by_user_id;
    a row the agent queued has neither -- see requester_label).
    Empty dict for an empty input, no query -- e.g. an all-NULL/CLI-submitted batch.
    """
    unique = [i for i in set(ids) if i is not None]
    if not unique:
        return {}
    client = _client()
    rows = _execute(client.table("users").select("id, email").in_("id", unique)).data or []
    return {r["id"]: r["email"] for r in rows}


_DASHBOARD_COST_REQUIRED_KEYS = frozenset({
    "total_cost_usd",
    "total_tokens",
    "total_calls",
    "attributed_cost_usd",
    "attributed_ingestions",
    "by_call_type",
    "by_model",
    "by_day",
    "per_ingestion",
    "cost_by_day_model",
    "cost_by_day_call_type",
    "cost_by_day_summary",
    "cost_by_day_ingestion",
})


def _valid_dashboard_cost_snapshot(data) -> bool:
    """Accept only a complete, finite 052-shaped cost object.

    A missing/partial/malformed snapshot is an expected rollout state and
    returns False so the caller can use the old RPC. SQL/API errors do not pass
    through here and remain exceptions.
    """
    if not isinstance(data, dict) or not _DASHBOARD_COST_REQUIRED_KEYS.issubset(data):
        return False

    def finite_number(value) -> bool:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        try:
            return math.isfinite(float(value))
        except (OverflowError, ValueError, TypeError):
            return False

    def nonnegative_int(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0

    def day_string(value) -> bool:
        if not isinstance(value, str) or len(value) != 10:
            return False
        try:
            return datetime.fromisoformat(value).date().isoformat() == value
        except ValueError:
            return False

    top_numbers = {
        "total_cost_usd", "attributed_cost_usd",
    }
    top_counts = {
        "total_tokens", "total_calls", "attributed_ingestions",
    }
    if not all(finite_number(data[key]) for key in top_numbers):
        return False
    if not all(nonnegative_int(data[key]) for key in top_counts):
        return False

    row_fields = {
        "by_call_type": (
            {"key", "cost_usd", "calls", "tokens"},
            lambda row: isinstance(row["key"], str)
            and finite_number(row["cost_usd"])
            and nonnegative_int(row["calls"])
            and nonnegative_int(row["tokens"]),
        ),
        "by_model": (
            {"key", "cost_usd", "calls", "tokens"},
            lambda row: isinstance(row["key"], str)
            and finite_number(row["cost_usd"])
            and nonnegative_int(row["calls"])
            and nonnegative_int(row["tokens"]),
        ),
        "by_day": (
            {"day", "cost_usd"},
            lambda row: day_string(row["day"]) and finite_number(row["cost_usd"]),
        ),
        "per_ingestion": (
            {"id", "call_type", "cost_usd", "item_count"},
            lambda row: nonnegative_int(row["id"])
            and isinstance(row["call_type"], str)
            and finite_number(row["cost_usd"])
            and nonnegative_int(row["item_count"]),
        ),
        "cost_by_day_model": (
            {"day", "model", "cost_usd", "calls", "tokens"},
            lambda row: day_string(row["day"])
            and isinstance(row["model"], str)
            and finite_number(row["cost_usd"])
            and nonnegative_int(row["calls"])
            and nonnegative_int(row["tokens"]),
        ),
        "cost_by_day_call_type": (
            {"day", "call_type", "cost_usd", "calls"},
            lambda row: day_string(row["day"])
            and isinstance(row["call_type"], str)
            and finite_number(row["cost_usd"])
            and nonnegative_int(row["calls"]),
        ),
        "cost_by_day_summary": (
            {"day", "cost_usd", "calls", "tokens"},
            lambda row: day_string(row["day"])
            and finite_number(row["cost_usd"])
            and nonnegative_int(row["calls"])
            and nonnegative_int(row["tokens"]),
        ),
        "cost_by_day_ingestion": (
            {"day", "ingestion_id"},
            lambda row: day_string(row["day"]) and nonnegative_int(row["ingestion_id"]),
        ),
    }
    return all(
        isinstance(data[key], list)
        and all(isinstance(row, dict) and fields.issubset(row) and predicate(row)
                for row in data[key])
        for key, (fields, predicate) in row_fields.items()
    )


def _get_api_call_log_dashboard_snapshot(ingestion_ids: list[int]) -> dict | None:
    """Read the additive snapshot, returning None only for rollout absence/invalidity."""
    try:
        response = _client().rpc(
            "api_call_log_dashboard_snapshot",
            {"p_ingestion_ids": list(ingestion_ids)},
        ).execute()
    except APIError as e:
        if not _is_missing_rpc(e, "api_call_log_dashboard_snapshot"):
            raise
        print("[dashboard] migration 059 is not applied; cost snapshot is unavailable: "
              f"{getattr(e, 'code', None)} {getattr(e, 'message', e)}", flush=True)
        return None

    data = response.data
    if data is None:
        print("[dashboard] migration 059 has no cost snapshot yet; using the legacy cost RPC", flush=True)
        return None
    if not _valid_dashboard_cost_snapshot(data):
        print("[dashboard] cost snapshot is incomplete or not an object; using the legacy cost RPC", flush=True)
        return None
    return data


def get_api_call_log_dashboard(ingestion_ids: list[int]) -> dict | None:
    """Return the dashboard cost contract from the snapshot when available.

    Migration 059's snapshot RPC avoids recalculating the full api_call_log on
    every request and completes only the requested ingestion IDs. During rollout,
    an absent/empty/invalid snapshot falls back to the exact 052 RPC. Missing
    migration errors are the only expected fallback; other API errors propagate
    so a database failure is never presented as zero cost.

    None is returned only when the legacy dashboard RPC is not installed.
    """
    snapshot = _get_api_call_log_dashboard_snapshot(ingestion_ids)
    if snapshot is not None:
        return snapshot

    try:
        response = _client().rpc("api_call_log_dashboard", {"p_ingestion_ids": list(ingestion_ids)}).execute()
    except APIError as e:
        if not _is_missing_rpc(e, "api_call_log_dashboard"):
            raise
        print(f"[dashboard] migration 036 is not applied; api_call_log_dashboard is unavailable: "
              f"{getattr(e, 'code', None)} {getattr(e, 'message', e)}", flush=True)
        return None
    data = response.data
    if not isinstance(data, dict):
        raise TypeError("api_call_log_dashboard RPC returned a non-object response")
    return data


def get_api_call_log_rows() -> list[dict]:
    """Every api_call_log row (narrow columns only, no `label`), for the
    dashboard's cost aggregates -- grouped/summed in Python by dashboard.py
    (by call_type, by model, by day, by ingestion_queue_id).
    """
    return _paginated_select(
        "api_call_log",
        "ingestion_queue_id, call_type, model, prompt_tokens, completion_tokens, cost_usd, item_count, call_count, created_at",
        order_by=("id",),
    )


def get_dashboard_content_summary() -> dict | None:
    """Call migration 048's compact content/ingestion dashboard summary.

    ``None`` is reserved for the migration-not-applied case (or an invalid
    non-object RPC response). An API failure after installation is raised rather
    than falling back to the old multi-read dashboard path.
    """
    try:
        response = _client().rpc("dashboard_content_summary", {}).execute()
    except APIError as e:
        if not _is_missing_rpc(e, "dashboard_content_summary"):
            raise
        print("[dashboard] migration 048 is not applied; dashboard_content_summary is unavailable", flush=True)
        return None
    except KeyError:
        # Unit/offline callers may intentionally have no Supabase configuration;
        # there is no API response to classify in that case.
        print("[dashboard] no Supabase client configured; using legacy dashboard reads", flush=True)
        return None
    if not isinstance(response.data, dict):
        print("[dashboard] dashboard_content_summary returned a non-object response; using legacy reads", flush=True)
        return None
    return response.data


DASHBOARD_FAILURE_COLUMNS = (
    "status, id, url, error_message, requested_by_user_id, requested_by_agent, created_at, updated_at"
)
DASHBOARD_FAILURE_COLUMNS_LEGACY = (
    "status, id, url, error_message, requested_by_user_id, created_at, updated_at"
)


def get_dashboard_failures(limit: int = 100, page: int = 1) -> dict:
    """Fetch one bounded, newest-first page of error rows for the owner dashboard.

    ``limit`` is capped at 100 so the endpoint never turns into an unbounded
    history download. ``page`` is an offset-based cursor expressed as a page
    number; PostgREST's range remains usable past its 1000-row response cap.
    ``total_count`` is read with a HEAD count query, while the data query only
    selects fields rendered by the dashboard.
    """
    if not 1 <= limit <= 100:
        raise ValueError("Dashboard failure limit must be between 1 and 100")
    if page < 1:
        raise ValueError("Dashboard failure page must be at least 1")

    try:
        client = _client()
    except KeyError:
        legacy_rows = list_ingestions(status="error")
        total_count = len(legacy_rows)
        start = (page - 1) * limit
        rows = legacy_rows[start:start + limit]
        return {
            "failures": rows,
            "total_count": total_count,
            "has_more": start + len(rows) < total_count,
            "next_cursor": str(page + 1) if start + len(rows) < total_count else None,
        }

    count_query = client.table("ingestion_queue").select("id", count="exact", head=True).eq("status", "error")
    total_count = _execute(count_query).count or 0
    start = (page - 1) * limit

    def fetch(columns: str) -> list[dict]:
        query = (
            client.table("ingestion_queue")
            .select(columns)
            .eq("status", "error")
            .order("created_at", desc=True)
            .order("id", desc=True)
            .range(start, start + limit - 1)
        )
        return _execute(query).data or []

    try:
        rows = fetch(DASHBOARD_FAILURE_COLUMNS)
    except Exception as exc:
        if not is_missing_column(exc, "requested_by_agent"):
            raise
        print("[dashboard] migration 041 is not applied; omitting requested_by_agent from failures", flush=True)
        rows = fetch(DASHBOARD_FAILURE_COLUMNS_LEGACY)

    end = start + len(rows)
    return {
        "failures": rows,
        "total_count": total_count,
        "has_more": end < total_count,
        "next_cursor": str(page + 1) if end < total_count else None,
    }


# --- News section (migration 026) -------------------------------------------
# The home page's "news du jour": articles from the owner's curated media,
# restricted to funding / partnership / acquisition. Fetching, parsing and
# classification live in news.py; this is only the persistence layer.

_NEWS_CATEGORIES = frozenset({"funding", "partnership", "acquisition", "other"})
_NEWS_SHOWN_CATEGORIES = ("funding", "partnership", "acquisition")
# What "News sans startup dans la base" (/review) asks the owner about: a round or an acquisition whose company
# is not in the base. A partnership the matcher found no startup in is never a startup round -- it was central
# banks and oil majors cooperating (Bloomberg Línea, Julien 2026-10-22) -- so it stays on the home page's feed
# but is not sent to review. Filtered in the query, so the list and the badge's count agree by construction.
_NEWS_REVIEW_CATEGORIES = ("funding", "acquisition")
_NEWS_CLASSIFIERS = frozenset({"keywords", "jev"})
# These are the configured Asian media whose historical articles must not enter
# /review. Keep this as an explicit, reversible host policy: unrelated sources,
# including inactive ones, remain visible. Matching is exact after
# normalize_domain(), so a different subdomain is intentionally not included.
_NEWS_REVIEW_HIDDEN_ASIAN_HOSTS = frozenset({
    "prtimes.jp",
    "tmtpost.com",
    "thebridge.jp",
    "besuccess.com",
})


def list_news_sources(active_only: bool = True) -> list[dict]:
    """The curated media, oldest first (which is also the order they were added
    in, i.e. the order the CLI's --list prints and its ids follow).
    """
    client = _client()
    query = client.table("news_sources").select("*").order("id")
    if active_only:
        query = query.eq("active", True)
    return _execute(query).data or []


def add_news_source(name: str, feed_url: str, site_url: str | None = None) -> dict:
    """Add a media. feed_url is unique, so re-adding one raises APIError 23505
    rather than silently creating a second row polled in parallel.
    """
    name = (name or "").strip()
    feed_url = (feed_url or "").strip()
    if not name or not feed_url:
        raise ValueError("A news source needs both a name and a feed URL.")
    client = _client()
    response = _execute(client.table("news_sources").insert({
        "name": name, "feed_url": feed_url, "site_url": site_url,
    }))
    if not response.data:
        raise ValueError("news_sources insert returned no row")
    return response.data[0]


def set_news_source_active(source_id: int, active: bool) -> None:
    """Pause/resume polling. Items already stored for the source are kept and
    keep showing: disabling a media means "stop fetching", not "retract".
    """
    client = _client()
    response = _execute(client.table("news_sources").update({"active": active}).eq("id", source_id))
    if not response.data:
        raise ValueError(f"news_sources row {source_id} not found")


def mark_news_source_fetched(source_id: int, error: str | None = None) -> None:
    """Record the outcome of a refresh pass on the source row. Always clears
    last_error on success, so a source that recovers doesn't keep showing a
    stale failure.
    """
    client = _client()
    _execute_retryable(client.table("news_sources").update({
        "last_fetched_at": _now_iso(), "last_error": error,
    }).eq("id", source_id))


def existing_news_keys(url_keys: list[str]) -> set[str]:
    """Which of these url_keys are already stored -- one query for a whole
    feed's worth of items, so a refresh pass doesn't do a round trip per
    article. Chunked because a feed can carry more ids than a URL-encoded
    `in_` filter should hold.
    """
    keys = [k for k in set(url_keys) if k]
    if not keys:
        return set()
    client = _client()
    found: set[str] = set()
    for i in range(0, len(keys), 200):
        chunk = keys[i:i + 200]
        rows = _execute(client.table("news_items").select("url_key").in_("url_key", chunk)).data or []
        found.update(r["url_key"] for r in rows)
    return found


def save_news_item(item: dict) -> dict | None:
    """Insert one classified article. Returns None if url_key is already taken
    (unique_violation 23505) -- two refresh passes overlapping, or two sources
    carrying the same article, is an expected race, not an error: the row that
    won is the same article with the same category.

    Also skip an existing publisher/title/publication-time identity: RSS may
    replace a ?p= alias with a permalink. This check is not a unique constraint
    against concurrent alias inserts; review readers dedupe those too. No URL
    resolution or archive rewrite is needed.
    """
    if item.get("category") not in _NEWS_CATEGORIES:
        raise ValueError(f"Unknown news category: {item.get('category')!r}. Must be one of {sorted(_NEWS_CATEGORIES)}")
    if item.get("classifier") not in _NEWS_CLASSIFIERS:
        raise ValueError(f"Unknown news classifier: {item.get('classifier')!r}. Must be one of {sorted(_NEWS_CLASSIFIERS)}")
    from news_identity import article_identity
    client = _client()
    if item.get("source_id") and article_identity(item) is not None:
        existing = _execute(client.table("news_items").select("id")
                            .eq("source_id", item["source_id"])
                            .eq("title", item["title"])
                            .eq("published_at", item["published_at"]).limit(1)).data
        if existing:
            return None
    try:
        response = _execute(client.table("news_items").insert(item))
    except APIError as e:
        if e.code == "23505":
            return None
        raise
    return response.data[0] if response.data else None


def list_news_items(since_iso: str, categories: list[str] | None = None, limit: int = 60) -> list[dict]:
    """The news section's query: shown categories only, published since
    `since_iso`, dismissed items excluded, newest first. 'other' rows are
    unreachable from here even if a caller asks for them by name -- they exist
    for dedup and filter audit (migration 026), not for display.
    """
    wanted = [c for c in (categories or _NEWS_SHOWN_CATEGORIES) if c in _NEWS_SHOWN_CATEGORIES]
    if not wanted:
        return []
    client = _client()
    rows = _execute(
        client.table("news_items")
        .select("id, url, title, summary, published_at, category, classifier, confidence, source_id, startup_id, match_state")
        .in_("category", wanted)
        .gte("published_at", since_iso)
        .is_("hidden_at", "null")
        .order("published_at", desc=True)
        .limit(min(max(limit, 1), 200))
    ).data or []
    if not rows:
        return []
    sources = {s["id"]: s for s in list_news_sources(active_only=False)}
    # The startup the matcher linked, so a card can lead to its page (/startup/<domain>,
    # which is what the page is keyed on -- an id would not open anything). One query for
    # the whole list, and a link whose company has since left the map simply resolves to
    # nothing rather than to a dead page.
    linked = {row["startup_id"] for row in rows if row.get("startup_id")}
    subjects = {}
    if linked:
        subjects = {c["id"]: c for c in _execute(
            client.table("compspro").select("id, name, domain, sectors").in_("id", list(linked))).data or []}
    for row in rows:
        source = sources.get(row.pop("source_id")) or {}
        row["source_name"] = source.get("name")
        subject = subjects.get(row.pop("startup_id"))
        # sectors (2026-10-09): the home page's startup pill colours its initial with the first sector's colour.
        row["startup"] = ({"name": subject["name"], "domain": subject["domain"], "sectors": subject.get("sectors") or []}
                          if subject and subject.get("domain") else None)
    return rows


def list_news_items_for_startup(startup_id: str, limit: int = 12) -> list[dict]:
    """The watch articles linked to one startup, newest first, for its page's press list.

    Shown categories only and hidden rows out, the same two filters the home page applies:
    an article the owner hid as a category false positive must not come back on a page.
    'dismissed' cannot occur here -- that state belongs to the unknown ones -- so the
    match_state filter is just 'linked', which is also what makes the startup_id meaningful.
    """
    client = _client()
    rows = _execute(
        client.table("news_items")
        .select("id, url, title, published_at, category, source_id")
        .eq("startup_id", startup_id)
        .eq("match_state", "linked")
        .in_("category", list(_NEWS_SHOWN_CATEGORIES))
        .is_("hidden_at", "null")
        .order("published_at", desc=True)
        .limit(min(max(limit, 1), 50))
    ).data or []
    if not rows:
        return []
    sources = {s["id"]: s for s in list_news_sources(active_only=False)}
    for row in rows:
        row["source_name"] = (sources.get(row.pop("source_id")) or {}).get("name")
    return rows


_NEWS_SEARCH_TERM_RE = re.compile(r"[a-z0-9][a-z0-9.-]{1,62}")


def find_news_items_mentioning(terms: list[str], limit: int = 20) -> list[dict]:
    """Stored watch articles whose title or summary contains one of `terms` (a domain like
    "trent.ai", its stem "trent"), newest first -- a broad substring search, hidden rows
    included: main.ingest's press fallback (press_fallback.py) then reads each article and
    keeps it only if it cites the exact domain, so a substring hit like "entrepreneuriat" for
    "trent" never reaches the extraction. Terms are restricted to lowercase domain characters
    and quoted, so nothing can end the PostgREST or=(...) filter."""
    safe = [t for t in dict.fromkeys(t.lower() for t in terms if t) if _NEWS_SEARCH_TERM_RE.fullmatch(t)]
    if not safe:
        return []
    filters = ",".join(f'{col}.ilike."*{term}*"' for term in safe for col in ("title", "summary"))
    client = _client()
    return _execute(
        client.table("news_items")
        .select("id, url, title, summary, published_at, category, startup_id, match_state")
        .or_(filters)
        .order("published_at", desc=True)
        .limit(min(max(limit, 1), 50))
    ).data or []


def list_news_items_for_reclassification(since_iso: str) -> list[dict]:
    """Every stored article in the window, including the 'other' rows and the
    dismissed ones -- the opposite of list_news_items, which is the display
    query. Re-running a classifier is exactly the case where the rejected rows
    matter: they are where a stricter filter's false negatives are hiding.
    """
    client = _client()
    return _execute(
        client.table("news_items")
        .select("id, title, summary, category, classifier, confidence, published_at")
        .gte("published_at", since_iso)
        .order("published_at", desc=True)
    ).data or []


def update_news_item_category(item_id: int, category: str, classifier: str, confidence: float | None) -> None:
    """Overwrite one article's verdict after a re-classification pass. The old
    verdict is not kept: the run that changes it prints every change, and the
    row's `classifier` column still says who decided the value now stored.
    """
    if category not in _NEWS_CATEGORIES:
        raise ValueError(f"Unknown news category: {category!r}. Must be one of {sorted(_NEWS_CATEGORIES)}")
    if classifier not in _NEWS_CLASSIFIERS:
        raise ValueError(f"Unknown news classifier: {classifier!r}. Must be one of {sorted(_NEWS_CLASSIFIERS)}")
    client = _client()
    response = _execute(client.table("news_items").update({
        "category": category, "classifier": classifier, "confidence": confidence,
    }).eq("id", item_id))
    if not response.data:
        raise ValueError(f"news_items row {item_id} not found")


def hide_news_item(item_id: int) -> dict:
    """Dismiss a false positive from the home page. Never deletes the row: the
    filter's mistake stays on record (and keeps its url_key reserved, so the
    next refresh doesn't re-classify and re-show the same article).
    """
    client = _client()
    response = _execute(client.table("news_items").update({"hidden_at": _now_iso()}).eq("id", item_id))
    if not response.data:
        raise ValueError(f"news_items row {item_id} not found")
    return response.data[0]


def count_news_items_by_category(since_iso: str) -> dict[str, int]:
    """Per-category counts over the same window as list_news_items, for the
    section's filter chips. Counts hidden items out, same as the list.
    """
    client = _client()
    rows = _execute(
        client.table("news_items")
        .select("category")
        .in_("category", list(_NEWS_SHOWN_CATEGORIES))
        .gte("published_at", since_iso)
        .is_("hidden_at", "null")
    ).data or []
    counts = {c: 0 for c in _NEWS_SHOWN_CATEGORIES}
    for row in rows:
        counts[row["category"]] = counts.get(row["category"], 0) + 1
    return counts


# --- Linking an article to a known startup (migration 027) -------------------

_NEWS_MATCH_STATES = frozenset({"pending", "linked", "unknown", "dismissed"})


_NEWS_MATCHING_COLUMNS = "id, name, name_native, domain, created_at"
# shortcut: one cache per process, so a row changed by a script or in Supabase shows up after at most this
# delay; shorten it (or restart the service) if that ever matters.
_NEWS_MATCHING_TTL_S = 6 * 3600
_news_matching_cache: dict = {"rows": None, "at": 0.0}
_news_matching_lock = threading.Lock()


def _refresh_news_matching_row(startup_id) -> None:
    """Re-read one just-written startup into the cached list, instead of downloading all of them again.
    Never raises: the write it follows already succeeded. A failed read drops the cache."""
    with _news_matching_lock:
        rows = _news_matching_cache["rows"]
        if rows is None:
            return
        try:
            fresh = _execute(_client().table("compspro").select(_NEWS_MATCHING_COLUMNS)
                             .eq("id", startup_id).limit(1)).data or []
            _news_matching_cache["rows"] = [r for r in rows if r["id"] != startup_id] + fresh
        except Exception as e:
            _news_matching_cache["rows"] = None
            print(f"[news matching] startup {startup_id} unreadable, full reload next time: {e}", flush=True)


def list_startups_for_news_matching() -> list[dict]:
    """Every startup's id, names and domain, for news.py's candidate index.

    Paginated explicitly: a plain select() stops at PostgREST's default 1000
    rows, which is a silent wrong answer here rather than an error -- the first
    measurement of this feature ran on the alphabetical first 1000 of 3265 and
    reported nothing but false positives, because the startups the articles
    were actually about were in the 2265 rows that never arrived.

    Cached: re-downloading the whole list ~200 times a day was the largest Supabase egress (2026-12-24).
    save_startup and the reroll keep it current row by row. The rows are shared: callers must not modify them.
    """
    with _news_matching_lock:
        cached = _news_matching_cache
        if cached["rows"] is None or time.monotonic() - cached["at"] >= _NEWS_MATCHING_TTL_S:
            client = _client()
            rows = select_all(lambda: client.table("compspro").select(_NEWS_MATCHING_COLUMNS), ("id",))
            cached.update(rows=rows, at=time.monotonic())
        return list(cached["rows"])


def established_startup_ids(ids) -> set:
    """-> the subset of these compspro ids whose admission is 'established' (an incumbent, not a startup).

    /review's acquisition queue hides the targets such a company bought (Intuit -> Mailchimp, Julien 2026-10-22).
    One primary-key read per hundred ids, only for the acquirers of the queue's own target lines. Raises on a
    failed read: the caller decides what an unreadable answer means.
    """
    ids = sorted({str(i) for i in ids if i})
    if not ids:
        return set()
    client = _client()
    out = set()
    for i in range(0, len(ids), 100):
        rows = _execute(client.table("compspro").select("id")
                        .in_("id", ids[i:i + 100]).eq("admission", "established")).data or []
        out.update(str(r["id"]) for r in rows if r.get("id") is not None)
    return out


def set_news_item_match(item_id: int, startup_id: str | None, confidence: float | None,
                        match_state: str, candidate_id: str | None = None) -> None:
    """Record who an article is about (migration 027). Called by the refresh
    pass right after the row is inserted, and again by `news.py --rematch`.

    candidate_id is the startup Jev nearly matched and refused below
    MATCH_MIN_CONFIDENCE (migration 063): it belongs to 'unknown' and nowhere
    else -- a linked row HAS its startup, and a dismissed one is a closed
    question. Always written, so a later pass that finds no candidate clears a
    stale one instead of leaving /review a confirm button for the wrong company.
    """
    if match_state not in _NEWS_MATCH_STATES:
        raise ValueError(f"Unknown news match state: {match_state!r}. Must be one of {sorted(_NEWS_MATCH_STATES)}")
    if match_state == "linked" and not startup_id:
        raise ValueError("match_state='linked' needs a startup_id")
    if match_state != "linked" and startup_id:
        raise ValueError(f"match_state={match_state!r} must not carry a startup_id")
    if candidate_id and match_state != "unknown":
        raise ValueError(f"match_state={match_state!r} must not carry a match_candidate_id")
    client = _client()
    response = _execute(client.table("news_items").update({
        "startup_id": startup_id,
        "match_confidence": confidence,
        "match_state": match_state,
        "match_candidate_id": candidate_id,
        "match_candidate_via": None,  # a Jev candidate, or none (migration 077)
        "matched_at": _now_iso(),
    }).eq("id", item_id))
    if not response.data:
        raise ValueError(f"news_items row {item_id} not found")


def list_news_items_to_review(limit: int = 100, skip=None) -> list[dict]:
    """The "a revoir" list: funding / acquisition articles whose subject is not in the
    base, newest first (partnerships are not reviewed: _NEWS_REVIEW_CATEGORIES). Dismissed rows are excluded (the owner has looked), and
    so are the ones hidden from the home page -- an article dismissed as a
    category false positive is not a startup to add either. URL aliases of the
    same publisher/title/publication instant count once, before the limit.

    skip(row) -> True leaves a row out before the limit (review.py: an article
    whose headline subject is a startup the base now has). Read-only.
    """
    rows = []
    cap = min(max(limit, 1), 500)
    for row in _news_articles_to_review(skip):
        rows.append(row)
        if len(rows) >= cap:
            break
    if not rows:
        return []
    sources = {s["id"]: s for s in list_news_sources(active_only=False)}
    for row in rows:
        row["source_name"] = (sources.get(row.pop("source_id")) or {}).get("name")
    return rows


def count_news_items_to_review(skip=None) -> int:
    """How many articles are waiting in the "a revoir" list, for a badge/count
    next to it. Same filters as list_news_items_to_review (skip included), no limit.
    """
    return sum(1 for _ in _news_articles_to_review(skip))


def list_news_items_for_linkup_search(limit: int = 100) -> list[dict]:
    """Bounded Startup Researcher queue for Linkup, with source_id intact."""
    from news_identity import article_identity

    cap = min(max(limit, 1), 500)
    client = _client()
    seen, out, offset, page_size = set(), [], 0, 500
    while len(out) < cap:
        rows = _execute(
            client.table("news_items")
            .select("id, url, title, summary, published_at, category, confidence, match_confidence, "
                    "match_candidate_id, source_id")
            .eq("source_id", 15)
            .eq("match_state", "unknown")
            .in_("category", list(_NEWS_REVIEW_CATEGORIES))
            .is_("hidden_at", "null")
            .order("published_at", desc=True).order("id", desc=True)
            .range(offset, offset + page_size - 1)
        ).data or []
        for row in rows:
            key = article_identity(row)
            if key is not None and key in seen:
                continue
            if key is not None:
                seen.add(key)
            out.append(row)
            if len(out) >= cap:
                break
        if len(rows) < page_size:
            break
        offset += page_size
    return out


def _news_review_hidden_source_ids() -> set:
    """Source ids whose /review articles are hidden by the reversible read filter.

    Resolve ids from ``news_sources`` using the exact normalized host of the
    configured site/feed (or legacy ``host`` field), regardless of ``active``.
    The ids are never hard-coded, so a restore or reseed cannot retarget the
    filter. A subdomain remains visible because the host match is exact.
    """
    hidden = set()
    for source in list_news_sources(active_only=False):
        if source.get("id") is None:
            continue
        hosts = {
            normalize_domain(value)
            for value in (source.get("host"), source.get("site_url"), source.get("feed_url"))
            if value
        }
        if hosts & _NEWS_REVIEW_HIDDEN_ASIAN_HOSTS:
            hidden.add(source["id"])
    return hidden


def _news_articles_to_review(skip=None):
    """Unique articles before the display cap; paginate beyond PostgREST's row cap.

    Keep the newest row order stable (id breaks publication-time ties). Use source
    ids, not display names: two publishers with the same label are not aliases.
    Articles from explicitly configured Asian sources are skipped while walking
    all pages, before the caller's limit is applied.
    """
    from news_identity import article_identity
    hidden_source_ids = _news_review_hidden_source_ids()
    client = _client()
    seen = set()
    offset, page_size = 0, 500
    while True:
        rows = _execute(
            client.table("news_items")
            .select("id, url, title, summary, published_at, category, confidence, match_confidence, "
                    "match_candidate_id, match_candidate_via, source_id")
            .eq("match_state", "unknown")
            .in_("category", list(_NEWS_REVIEW_CATEGORIES))
            .is_("hidden_at", "null")
            .order("published_at", desc=True).order("id", desc=True)
            .range(offset, offset + page_size - 1)
        ).data or []
        for row in rows:
            key = article_identity(row)
            if key is not None and key in seen:
                continue
            if key is not None:
                seen.add(key)
            if row.get("source_id") in hidden_source_ids:
                continue
            if skip is not None and skip(row):
                continue
            yield row
        if len(rows) < page_size:
            break
        offset += page_size


def dismiss_news_review(item_id: int, queued_ingestion_id: int | None = None) -> dict:
    """The owner dealt with an "a revoir" article: the line leaves the list either way, and
    which of the two moves it was shows in queued_ingestion_id (migration 033).

    Without it: the company is not a startup for this map (a listed group, a fund, a foreign
    conglomerate). With it: the owner pasted the company's site and queued it, so the article
    is waiting on that ingestion -- link_news_items_for_ingestion turns it into a real link
    once the startup exists. All still-unknown URL aliases of that exact article
    receive the same decision, so the next alias cannot resurface on refresh.
    Neither touches hidden_at, which means something else entirely (that the
    CATEGORY was wrong). Other publishers' coverage is not an alias.
    """
    from news_identity import article_identity
    client = _client()
    targets = _execute(client.table("news_items")
                       .select("id, source_id, title, published_at")
                       .eq("id", item_id).eq("match_state", "unknown").limit(1)).data or []
    if not targets:
        raise ValueError(f"news_items row {item_id} is not awaiting review")
    target = targets[0]
    query = client.table("news_items").update({
        "match_state": "dismissed",
        "matched_at": _now_iso(),
        "queued_ingestion_id": queued_ingestion_id,
    }).eq("match_state", "unknown")
    if target.get("source_id") and article_identity(target) is not None:
        # One PATCH handles the exact article's aliases together. Adding queues
        # every alias for the existing ingestion relinker; ignoring queues none.
        for col in ("source_id", "title", "published_at"):
            query = query.eq(col, target[col])
    else:
        query = query.eq("id", item_id)
    response = _execute(query)
    if not response.data:
        raise ValueError(f"news_items row {item_id} is not awaiting review")
    if queued_ingestion_id is not None:
        # The ingestion may have ended before this write, so its own follow-up found no article waiting.
        try:
            ingestion = get_ingestion(queued_ingestion_id) or {}
            startup_id = (ingestion.get("result") or {}).get("id")
            if ingestion.get("status") == "done" and startup_id:
                link_news_items_for_ingestion(queued_ingestion_id, startup_id)
            elif ingestion.get("status") == "error":
                reopen_news_items_for_ingestion(queued_ingestion_id)
        except Exception as e:
            print(f"[review] article {item_id}: outcome of ingestion {queued_ingestion_id} not applied: "
                  f"{type(e).__name__}: {e}", flush=True)
    return next((r for r in response.data if r["id"] == item_id), response.data[0])


def owner_linked_news_items(ingestion_id: int) -> list[dict]:
    """The /review articles the owner queued this ingestion from (dismiss_news_review's queued_ingestion_id), or []
    when an agent queued it: only the owner's own article-to-site pairing is identity evidence (main.ingest)."""
    client = _client()
    rows = _execute(client.table("ingestion_queue").select("requested_by_user_id, requested_by_agent")
                    .eq("id", ingestion_id).limit(1)).data or []
    if not rows or rows[0].get("requested_by_agent") or rows[0].get("requested_by_user_id") is None:
        return []
    return _execute(client.table("news_items").select("id, url, title")
                    .eq("queued_ingestion_id", ingestion_id).order("id").limit(5)).data or []


# Measured 2026-12-24: known duplicates at 0.67-0.74 (one missed at 0.29); 54 wrong refusals, all at 0.25 or less.
DUPLICATE_MIN_CONFIDENCE = 0.5


def waiting_news_candidate(ingestion_id: int, domain: str) -> dict | None:
    """The existing admitted fiche that the /review articles waiting on this ingestion already name as their
    match_candidate_id, when `domain` is not on the map yet (a new fiche would duplicate it); else None.
    match_candidate_id also stores the startups Jev clearly refused (migration 063), so only a probable one counts:
    Jev at DUPLICATE_MIN_CONFIDENCE or more, or a body_anchor (its Jev score is about another candidate).
    One news_items read in the common case (no candidate waiting)."""
    client = _client()
    ids = sorted({str(r["match_candidate_id"]) for r in _execute(
        client.table("news_items").select("match_candidate_id, match_confidence, match_candidate_via")
        .eq("queued_ingestion_id", ingestion_id).not_.is_("match_candidate_id", "null")).data or []
        if r.get("match_candidate_via") == "body_anchor"
        or (r.get("match_confidence") or 0) >= DUPLICATE_MIN_CONFIDENCE})
    if not ids or _execute(client.table("compspro").select("id").eq("domain", domain).limit(1)).data:
        return None
    rows = _execute(client.table("compspro").select("id, name, domain, admission").in_("id", ids)).data or []
    return next((r for r in rows if is_admitted(r)), None)


def reopen_news_items_for_ingestion(ingestion_id: int) -> None:
    """A failed ingestion's articles go back on /review. queued_ingestion_id stays, so a retry still links them."""
    _execute(_client().table("news_items").update({"match_state": "unknown", "matched_at": _now_iso()})
             .eq("queued_ingestion_id", ingestion_id).eq("match_state", "dismissed"))


def link_news_items_for_ingestion(ingestion_id: int, startup_id: str) -> list[dict]:
    """Attach the articles that were waiting on one ingestion to the startup it produced
    (migration 033). Called by the worker right after an ingestion lands.

    The link is the owner's own answer, so no confidence is stored: match_confidence stays
    whatever the matcher last measured, which keeps "the candidate that missed the bar" --
    the number that tunes that bar -- readable afterwards.

    A funding article is also queued for extraction (facts_state='pending'), which is what
    migration 030 does for an article the matcher linked by itself. Whether that queue is
    ever drained is NEWS_FACTS's business, not this function's.

    -> the rows it linked ([] when nothing was waiting). Never raises on there being
    nothing to do: most ingestions have no article behind them.
    """
    client = _client()
    waiting = _execute(
        client.table("news_items").select("id, category, title")
        .eq("queued_ingestion_id", ingestion_id)
    ).data or []
    linked = []
    for row in waiting:
        payload = {
            "startup_id": startup_id,
            "match_state": "linked",
            "matched_at": _now_iso(),
            "queued_ingestion_id": None,
        }
        if row.get("category") == "funding":
            payload["facts_state"] = "pending"
        response = _execute(client.table("news_items").update(payload).eq("id", row["id"]))
        if response.data:
            linked.append(response.data[0])
    return linked


def list_body_rematch_candidates(since_iso: str) -> list[dict]:
    """Recent unknown funding news with a refused candidate; acquisitions need event-scope review."""
    client = _client()
    return select_all(lambda: client.table("news_items")
                      .select("id, source_id, url, title, category, match_candidate_id, created_at")
                      .eq("match_state", "unknown")
                      .eq("category", "funding")
                      .not_.is_("match_candidate_id", "null")
                      .gte("created_at", since_iso)
                      .is_("hidden_at", "null"), ("id",))


def list_body_anchor_candidates(since_iso: str) -> list[dict]:
    """Recent unknown funding news, with or without a Jev candidate, not already carrying a body-anchor one."""
    client = _client()
    return select_all(lambda: client.table("news_items")
                      .select("id, source_id, url, title, category, match_candidate_id, created_at")
                      .eq("match_state", "unknown")
                      .eq("category", "funding")
                      .is_("match_candidate_via", "null")
                      .gte("created_at", since_iso)
                      .is_("hidden_at", "null"), ("id",))


def propose_news_item_candidate(item_id: int, startup_id: str, expected_candidate_id: str | None) -> bool:
    """news_rematch's body-anchor proposal (migration 077): replace the displayed candidate, never link. Written
    only if the row is still a visible unknown funding article with the candidate read before the page fetch.
    -> whether a row was updated."""
    if not startup_id:
        raise ValueError("propose_news_item_candidate needs a startup_id")
    client = _client()
    query = (client.table("news_items")
             .update({"match_candidate_id": startup_id, "match_candidate_via": "body_anchor"})
             .eq("id", item_id).eq("match_state", "unknown").eq("category", "funding")
             .is_("hidden_at", "null").is_("match_candidate_via", "null"))
    query = (query.is_("match_candidate_id", "null") if expected_candidate_id is None
             else query.eq("match_candidate_id", expected_candidate_id))
    return bool(_execute(query).data)


def list_unknown_news_items() -> list[dict]:
    """Every article still at match_state='unknown' in a shown category and not hidden -- the rows
    news_rematch.py may link to a startup added since. Paginated (PostgREST caps a select at 1000)."""
    client = _client()
    return select_all(lambda: client.table("news_items")
                      .select("id, source_id, url, title, category, match_candidate_id, match_confidence, published_at, created_at")
                      .eq("match_state", "unknown")
                      .in_("category", list(_NEWS_SHOWN_CATEGORIES))
                      .is_("hidden_at", "null"), ("id",))


def link_unknown_news_item(item_id: int, startup_id: str, category: str | None,
                           *, expected_candidate_id: str | None = None,
                           expected_review_queue: bool = False) -> dict | None:
    """Link one article news_rematch.py mapped to `startup_id`, with the same payload as
    link_news_items_for_ingestion: match_confidence is kept, a funding article is queued for
    extraction (facts_state='pending'; drained only when NEWS_FACTS=1). Guarded on
    match_state='unknown', so a row the owner or another pass handled meanwhile is left alone.
    -> the updated row, or None when it was no longer 'unknown'."""
    if not startup_id:
        raise ValueError("link_unknown_news_item needs a startup_id")
    payload = {
        "startup_id": startup_id,
        "match_state": "linked",
        "matched_at": _now_iso(),
        "queued_ingestion_id": None,
    }
    if category == "funding":
        payload["facts_state"] = "pending"
    client = _client()
    query = client.table("news_items").update(payload).eq("id", item_id).eq("match_state", "unknown")
    if expected_candidate_id is not None:
        query = (query.eq("match_candidate_id", expected_candidate_id)
                 .eq("category", category).is_("hidden_at", "null"))
    if expected_review_queue:
        query = query.in_("category", list(_NEWS_REVIEW_CATEGORIES)).is_("hidden_at", "null")
    response = _execute(query)
    return (response.data or [None])[0]


def link_review_news_item(item_id: int, startup_id: str) -> dict | None:
    """Attach an /review ``news_items`` row to an existing admitted compspro startup.

    Both the startup and the visible review-queue context are checked server-side;
    the final update remains guarded on ``match_state='unknown'``.
    """
    if not startup_id:
        raise ValueError("review link needs a startup_id")
    client = _client()
    startups = _execute(client.table("compspro").select("id, admission")
                         .eq("id", startup_id).limit(1)).data or []
    if not startups or not is_admitted(startups[0]):
        raise ValueError("startup is missing or not admitted")
    rows = _execute(client.table("news_items").select("id, category")
                    .eq("id", item_id).eq("match_state", "unknown")
                    .in_("category", list(_NEWS_REVIEW_CATEGORIES))
                    .is_("hidden_at", "null").limit(1)).data or []
    if not rows:
        raise ValueError(f"news_items row {item_id} is not in the review queue")
    return link_unknown_news_item(item_id, str(startup_id), rows[0]["category"],
                                  expected_review_queue=True)


def link_news_item_to_its_candidate(item_id: int, startup_id: str) -> dict | None:
    """The owner's « C'est elle » on /review (migration 063): link the article to the startup Jev
    nearly matched and refused. `startup_id` is what the page showed, and it is only accepted when
    it IS the row's stored match_candidate_id -- the client never gets to name the startup an
    article is about. The category comes from the row too, for the same reason.

    ValueError when the row is gone or its candidate is not the posted one (a page loaded before
    another pass rewrote the candidate). -> link_unknown_news_item's row, or None when the row left
    'unknown' meanwhile.
    """
    client = _client()
    rows = _execute(client.table("news_items").select("id, category, match_candidate_id")
                    .eq("id", item_id).limit(1)).data or []
    if not rows:
        raise ValueError(f"news_items row {item_id} not found")
    candidate = rows[0].get("match_candidate_id")
    if not candidate or str(candidate) != str(startup_id):
        raise ValueError(f"news_items row {item_id} has no such match candidate")
    return link_unknown_news_item(item_id, str(candidate), rows[0].get("category"))


def queue_counterparty_decisions(ingestion_id: int, pairs: list[dict]) -> int:
    """Remember which deal counterparties an ingestion is going to answer (migration 034).

    `pairs` is [{"acquirer_key", "target_key", "side"}], straight from the /review row the owner
    pasted the site on. -> how many were recorded. Nothing to do for an empty list, no query.
    """
    rows = [{"ingestion_id": ingestion_id, "acquirer_key": p["acquirer_key"],
             "target_key": p["target_key"], "side": p["side"]}
            for p in pairs if p.get("acquirer_key") and p.get("target_key") and p.get("side")]
    if not rows:
        return 0
    client = _client()
    _execute(client.table("queued_counterparty_decisions").upsert(
        rows, on_conflict="ingestion_id,acquirer_key,target_key,side"))
    return len(rows)


def take_queued_counterparty_decisions(ingestion_id: int) -> list[dict]:
    """The pairs waiting on one ingestion, removed as they are handed over (migration 034).

    Read-then-delete rather than a flag: once the decision is written to
    funding_counterparty_links there is nothing left to remember, and a row left behind would
    be re-decided by every later pass over the same queue row.
    """
    client = _client()
    rows = _execute(
        client.table("queued_counterparty_decisions")
        .select("acquirer_key, target_key, side")
        .eq("ingestion_id", ingestion_id)
    ).data or []
    if rows:
        _execute(client.table("queued_counterparty_decisions").delete().eq("ingestion_id", ingestion_id))
    return rows


def list_news_items_for_rematching(since_iso: str) -> list[dict]:
    """Every shown-category article in the window whatever its match state, for
    `news.py --rematch`: re-running the matcher has to be able to revisit a
    'linked' row (the confirmation bar moved) and a 'pending' one (the row
    predates migration 027), not just the unknowns.
    """
    client = _client()
    rows = _execute(
        client.table("news_items")
        .select("id, title, summary, url, category, match_state, startup_id, match_confidence, "
                "match_candidate_id, match_candidate_via, source_id")
        .in_("category", list(_NEWS_SHOWN_CATEGORIES))
        .gte("published_at", since_iso)
        .order("published_at", desc=True)
    ).data or []
    # The outlet's name is part of what the confirmation question is shown, so
    # a rematch has to hand the matcher the same state a live refresh would.
    # source_id itself is kept (not popped): a rematch also needs it to recognise a source whose
    # relay carries no summary (news._wants_relay_match_text), the same way a live refresh does.
    sources = {s["id"]: s for s in list_news_sources(active_only=False)} if rows else {}
    for row in rows:
        row["source_name"] = (sources.get(row["source_id"]) or {}).get("name")
    return rows


# --- Extracting a linked article into funding facts (migration 030) ----------

_NEWS_FACTS_STATES = frozenset({"pending", "extracted", "no_round", "error"})


def queue_news_item_for_facts(item_id: int) -> None:
    """Mark a linked funding article as waiting to be extracted into a round.

    Separate from set_news_item_match on purpose: the matcher answers "who is this
    about", which is true of all three categories, while only a funding article is
    worth a round. Idempotent, and never raises on a missing row -- the queue is an
    optimisation of the refresh pass, not part of what makes the article stored.
    """
    client = _client()
    _execute(client.table("news_items").update({"facts_state": "pending"}).eq("id", item_id))


def list_news_items_awaiting_facts(limit: int = 20) -> list[dict]:
    """The extraction queue, newest first: linked funding articles marked 'pending'.

    match_state and category are re-checked here rather than trusted from the queue
    flag, so an article the owner has since dismissed or recategorised cannot be
    turned into a fact by a worker that started before.
    """
    client = _client()
    rows = _execute(
        client.table("news_items")
        .select("id, url, title, summary, published_at, startup_id, source_id")
        .eq("facts_state", "pending")
        .eq("match_state", "linked")
        .eq("category", "funding")
        .is_("hidden_at", "null")
        .order("published_at", desc=True)
        .limit(min(max(limit, 1), 100))
    ).data or []
    if not rows:
        return []
    sources = {s["id"]: s for s in list_news_sources(active_only=False)}
    for row in rows:
        row["source_name"] = (sources.get(row.pop("source_id")) or {}).get("name")
    return rows


# An article-level fetch failure that is often gone hours later: Google News not redirecting the relay, a WAF answer,
# a browser crash. Anything else in 'error' (404, unsafe URL, a model failure) stays a by-hand retry.
FACTS_RETRY_ERRORS = ("fetch: ERR:relay_unresolved", "fetch: ERR:browser", "fetch: ERR:challenge",
                      "fetch: 403", "fetch: 429", "fetch: 503")
# Retry n waits FACTS_RETRY_BACKOFF_H[n-1] hours after the last failure; its length is the retry cap. A failed
# read costs no model call (fetch precedes extraction), so a retry is paid only when it finally reads the article.
FACTS_RETRY_BACKOFF_H = (6, 24, 72)
FACTS_RETRY_WINDOW_DAYS = 14
_FACTS_RETRY_MARK = re.compile(r" \[retry (\d+)\]$")


def facts_retries(error: str | None) -> int:
    """How many automatic retries a facts_error records ('fetch: 403 [retry 2]' -> 2). Counted in the text itself so
    the bounded retry needs no column."""
    hit = _FACTS_RETRY_MARK.search(error or "")
    return int(hit.group(1)) if hit else 0


def facts_retry_due(row: dict, now: datetime) -> bool:
    """May the extraction pass read this 'error' article again? Transient fetch failure, under the cap, past its
    backoff."""
    error = row.get("facts_error") or ""
    retries = facts_retries(error)
    if not error.startswith(FACTS_RETRY_ERRORS) or retries >= len(FACTS_RETRY_BACKOFF_H):
        return False
    try:
        checked = datetime.fromisoformat(str(row.get("facts_checked_at")).replace("Z", "+00:00"))
    except ValueError:
        return False
    if checked.tzinfo is None:
        checked = checked.replace(tzinfo=timezone.utc)
    return now - checked >= timedelta(hours=FACTS_RETRY_BACKOFF_H[retries])


def list_news_items_facts_retries(limit: int, now: datetime | None = None) -> list[dict]:
    """Recent linked funding articles whose read failed transiently and are due another try, newest first, in the
    queue's shape plus facts_error (news_facts appends the retry count to it). Same eligibility as the queue."""
    if limit <= 0:
        return []
    now = now or datetime.now(timezone.utc)
    client = _client()
    rows = _execute(
        client.table("news_items")
        .select("id, url, title, summary, published_at, startup_id, source_id, facts_error, facts_checked_at")
        .eq("facts_state", "error")
        .eq("match_state", "linked")
        .eq("category", "funding")
        .is_("hidden_at", "null")
        .like("facts_error", "fetch: %")
        .gte("published_at", (now - timedelta(days=FACTS_RETRY_WINDOW_DAYS)).isoformat())
        .order("published_at", desc=True)
        .limit(100)
    ).data or []
    rows = [r for r in rows if facts_retry_due(r, now)][:limit]
    if rows:
        sources = {s["id"]: s for s in list_news_sources(active_only=False)}
        for row in rows:
            row["source_name"] = (sources.get(row.pop("source_id")) or {}).get("name")
            row.pop("facts_checked_at", None)
    return rows


def get_news_item_for_facts(item_id: int) -> dict | None:
    """One article in the shape the extraction pass reads, whatever its facts_state, or None when
    it is not a candidate at all. For `news_facts.py --item`, which is how an article is re-extracted
    by hand after a fix: the same eligibility rules as the queue, minus the queue flag itself.
    """
    client = _client()
    rows = _execute(
        client.table("news_items")
        .select("id, url, title, summary, published_at, startup_id, source_id")
        .eq("id", item_id)
        .eq("match_state", "linked")
        .eq("category", "funding")
        .limit(1)
    ).data or []
    if not rows:
        return None
    row = rows[0]
    sources = {s["id"]: s for s in list_news_sources(active_only=False)}
    row["source_name"] = (sources.get(row.pop("source_id")) or {}).get("name")
    return row


def set_news_item_facts_state(item_id: int, state: str, error: str | None = None) -> None:
    """Record what the extraction pass did with one article (migration 030)."""
    if state not in _NEWS_FACTS_STATES:
        raise ValueError(f"Unknown news facts state: {state!r}. Must be one of {sorted(_NEWS_FACTS_STATES)}")
    if error and state != "error":
        raise ValueError(f"facts_error belongs to state='error', not {state!r}")
    client = _client()
    response = _execute(client.table("news_items").update({
        "facts_state": state,
        "facts_checked_at": _now_iso(),
        "facts_error": (error or "")[:500] or None,
    }).eq("id", item_id))
    if not response.data:
        raise ValueError(f"news_items row {item_id} not found")


# --- Site candidates for the review queues (migration 031) -------------------

_SITE_CANDIDATE_STATES = {"proposed", "none", "used", "rejected"}


def upsert_site_candidate(name_key: str, display_name: str, state: str, *, domain: str | None = None,
                          url: str | None = None, score: float | None = None, jev_score: float | None = None,
                          evidence: dict | None = None) -> dict:
    """Record what the search found for one company name, keyed by name_key
    (migration 031). One row per name however many queues ask for it, so this
    is an upsert on that key and a later pass overwrites an earlier verdict.

    state='none' is written exactly like a hit: a name searched without result
    must be remembered, or every pass refetches the same articles.
    """
    if state not in _SITE_CANDIDATE_STATES:
        raise ValueError(f"Unknown site candidate state: {state!r}. Must be one of {sorted(_SITE_CANDIDATE_STATES)}")
    if state == "proposed" and not (domain and url):
        raise ValueError("state='proposed' needs a domain and a url")
    if state == "none" and domain:
        raise ValueError("state='none' must not carry a domain")
    client = _client()
    response = _execute(client.table("site_candidates").upsert({
        "name_key": name_key,
        "display_name": display_name,
        "state": state,
        "domain": domain,
        "url": url,
        "score": score,
        "jev_score": jev_score,
        "evidence": evidence,
        "searched_at": _now_iso(),
    }, on_conflict="name_key"))
    if not response.data:
        raise ValueError(f"site_candidates upsert returned no row for {name_key!r}")
    return response.data[0]


def get_site_candidates(name_keys: list[str]) -> dict[str, dict]:
    """name_key -> row, for the names one /review page shows. Empty dict for an
    empty input, no query -- the page calls this with whatever its queues hold,
    which on a quiet day is nothing.
    """
    unique = [k for k in set(name_keys) if k]
    if not unique:
        return {}
    client = _client()
    rows = _execute(
        client.table("site_candidates")
        .select("name_key, display_name, domain, url, score, jev_score, state, evidence, searched_at")
        .in_("name_key", unique)
    ).data or []
    return {r["name_key"]: r for r in rows}


def mark_site_candidate_used(name_key: str) -> None:
    """The owner queued this proposal for ingestion. Not an error when the row
    is gone or was never there: the field is editable, so an ingestion can
    perfectly well come from a site the owner pasted himself.
    """
    client = _client()
    _execute(client.table("site_candidates").update({
        "state": "used",
        "used_at": _now_iso(),
    }).eq("name_key", name_key).neq("state", "rejected"))


def reject_site_candidate(name_key: str) -> None:
    """The owner says the proposal is wrong. Kept rather than deleted, so the
    pass does not propose the same host again on the next article that names
    the company.
    """
    client = _client()
    _execute(client.table("site_candidates").update({"state": "rejected"}).eq("name_key", name_key))


# --- Companies the owner set aside in /review (migration 032) ----------------

def dismiss_review_company(name_key: str, display_name: str) -> None:
    """The owner does not want this company on the map: a listed group, a fund,
    a foreign acquirer. Stored rather than acted upon, because the queue it
    leaves ("contreparties de rachat absentes") is DERIVED from the deals and
    has no row to mark -- the refusal is subtracted from it on the next read.

    An upsert, so clicking twice is not an error."""
    client = _client()
    _execute(client.table("review_dismissed_companies").upsert({
        "name_key": name_key,
        "display_name": display_name,
        "dismissed_at": _now_iso(),
    }, on_conflict="name_key"))


def list_dismissed_review_companies() -> set[str]:
    """-> the name_keys set aside, for the queue to subtract. The whole table:
    the page needs every key (one request while it holds under a thousand)."""
    client = _client()
    rows = select_all(lambda: client.table("review_dismissed_companies").select("name_key"), ("name_key",))
    return {r["name_key"] for r in rows if r.get("name_key")}


# --- Failure memory of the background press collection (migration 047) ------
#
# The worker in web/background.py derives its work from state (compspro minus funding_checks,
# see funding/catchup.py), so it has no queue row to mark "tried and failed". Without this
# table a startup that fails every time -- a name Google News has nothing on, a page Mistral
# chokes on -- would be re-picked on every pass and paid for every pass. These helpers
# are the ONLY place that table is touched; the worker never writes SQL.
#
# All bookkeeping errors propagate: migration 047 must exist BEFORE enabling the worker.
# Persist an attempt before any paid call; failure/crash cannot create an unbounded retry loop.

# 1st failure -> retry in 1 h, 2nd -> 6 h, 3rd and 4th -> 24 h, 5th -> give up. The ladder is short
# on purpose: the failure this was built for (Google News rate-limiting the decode) clears within
# the hour, while a startup that is still failing a day later is failing for a structural reason
# that waiting longer will not fix.
FUNDING_COLLECT_BACKOFF_H = (1, 6, 24, 24)
FUNDING_COLLECT_MAX_ATTEMPTS = 5


def get_funding_collect_attempts() -> dict[str, dict]:
    """startup_id -> attempt row, for every startup whose collection has failed.

    Read the whole table with pagination: it holds reserved/failed attempts until success,
    and the worker needs all of them to subtract
    from its derived candidate list. Missing/unreadable table raises: scan fails closed.
    """
    client = _client()
    rows = select_all(
        lambda: client.table("funding_collect_attempts")
        .select("startup_id, attempts, last_attempt_at, next_attempt_at, last_error"),
        ("startup_id",),
    )
    return {r["startup_id"]: r for r in rows if r.get("startup_id")}


def funding_collect_due(attempt: dict | None, now: datetime | None = None) -> bool:
    """May the worker try this startup now? The backoff policy's only reader.

    No row -> never failed -> due. next_attempt_at NULL -> given up after
    FUNDING_COLLECT_MAX_ATTEMPTS failures -> never due again (clearing the row by hand is what
    re-opens it). An unparsable timestamp counts as due: a bad value must not freeze a startup out
    of the map's press forever.
    """
    if not attempt:
        return True
    raw = attempt.get("next_attempt_at")
    if not raw:
        return False
    now = now or datetime.now(timezone.utc)
    try:
        due = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return True
    if due.tzinfo is None:
        due = due.replace(tzinfo=timezone.utc)
    return now >= due


def record_funding_collect_failure(startup_id: str, error: str, *, require_due=False) -> dict | None:
    """Persist an attempt BEFORE collection when require_due=True.

    Fail closed on all DB failures. Read-then-upsert supports ONE process/worker only;
    concurrent workers require an atomic database claim, not this helper.
    """
    client = _client()
    hit = _execute(client.table("funding_collect_attempts").select("*")
                   .eq("startup_id", startup_id).limit(1)).data or []
    previous = hit[0] if hit else None
    if require_due and not funding_collect_due(previous):
        return None
    attempts = int((previous or {}).get("attempts") or 0) + 1
    if attempts > FUNDING_COLLECT_MAX_ATTEMPTS:
        return None
    next_at = None
    if attempts < FUNDING_COLLECT_MAX_ATTEMPTS:
        hours = FUNDING_COLLECT_BACKOFF_H[attempts - 1]
        next_at = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()
    row = {"startup_id": startup_id, "attempts": attempts, "last_attempt_at": _now_iso(),
           "next_attempt_at": next_at, "last_error": (error or "")[:2000].replace("\x00", "")}
    _execute(client.table("funding_collect_attempts").upsert(row, on_conflict="startup_id"))
    return row


def update_funding_collect_error(startup_id: str, error: str) -> None:
    """Annotate the already reserved attempt; never increment it a second time."""
    _execute(_client().table("funding_collect_attempts")
             .update({"last_error": error[:2000].replace("\x00", "")}).eq("startup_id", startup_id))


def clear_funding_collect_attempts(startup_id: str) -> None:
    """Forget attempts only after the requested collection AND projection succeed."""
    _execute(_client().table("funding_collect_attempts").delete().eq("startup_id", startup_id))


def get_compspro_by_domains(domains: list[str]) -> dict[str, dict]:
    """domain -> {id, name} for the domains already in the map. Lives next to the
    site-candidate helpers because that is who needs it (migration 031): a
    proposal whose host is already in compspro is not a startup to add but the
    same company under another name, which is worth saying rather than queueing.
    """
    unique = [d for d in set(domains) if d]
    if not unique:
        return {}
    client = _client()
    rows = _execute(client.table("compspro").select("id, name, domain").in_("domain", unique)).data or []
    return {r["domain"]: r for r in rows}
