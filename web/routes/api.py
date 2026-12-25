"""Search, ingestion queue, news, home stats, dashboard and graph data endpoints."""
import asyncio
import json
import logging
import re
import secrets
import threading
import unicodedata
import time
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from postgrest.exceptions import APIError
from pydantic import BaseModel, Field

import investor_links
import investors
from funding import name_aliases
from funding.report import fmt_date, fmt_type
from storage import _client, is_admitted, enqueue_ingestion, list_ingestions, get_ingestion, retry_ingestion, delete_ingestion, mark_done_rows_seen, get_ingestion_summary, get_users_by_ids, normalize_domain, requester_label, select_all, count_agent_ingestions_since, count_agent_ingestions_since_tag
from storage import list_news_items, count_news_items_by_category, hide_news_item, count_admitted_startups, list_home_rounds
import auth
import news
import dashboard
import net_security
import review as manual_review
from web import edit_mode
from web import heartbeat
from web.background import _ingestion_queue, _tracked_ingestion_ids, _late_ingestion_row_ids, _late_retry_gate
from portfolio import ingest_runner as portfolio_ingest
from portfolio import runner as portfolio_runner

router = APIRouter()
logger = logging.getLogger(__name__)
_portfolio_batch_lock = asyncio.Lock()
PORTFOLIO_BATCH_FUNDS = 5
# A real large fund's page can repeat its own listing across several same-site pages the
# crawler follows (seen on collabfund.com: 453 unique companies serialized as ~1800 raw
# candidate entries, 4x duplication) -- 1000 was too tight even before accounting for that
# duplication margin, 2026-12-01.
PORTFOLIO_BATCH_CANDIDATES = 3000
PORTFOLIO_BATCH_ENQUEUES = 30
PORTFOLIO_AGENT_INGESTIONS_PER_DAY = 90
# 2026-12-06 (Julien): was 30, equal to PORTFOLIO_BATCH_ENQUEUES -- a single
# fund with a large portfolio (e.g. Blockchain Capital enqueued 27 in one
# call on 2026-12-05) could alone exhaust the whole rolling 24h budget,
# guaranteeing a 429 the next night at the same cron hour before the window
# clears. 90 = 3x the per-call cap, so one big-portfolio night no longer
# blocks the next. Cost ceiling ~0.90 USD/day worst case (0.01 USD/ingestion),
# real usage stays well under that.
PORTFOLIO_AGENT_TAG = "portfolio-agent"
_PORTFOLIO_CRAWL_DIAGNOSTIC = "Portfolio crawl incomplete; no queue writes were made."
_PORTFOLIO_FUND_TYPES = frozenset({"vc", "cvc"})
PORTFOLIO_CRAWL_TTL = 15 * 60
PORTFOLIO_CRAWL_STORE_MAX = 32
_portfolio_crawl_store: dict[str, dict] = {}
_portfolio_crawl_store_lock = threading.Lock()
# shortcut: hard-coded per fund like Gaingels; move to an investors.portfolio_url column if this list grows.
_PORTFOLIO_URL_OVERRIDES = {
    "plugandplaytechcenter.com": "https://www.plugandplaytechcenter.com/venture-capital/startup-portfolio",
}
_PORTFOLIO_SCOPE_PATHS = frozenset({"portfolio", "companies", "our-companies", "investments", "venture", "partners"})


def _portfolio_scope_urls(website: str) -> list[str]:
    parsed = urlsplit(website)
    if parsed.scheme == "https" and parsed.hostname == "gaingels.com" and parsed.path in {"", "/"} and not parsed.query:
        return ["https://gaingels.com/portfolio/"]
    # The fiche keeps the fund's homepage as its website; its listing lives at a deep path no guess reaches.
    override = _PORTFOLIO_URL_OVERRIDES.get((parsed.hostname or "").removeprefix("www."))
    if override and parsed.path in {"", "/"} and not parsed.query:
        return [override]
    first_path = next((part.casefold() for part in parsed.path.split("/") if part), "")
    if first_path in _PORTFOLIO_SCOPE_PATHS:
        return [website]
    root = urlunsplit((parsed.scheme, parsed.netloc, "/", "", ""))
    # Try every known portfolio-ish path (not just "/portfolio/"): a fund's listing
    # commonly lives at /companies/ (e.g. kaszek.com) or /investments/, /our-companies/.
    # "portfolio" stays first since it's the most common convention, tried before the rest.
    ordered_paths = ["portfolio"] + sorted(_PORTFOLIO_SCOPE_PATHS - {"portfolio"})
    guesses = [urlunsplit((parsed.scheme, parsed.netloc, f"/{path}/", "", ""))
               for path in ordered_paths]
    if first_path:
        # The saved website already points at a specific, non-root section (e.g. a
        # conglomerate's division page like accessindustries.com/biotechnology/) that
        # doesn't match a known generic word. Try it AS-IS first -- guessing only the
        # domain root's generic paths silently swapped it for the parent's whole
        # portfolio (bug: Access Biotechnology crawl returned Access Industries' full
        # group portfolio -- A24, DAZN, Warner Music -- instead of the biotech arm).
        return [website] + guesses + [root]
    return guesses + [root]


def _portfolio_batch_diagnostic(path: str) -> dict:
    """Return only bounded, non-page-body fields from this crawl's artifact."""
    try:
        with open(path, "rb") as artifact:
            payload = artifact.read(5 * 1024 * 1024 + 1)
        if len(payload) > 5 * 1024 * 1024:
            raise ValueError("artifact too large")
        funds = json.loads(payload).get("funds")
        if not isinstance(funds, list):
            raise ValueError("invalid artifact")
        diagnostics = []
        for fund in funds[:PORTFOLIO_BATCH_FUNDS]:
            if not isinstance(fund, dict):
                continue
            errors = []
            for error in (fund.get("errors") if isinstance(fund.get("errors"), list) else [])[:8]:
                if isinstance(error, dict):
                    errors.append({
                        "url": str(error.get("url") or "")[:512],
                        "error": str(error.get("error") or "")[:256],
                    })
            diagnostics.append({
                "fund_id": str(fund.get("fund_id") or "")[:256],
                "name": str(fund.get("name") or "")[:512],
                "url": str(fund.get("url") or "")[:512],
                "status": str(fund.get("status") or "")[:64],
                "errors": errors,
                "pages_succeeded": fund.get("pages_succeeded", 0) if isinstance(fund.get("pages_succeeded", 0), int) else 0,
                "parsed_candidates": fund.get("parsed_candidates", 0) if isinstance(fund.get("parsed_candidates", 0), int) else 0,
            })
        return {"message": _PORTFOLIO_CRAWL_DIAGNOSTIC, "funds": diagnostics}
    except Exception:
        return {"message": _PORTFOLIO_CRAWL_DIAGNOSTIC}


def _portfolio_investor_crawl_diagnostic(path: str, failure: Exception | None = None) -> str:
    diagnostic = _portfolio_batch_diagnostic(path)
    funds = diagnostic.get("funds") or []
    if not funds:
        reason = str(failure or "").strip().replace("\n", " ")[:160]
        return f"{_PORTFOLIO_CRAWL_DIAGNOSTIC} (reason={reason})" if reason else _PORTFOLIO_CRAWL_DIAGNOSTIC
    summary = "; ".join(
        f"{fund.get('name') or fund.get('fund_id') or 'fund'}: "
        f"status={fund.get('status') or 'unknown'}, "
        f"pages={fund.get('pages_succeeded', 0)}, "
        f"candidates={fund.get('parsed_candidates', 0)}"
        + (f", errors={'; '.join(str(error.get('error') or error.get('status') or 'unknown')[:96] for error in fund.get('errors', [])[:2])}"
           if fund.get('errors') else "")
        for fund in funds[:PORTFOLIO_BATCH_FUNDS]
    )
    return f"{_PORTFOLIO_CRAWL_DIAGNOSTIC} ({summary})"


def _portfolio_artifact_is_partial(path: str) -> bool:
    try:
        with open(path, "rb") as artifact:
            payload = json.loads(artifact.read(5 * 1024 * 1024 + 1))
        funds = payload.get("funds")
        return bool(funds) and any(
            fund.get("status") != "ok" or fund.get("errors") or fund.get("pages_succeeded", 0) < 1
            for fund in funds if isinstance(fund, dict)
        )
    except Exception:
        return False


def _remember_portfolio_crawl(slug: str, proposals: list[dict]) -> str:
    now = time.monotonic()
    crawl_id = secrets.token_urlsafe(18)
    with _portfolio_crawl_store_lock:
        for key, value in list(_portfolio_crawl_store.items()):
            if now - value["created_at"] >= PORTFOLIO_CRAWL_TTL:
                _portfolio_crawl_store.pop(key, None)
        while len(_portfolio_crawl_store) >= PORTFOLIO_CRAWL_STORE_MAX:
            _portfolio_crawl_store.pop(next(iter(_portfolio_crawl_store)))
        _portfolio_crawl_store[crawl_id] = {
            "slug": slug,
            "created_at": now,
            "proposals": {proposal["url"]: proposal for proposal in proposals},
            "queued_urls": set(),
        }
    return crawl_id


def _portfolio_crawl_for_accept(crawl_id: str, slug: str) -> dict:
    with _portfolio_crawl_store_lock:
        crawl = _portfolio_crawl_store.get(crawl_id)
        if crawl is None or crawl["slug"] != slug or time.monotonic() - crawl["created_at"] >= PORTFOLIO_CRAWL_TTL:
            _portfolio_crawl_store.pop(crawl_id, None)
            raise HTTPException(status_code=404, detail="Crawl portfolio introuvable ou expiré.")
        return crawl


# ── API ───────────────────────────────────────────────────────────────────────

def _like_literal(text: str) -> str:
    """`text` as a literal inside an ILIKE pattern: LIKE's own wildcards and
    escape character escaped. `*` becomes `_` (any one character) rather than
    being escaped, because PostgREST reads `*` in a like pattern as `%`."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("*", "_")


def _postgrest_quoted(value: str) -> str:
    """A filter value in PostgREST's double quotes, the form that keeps the
    reserved characters (`,` `.` `:` `(` `)`) from being read as syntax: a
    query like `a,admission.is.null` must stay one value, not add a filter."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


_SEARCH_COLUMNS = "id, name, name_native, sectors, subsectors, tags, admission, description, flaticon_url, favicon_bg, website, domain"
# Unordered ILIKE candidates fetched per search; ranked in Python and cut to _SEARCH_RESULTS. Large enough that
# refused-admission rows (filtered after the fetch) can't empty the visible window, small enough to stay cheap.
_SEARCH_POOL = 50
_SEARCH_RESULTS = 10


def _fold(text) -> str:
    """Case- and accent-insensitive form used for ranking: NFKD, combining marks stripped, casefolded, trimmed."""
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold().strip()


_WORD_SPLIT = re.compile(r"[\W_]+", re.UNICODE)


def search_rank(q: str, name, domain, name_native=None, former_names=()) -> tuple:
    """Sort key of one startup row for the query `q` (lower sorts first, deterministic):
    tier 0 exact name, 1 exact domain, 2 name starts with q, 3 domain starts with q's domain form,
    4 a word of the name starts with q, 5 anything else (name contains q elsewhere / pool leftovers);
    ties broken by shorter name, then name alphabetically (casefold). A native-script name
    (compspro.name_native, "カミナシ") and former names (startup_name_aliases) count as names: the best name tier wins."""
    fq = _fold(q)
    fname = _fold(name)
    dom = (domain or "").strip().lower()
    domain_q = normalize_domain(q) if q and q.strip() else ""
    if domain_q and dom == domain_q:
        domain_tier = 1
    elif domain_q and dom.startswith(domain_q):
        domain_tier = 3
    else:
        domain_tier = 5
    tier = min([_name_tier(fq, fname), _name_tier(fq, _fold(name_native)), domain_tier]
               + [_name_tier(fq, _fold(n)) for n in former_names])
    return (tier, len(fname), fname)


def _name_tier(fq: str, fname: str) -> int:
    """search_rank's name tiers (0 exact, 2 prefix, 4 word prefix, 5 other) for one folded name."""
    if not fq or not fname:
        return 5
    if fname == fq:
        return 0
    if fname.startswith(fq):
        return 2
    if any(w.startswith(fq) for w in _WORD_SPLIT.split(fname) if w):
        return 4
    return 5


def _search_key(row: dict):
    domain = (row.get("domain") or "").strip().lower()
    return ("domain", domain) if domain else ("name", _fold(row.get("name")))


@router.get("/api/search")
def api_search(q: str = "", request: Request = None):
    q = q.strip()
    if len(q) < 2:
        return []
    db = _client()
    # Matched against the normalized `domain` column, not a raw substring of
    # `website` -- an arbitrary "%domain_q%" ILIKE matches any stored domain
    # that merely *contains* domain_q anywhere (e.g. querying "ed.ai" used to
    # match "nevermined.ai", since it literally ends in "...ed.ai"), which
    # wrongly told the caller the startup already existed and hid the
    # "Ajouter" button. Anchored as a prefix ("domain_q%") instead: still
    # matches while the user is progressively typing a domain (e.g. "neo"
    # against "neo.ai"), but a candidate domain can only match query strings
    # it actually starts with.
    domain_q = normalize_domain(q)
    # Quoted and escaped (_postgrest_quoted/_like_literal): q goes into an or=(...) filter string, where a
    # comma or a parenthesis would otherwise end the value and start PostgREST syntax of the caller's choosing.
    #
    # Two compspro queries per search: (1) a targeted exact lookup (name ILIKE the escaped literal, no wildcard,
    # i.e. case-insensitive equality; domain = domain_q) so an exact match is never lost because (2) -- the
    # unordered substring/prefix pool -- happened to return 50 other rows first. Admission is filtered in Python
    # on the merged pool (NULL = admitted, see storage.is_admitted), THEN ranked (search_rank) and cut to 10:
    # refused rows can no longer empty the visible window. name_native (migration 056, the original non-Latin
    # brand: "カミナシ") joins both OR filters -- same two queries, never a third -- and ranks like the name.
    exact_name = _postgrest_quoted(_like_literal(q))
    # Former names (startup_name_aliases, service_role only): one alias query whose startup ids join the exact
    # query's OR -- found even when the pool fills up, and still two compspro queries. A plain filter: no quoting.
    former = {}
    aliases = db.table("startup_name_aliases").select("startup_id, alias").ilike("alias", "%" + _like_literal(q) + "%")
    for a in aliases.limit(_SEARCH_RESULTS).execute().data or []:
        former.setdefault(a["startup_id"], []).append(a["alias"])
    exact_filters = [f"name.ilike.{exact_name}", f"name_native.ilike.{exact_name}"]
    if former:
        exact_filters.append(f"id.in.({','.join(_postgrest_quoted(i) for i in former)})")
    if domain_q:
        exact_filters.append(f"domain.eq.{_postgrest_quoted(domain_q)}")
    exact_rows = (
        db.table("compspro")
        .select(_SEARCH_COLUMNS)
        .or_(",".join(exact_filters))
        .limit(_SEARCH_RESULTS + len(former))
        .execute()
    )
    contains = _postgrest_quoted('%' + _like_literal(q) + '%')
    filters = [f"name.ilike.{contains}", f"name_native.ilike.{contains}"]
    if domain_q:
        filters.append(f"domain.ilike.{_postgrest_quoted(_like_literal(domain_q) + '%')}")
    rows = (
        db.table("compspro")
        .select(_SEARCH_COLUMNS)
        .or_(",".join(filters))
        .limit(_SEARCH_POOL)
        .execute()
    )
    pool, seen = [], set()
    for r in list(exact_rows.data or []) + list(rows.data or []):
        key = _search_key(r)
        if key in seen or not is_admitted(r):
            continue
        seen.add(key)
        r = dict(r)
        if former.get(r.get("id")):
            r["former_names"] = former[r["id"]]
        pool.append(r)
    pool.sort(key=lambda r: search_rank(q, r.get("name"), r.get("domain"), r.get("name_native"), r.get("former_names", ())))
    results = [{**{k: v for k, v in r.items() if k != "id"}, "kind": "startup",
                **({"startup_id": r["id"]} if r.get("id") is not None else {})}
               for r in pool[:_SEARCH_RESULTS]]
    # Investors join the same results (Julien, 2026-10-10): only a row he enriched by hand, or one
    # already linked to >=1 funding round -- investors.search_investors_public excludes the raw
    # name-only noise most of the unenriched rows are. kind="investor" lets the frontend
    # (web/templates/search.py) link these to /investor/{slug} instead of /startup/{domain}.
    # Investor pages are owner-only for now (Julien, 2026-10-10): members get startups only. No request
    # (a direct call) counts as not-owner, so the safe side is the default.
    user = getattr(getattr(request, "state", None), "user", None) if request is not None else None
    if not (user and user.get("is_owner")):
        return results
    investor_rows = investors.search_investors_public(db, q, limit=5)
    results += [
        {
            "name": r["name"],
            "slug": r.get("slug"),
            "type": r.get("type"),
            "website": r.get("website"),
            "favicon_url": r.get("favicon_url"),
            "favicon_bg": r.get("favicon_bg"),
            "kind": "investor",
        }
        for r in investor_rows
    ]
    return results


class AliasContextRequest(BaseModel):
    alias_key: str = Field(min_length=1, max_length=200)
    parent_key: str = Field(min_length=1, max_length=200)
    title_text: str | None = Field(default=None, max_length=500)
    startup_id: str | None = None


@router.get("/api/investors/alias-context")
def api_get_alias_context(alias_key: str, request: Request):
    """Owner-only read for the admin editor; missing context is an empty object."""
    _require_owner(request)
    context = investor_links.load_alias_contexts(_client()).get(alias_key.strip())
    return context or {}


@router.post("/api/investors/alias-context")
def api_set_alias_context(body: AliasContextRequest, request: Request):
    user = getattr(request.state, "user", None)
    if not user or not user.get("is_owner"):
        raise HTTPException(status_code=403, detail="Accès réservé au propriétaire.")
    try:
        return investor_links.set_alias_context(
            body.alias_key, body.parent_key, body.title_text, body.startup_id,
            user_id=user.get("id"), client=_client()
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


async def _validate_ingest_url(url: str) -> None:
    """SSRF guard (net_security.py): scheme/credentials/IP-literal checks
    plus a DNS resolution of the hostname, rejecting anything that resolves
    to loopback/private/link-local/CGNAT/multicast/unspecified. Shared by
    api_ingest and api_retry_ingestion -- a retry re-runs the full
    scrape/LLM pipeline against a URL submitted (possibly long) in the past,
    and DNS can change between then and now, so a retry needs this exact
    same check, not just the original submission.

    This is a point-in-time check -- main.scrape() (run by the background
    worker, not this handler) re-validates every redirect and subresource at
    fetch time regardless, since DNS can also change between this check and
    the moment of actual connection.
    """
    try:
        await asyncio.to_thread(net_security.assert_safe_url, url)
    except net_security.UnsafeURLError as e:
        raise HTTPException(status_code=400, detail=f"URL refusée : {e}")


async def _enforce_ingestion_quota(user: dict) -> None:
    """Cost/abuse guardrail shared by api_ingest and api_retry_ingestion:
    each ingestion runs a real browser render plus several Mistral calls.
    Owner is exempt, same convention as the /graph, /api/graph/all, /admin,
    /api/dashboard owner-only block in auth_gate above.

    Fails closed on a quota-check failure (auth.QuotaCheckError, e.g. a
    Supabase outage): a non-owner user is refused with 503 rather than let
    the ingestion through because the count couldn't be verified, or let the
    exception surface as an opaque 500. The owner is never subject to this
    check at all, so an outage never blocks them.
    """
    if user.get("is_owner"):
        return
    try:
        quota_reached = await asyncio.to_thread(auth.ingestion_quota_reached, user["id"])
    except auth.QuotaCheckError as e:
        print(f"[ingestion quota] check failed, failing closed for user {user['id']}: {e}")
        raise HTTPException(status_code=503, detail="Impossible de vérifier le quota, réessayez plus tard.")
    if quota_reached:
        raise HTTPException(status_code=429, detail="Quota quotidien d'ingestions atteint, réessayez demain.")


# The scheduled agent's Ajouter (web/middleware.py _AGENT_ROUTES) is a paid ingestion: capped per rolling 24h.
# Counted on requested_by_agent='review-agent' (migration 069) so site_finder's 'agent' adds don't eat the cap.
# 30/day (Julien, 2026-11-25): the nightly agent's queue takes ~15 new unknown funding rows a day, so a cap of 15
# only matched the inflow and the verified backlog never drained. At the measured ~0.01 $ an ingestion that is
# ~0.30 $ a night.
AGENT_INGESTIONS_PER_DAY = 30
# The nightly Climate Capital portfolio drain gets its own tag (Julien, 2026-12-19): sharing the review
# agent's cap left it ~4 adds a night. Raised to 40/24h (Julien, 2026-12-19) with the 2-fund crawl paused.
DRAIN_AGENT_TAG = "portfolio-drain"
DRAIN_INGESTIONS_PER_DAY = 40


async def _enforce_agent_ingest_cap(tag: str = "review-agent") -> None:
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    cap = DRAIN_INGESTIONS_PER_DAY if tag == DRAIN_AGENT_TAG else AGENT_INGESTIONS_PER_DAY
    try:
        if tag == DRAIN_AGENT_TAG:
            count = await asyncio.to_thread(count_agent_ingestions_since_tag, since, tag)
        else:
            count = await asyncio.to_thread(count_agent_ingestions_since, since)
    except Exception as e:
        print(f"[agent] ingest cap check failed, failing closed: {type(e).__name__}: {e}", flush=True)
        raise HTTPException(status_code=503, detail="Impossible de vérifier le quota, réessayez plus tard.")
    if count >= cap:
        raise HTTPException(status_code=429, detail="Quota quotidien d'ingestions de l'agent atteint.")


@router.post("/api/ingest", status_code=202)
async def api_ingest(url: str, request: Request, agent_tag: str | None = None):
    """Enqueue a startup for background ingestion and return immediately (Epic 6,
    Story 6.1) -- does not await main.ingest() directly anymore, so adding a
    startup never blocks the caller for the whole scrape/extract/score pipeline.
    Status/result/error are tracked in ingestion_queue, not this response.

    request.state.user is set by auth_gate (this path isn't allowlisted, so
    it's always a logged-in user by the time this handler runs) -- its id is
    stored as ingestion_queue.requested_by_user_id and later becomes
    compspro.added_by_user_id once the ingestion completes.
    """
    url = url.strip()
    if not url:
        raise HTTPException(status_code=400, detail="URL manquante.")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    await _validate_ingest_url(url)

    user = request.state.user
    user_id = user["id"]
    is_agent = bool(user.get("agent"))
    # agent_tag only matters for the bearer agent; a session user's rows are never agent-tagged.
    tag = "review-agent"
    if is_agent and agent_tag is not None:
        if agent_tag != DRAIN_AGENT_TAG:
            raise HTTPException(status_code=400, detail="agent_tag inconnu.")
        tag = agent_tag
    if is_agent:
        await _enforce_agent_ingest_cap(tag)
    await _enforce_ingestion_quota(user)

    async def _enqueue_and_push() -> tuple[dict, bool]:
        if is_agent:
            row, is_new = await asyncio.to_thread(enqueue_ingestion, url, None, requested_by_agent=tag)
        else:
            row, is_new = await asyncio.to_thread(enqueue_ingestion, url, user_id)
        if is_new:
            # A reused row (already queued or actively processing for this same
            # URL) is not re-pushed -- the worker already has it, or will pick it
            # up via the startup-recovery sweep. Pushing it again would let the
            # worker run main.ingest() twice for one row (code review, 2026-08-28).
            _tracked_ingestion_ids.add(row["id"])
            await _ingestion_queue.put((row["id"], url, user_id))
        return row, is_new

    try:
        # Shielded (code review 2026-09-04): a client disconnect (closed tab,
        # navigation, flaky network) cancels this handler's task at whatever
        # await point it's sitting on. asyncio.to_thread's DB insert isn't
        # interruptible and lands regardless, but without shielding, the
        # cancellation can strike between that insert and the queue.put()
        # below -- leaving a 'queued' row in the DB that never reaches the
        # in-memory worker queue. Since enqueue_ingestion treats an existing
        # 'queued' row as already handled, resubmitting that same URL later
        # just finds the stuck row and no-ops; only an app restart's
        # startup-recovery sweep would ever pick it back up. Shielding keeps
        # insert+push atomic from the caller's perspective regardless of
        # disconnect.
        row, is_new = await asyncio.shield(_enqueue_and_push())
    except ValueError as e:
        # Code review (2026-08-29): enqueue_ingestion now rejects a
        # malformed/host-less url (empty normalize_domain()) with a
        # ValueError -- a bad request from this endpoint's own caller, not a
        # server-side failure, so 400 rather than 502.
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Échec de la mise en file d'attente : {e}")

    # A reused row (is_new=False) submitted by someone else must not be
    # exposed to this caller at all -- not its id, not its status -- for a
    # non-owner: with per-user visibility now enforced everywhere else (see
    # api_ingestion_queue et al.), handing back an id the caller can never
    # subsequently see or act on would just be a confusing dead end, and it
    # still leaks the fact that this exact domain is already tracked by
    # *someone*. The owner is exempt (they can see/reuse any row, matching
    # their unrestricted visibility elsewhere).
    if not is_new and not user.get("is_owner") and row.get("requested_by_user_id") != user_id:
        raise HTTPException(status_code=409, detail="Cette URL est déjà en cours de traitement.")

    return {"id": row["id"]}


@router.post("/api/portfolio/batch")
async def api_portfolio_batch(body: dict):
    """Run one bounded explicit portfolio scope, then enqueue only a complete crawl."""
    funds = body.get("funds") if isinstance(body, dict) else None
    if not isinstance(funds, list) or not funds:
        raise HTTPException(status_code=400, detail="Scope must contain a non-empty funds list.")
    async with _portfolio_batch_lock:
        with tempfile.TemporaryDirectory(prefix="smap-portfolio-") as directory:
            try:
                results = await asyncio.to_thread(
                    portfolio_ingest.run, funds, f"{directory}/crawl.json",
                    max_funds=PORTFOLIO_BATCH_FUNDS,
                    max_enqueues=PORTFOLIO_BATCH_ENQUEUES,
                    max_candidates=PORTFOLIO_BATCH_CANDIDATES,
                    enqueue=False,
                )
            except (portfolio_runner.ScopeError, portfolio_runner.RunError,
                    portfolio_ingest.IngestRunError, ValueError) as exc:
                raise HTTPException(
                    status_code=400,
                    detail=_portfolio_batch_diagnostic(f"{directory}/crawl.json"),
                ) from exc
            selected = sum(row["status"] == "would_enqueue" for row in results)
            since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
            try:
                used = await asyncio.to_thread(
                    count_agent_ingestions_since_tag, since, PORTFOLIO_AGENT_TAG
                )
            except Exception as exc:
                raise HTTPException(status_code=503, detail="Impossible de vérifier le quota, réessayez plus tard.") from exc
            if used + selected > PORTFOLIO_AGENT_INGESTIONS_PER_DAY:
                raise HTTPException(status_code=429, detail="Quota quotidien du crawl portfolio atteint.")
            for result in results:
                if result["status"] != "would_enqueue":
                    continue
                try:
                    row, is_new = await asyncio.to_thread(
                        enqueue_ingestion, result["url"], None, requested_by_agent=PORTFOLIO_AGENT_TAG
                    )
                except Exception as exc:
                    raise HTTPException(status_code=502, detail=f"Échec de la mise en file d'attente : {exc}") from exc
                result["status"] = "queued" if is_new else "already_queued"
                result["queue_id"] = row["id"]
                if is_new:
                    _tracked_ingestion_ids.add(row["id"])
                    await _ingestion_queue.put((row["id"], result["url"], None))
            return {"funds": results, "queued": sum(row["status"] == "queued" for row in results)}


def _ingestion_scope_owner_filter(user: dict, scope: str) -> int | None:
    """The requested_by_user_id to filter ingestion_queue on for a read
    (list/summary), or None for "no filter" (unrestricted, including
    orphaned rows) -- the legacy/default behavior, only ever valid for the
    owner.

    A non-owner ALWAYS gets their own id back regardless of `scope` -- the
    query param can only ever WIDEN what the owner sees (all vs. mine), it
    can never be used by a non-owner to widen their own view beyond their
    own rows. scope="mine" narrows the owner down to the same "own rows
    only" view a non-owner always gets; anything else (including the
    default "all") is unrestricted.
    """
    if not user.get("is_owner"):
        return user["id"]
    return user["id"] if scope == "mine" else None


def _ingestion_owner_scope_id(user: dict) -> int | None:
    """The requested_by_user_id ownership filter for a single-row mutation
    (retry/delete) -- None for the owner (unrestricted, matches their
    unrestricted read access), else the caller's own id. Unlike the read-side
    scope filter above, mutations have no "all" vs. "mine" toggle: the owner
    can always act on any row, a non-owner only ever their own.
    """
    return None if user.get("is_owner") else user["id"]


@router.get("/api/ingestion-queue")
def api_ingestion_queue(request: Request, status: str | None = None, scope: str = "all"):
    """ingestion_queue rows, most recent first, for the "En attente" tab
    (Epic 6, Story 6.2). Plain `def` like /api/search -- FastAPI runs it in its
    own thread pool automatically, no asyncio.to_thread needed here.

    status (currently only 'error' is used, by the drawer's Échecs tab) is
    passed straight through to storage.list_ingestions -- an uncapped view so
    an old failure can't drop off the panel just because enough newer rows of
    other statuses exist (see that function's docstring).

    Per-user visibility: a non-owner only ever sees their own rows (never an
    orphaned row with no requested_by_user_id, which only the owner can see)
    -- enforced by storage.list_ingestions' query-level filter, not by
    fetching everything and discarding rows here. The owner sees everything
    by default (scope="all", matching pre-existing behavior) or can narrow
    to their own rows with scope="mine". The owner's response additionally
    carries requester_email per row (None for an orphaned row) and
    requester_label, what the panel shows: that email, else "Agent Kinn" for a
    row the agent queued itself (requested_by_agent, migration 041), else None
    -- a non-owner never needs either, since every row they see is already
    their own.
    """
    user = request.state.user
    requested_by_user_id = _ingestion_scope_owner_filter(user, scope)
    try:
        rows = list_ingestions(status=status, requested_by_user_id=requested_by_user_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if user.get("is_owner"):
        emails = get_users_by_ids([r.get("requested_by_user_id") for r in rows])
        for r in rows:
            r["requester_email"] = emails.get(r.get("requested_by_user_id"))
            r["requester_label"] = requester_label(r, emails)
    return rows


@router.post("/api/ingestion-queue/{id}/retry", status_code=202)
async def api_retry_ingestion(id: int, request: Request):
    """Reset an errored ingestion_queue row to 'queued' and re-push it onto
    the worker's queue (Epic 6, Story 6.3) -- writing 'queued' to the DB alone
    doesn't wake the worker, since it consumes the in-memory _ingestion_queue,
    not a DB poll. async def like api_ingest, since it awaits queue.put().

    Re-validated exactly like a fresh /api/ingest submission (SSRF guard +
    daily quota) before the row is actually re-queued -- without this, a
    "Relancer" click on an old failure would (a) skip the SSRF check
    entirely for a URL that may have started resolving somewhere unsafe
    since it was first submitted, and (b) be a free way to keep re-running
    the full scrape/LLM pipeline forever without ever touching the daily
    quota, since it doesn't go through api_ingest at all. Charged against
    the CALLER's quota (request.state.user), not the original row's
    requested_by_user_id -- it's the caller's click driving this run.

    Ownership: get_ingestion/retry_ingestion both take the caller's ownership
    scope (None for the owner, else their own id) as a query-level filter --
    a non-owner's row lookup for someone else's (or an orphaned) row simply
    finds nothing, indistinguishable from a bad id, so this returns 404
    (never 403) either way.

    Scheduled agent (no session): `Authorization: Bearer <token>` is accepted on
    this route only, as owner (auth_gate, web/middleware.py), when
    SMAP_AGENT_RETRY_TOKEN_SHA256 holds the token's hex sha256. Generate both with:
    python -c "import secrets,hashlib;t=secrets.token_urlsafe(32);print(t);print(hashlib.sha256(t.encode()).hexdigest())"
    """
    owner_scope_id = _ingestion_owner_scope_id(request.state.user)
    row = await asyncio.to_thread(get_ingestion, id, owner_scope_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Élément introuvable ou n'est pas en échec.")
    if id in _late_ingestion_row_ids:
        raise HTTPException(status_code=409, detail="Relance impossible : ingestion tardive encore active.")

    await _validate_ingest_url(row["url"])
    await _enforce_ingestion_quota(request.state.user)

    async def _retry_and_push() -> dict:
        async with _late_retry_gate:
            if id in _late_ingestion_row_ids:
                raise HTTPException(status_code=409, detail="Relance impossible : ingestion tardive encore active.")
            row = await asyncio.to_thread(retry_ingestion, id, owner_scope_id)
            _tracked_ingestion_ids.add(row["id"])
            await _ingestion_queue.put((row["id"], row["url"], row.get("requested_by_user_id")))
            return row

    try:
        # Shielded for the same reason as api_ingest above: a client
        # disconnect between the DB write (retry_ingestion, not
        # interruptible mid-flight via to_thread) and the queue.put() below
        # would otherwise strand the row at 'queued' with nothing to ever
        # push it onto the in-memory worker queue again.
        row = await asyncio.shield(_retry_and_push())
    except HTTPException:
        raise
    except ValueError:
        raise HTTPException(status_code=404, detail="Élément introuvable ou n'est pas en échec.")
    except APIError as e:
        if e.code == "23505":
            raise HTTPException(status_code=409, detail="Cette URL est déjà en cours de traitement.")
        raise HTTPException(status_code=502, detail=f"Échec de la relance : {e}")
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Échec de la relance : {e}")
    return {"id": row["id"]}


@router.delete("/api/ingestion-queue/{id}", status_code=204)
async def api_delete_ingestion(id: int, request: Request):
    """Permanently remove an errored ingestion_queue row so the "En attente"
    tab can be cleared of stale failures. async def to match the retry
    endpoint's shape, even though this one never touches _ingestion_queue.

    Ownership: same query-level filter as the retry endpoint -- a non-owner
    deleting someone else's (or an orphaned) row matches nothing and gets a
    404, never a 403.
    """
    owner_scope_id = _ingestion_owner_scope_id(request.state.user)
    try:
        await asyncio.to_thread(delete_ingestion, id, owner_scope_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Élément introuvable ou n'est pas en échec.")
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Échec de la suppression : {e}")


@router.get("/api/ingestion-queue/summary")
def api_ingestion_queue_summary(request: Request, scope: str = "all"):
    """Counts backing the "En attente" tab's two notification badges (Epic 6,
    Story 6.4). Plain `def` like /api/search/GET /api/ingestion-queue --
    doesn't touch _ingestion_queue, nothing to await.

    Scoped exactly like GET /api/ingestion-queue above -- a non-owner's
    badges only ever count rows they can actually see.
    """
    user = request.state.user
    requested_by_user_id = _ingestion_scope_owner_filter(user, scope)
    # The owner's "done, not seen" dot counts only the rows mark-seen clears for him (his own + orphaned): a
    # member's finished ingestion is that member's notification, not his (2026-10-10).
    if requested_by_user_id is None:
        return get_ingestion_summary(requested_by_user_id=None, unseen_owner_id=user["id"])
    return get_ingestion_summary(requested_by_user_id=requested_by_user_id)


@router.post("/api/ingestion-queue/mark-seen")
def api_mark_ingestion_seen(request: Request):
    """Bulk-marks currently-done rows as seen (Epic 6, Story 6.4), called once
    when the "En attente" tab opens. Plain `def`, no request body.

    Always scoped to the caller's own rows -- one user's "seen" state must
    never dismiss another user's unseen-done badge. The owner's call
    additionally covers orphaned rows (no requested_by_user_id at all): an
    orphaned row is only ever visible to the owner (see
    api_ingestion_queue), so nobody else could ever otherwise clear its
    unseen flag.
    """
    user = request.state.user
    marked = mark_done_rows_seen(requested_by_user_id=user["id"], include_orphaned=bool(user.get("is_owner")))
    return {"marked": marked}


# Only these three event types are shown, by design (2026-10-02): a funding
# round, a commercial partnership, an acquisition. news.py stores everything
# else a feed carries as category='other', which this endpoint cannot return.
_NEWS_WINDOWS = (1, 7)
# Ceiling on what the section renders (2026-10-03, owner's call). The chips keep
# showing the window's real totals, so a day that overflows is visible as a
# count larger than the list, not hidden.
_NEWS_MAX_ITEMS = 20


@router.get("/api/news")
async def api_news(request: Request, days: int = 1, category: str | None = None):
    """The home page's news section. days=1 is the current day in Paris ("la
    journée"), days=7 the last seven -- the fallback the UI offers when a day
    has nothing, which is normal for a handful of sources on a quiet morning.

    `counts` is always the per-category total over the whole window, not over
    the filtered result, so the filter chips keep showing how many items each
    category has while one of them is selected.
    """
    if days not in _NEWS_WINDOWS:
        raise HTTPException(status_code=400, detail=f"days doit valoir {' ou '.join(str(d) for d in _NEWS_WINDOWS)}.")
    if category is not None and category not in news.SHOWN_CATEGORIES:
        raise HTTPException(status_code=400, detail="Catégorie inconnue.")
    since = news.day_start_iso(days)
    # The two queries are independent, so they go out together rather than one after the
    # other (2026-10-05): this is the request the home page's news column waits on, and
    # waiting on one Supabase round-trip is visibly better than waiting on two. `async def`
    # + to_thread rather than a plain `def`: both calls underneath are synchronous, and in a
    # plain def FastAPI would hand the whole handler to one worker thread, where they could
    # only run in sequence.
    # Fetch past the 20-card cutoff: several publishers can occupy the first slots
    # with one event. Keep the read bounded (including the compspro lookup).
    items, counts = await asyncio.gather(
        asyncio.to_thread(list_news_items, since, [category] if category else None, _NEWS_MAX_ITEMS * 4),
        asyncio.to_thread(count_news_items_by_category, since),
    )
    items = news.group_news_events(items)[:_NEWS_MAX_ITEMS]
    if not edit_mode.is_owner(request):  # press wording stays owner-only proof (2026-12-10: titles too)
        for item in items:
            item.pop("summary", None)
            item.pop("title", None)
            for source in item.get("sources") or []:
                source.pop("title", None)
    return {
        "items": items,
        "counts": counts,
        "days": days,
        "limit": _NEWS_MAX_ITEMS,
        # Dismissing a false positive is owner-only (_OWNER_ONLY_PREFIXES) and, since
        # the edit mode (Julien, 2026-10-09), only in edit mode: outside it the owner's
        # home page is the members' one.
        "can_hide": edit_mode.is_on(request),
    }


@router.post("/api/news/{item_id}/hide", status_code=204,
             dependencies=[Depends(edit_mode.require_edit), Depends(manual_review.invalidates_pending_count)])
def api_hide_news(item_id: int):
    """Owner-only (auth_gate's prefix list) and edit mode only (require_edit,
    2026-10-09): drop an item the filter should not have kept. Soft -- the row
    stays, hidden_at set.
    """
    try:
        hide_news_item(item_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


# The home page's counter line ("3 567 startups en base · +348 cette semaine", 2026-10-09). Every logged-in account
# gets it (the auth gate covers /api/*; it is in neither owner-only list). Two HEAD counts, cached in-process for
# five minutes: the figure is a scale indicator, not a live gauge, and every home page load asks for it.
_HOME_STATS_TTL = 300.0
_home_stats_cache: dict = {}            # {"value": {...}, "at": monotonic time}
_home_stats_lock = threading.Lock()

_GRAPH_ALL_TTL = 300.0
_graph_all_cache: dict = {}
_graph_all_lock = threading.Lock()

def invalidate_graph_all_cache() -> None:
    with _graph_all_lock:
        _graph_all_cache.clear()


@router.get("/api/stats/home")
def api_home_stats():
    now = time.monotonic()
    with _home_stats_lock:
        hit = _home_stats_cache.get("value"), _home_stats_cache.get("at", 0.0)
    if hit[0] is not None and now - hit[1] < _HOME_STATS_TTL:
        return hit[0]
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    try:
        value = {"startups": count_admitted_startups(), "added_7d": count_admitted_startups(since_iso=since)}
    except Exception as e:  # the page hides the line; a failure is not cached, the next load tries again
        print(f"[api_home_stats] {type(e).__name__}: {e}")
        raise HTTPException(status_code=503, detail="Statistiques indisponibles.")
    with _home_stats_lock:
        _home_stats_cache.update(value=value, at=now)
    return value


# The home page's « Levées » (2026-12-10): verified rounds only, every member (auth gate, no owner list). Cached per
# (period, sort, Paris day) like the counter: three Supabase reads behind every home load otherwise.
_HOME_ROUND_DAYS = {"jour": 1, "semaine": 7, "mois": 30}
_HOME_ROUND_PERIODS = ("recent", *tuple(_HOME_ROUND_DAYS))
_HOME_ROUND_SORTS = ("recent", "big")
_HOME_ROUNDS_LIMIT = 100
_HOME_ROUNDS_TTL = 180.0
_home_rounds_cache: dict = {}          # {(period, sort, today): (value, monotonic time)}
_home_rounds_lock = threading.Lock()


@router.get("/api/home/rounds")
def api_home_rounds(period: str = "jour", sort: str = "recent"):
    if period not in _HOME_ROUND_PERIODS:
        raise HTTPException(status_code=400, detail="period doit valoir recent, jour, semaine ou mois.")
    if sort not in _HOME_ROUND_SORTS:
        raise HTTPException(status_code=400, detail="sort doit valoir recent ou big.")
    today = datetime.now(news.PARIS).date()
    key, now = (period, sort, today.isoformat()), time.monotonic()
    with _home_rounds_lock:
        hit = _home_rounds_cache.get(key)
    if hit and now - hit[1] < _HOME_ROUNDS_TTL:
        return hit[0]
    since = None if period == "recent" else (today - timedelta(days=_HOME_ROUND_DAYS[period] - 1)).isoformat()
    try:
        rows, total = list_home_rounds(since, today.isoformat(), sort, _HOME_ROUNDS_LIMIT)
    except Exception as e:  # never an empty list for a read failure: the page shows the error
        print(f"[api_home_rounds] {type(e).__name__}: {e}")
        raise HTTPException(status_code=503, detail="Levées indisponibles pour le moment.")
    for r in rows:
        r["stage"] = fmt_type(r.pop("round_type"))
    value = {"period": period, "sort": sort, "today": today.isoformat(), "since": since,
             "total": total, "items": rows}
    with _home_rounds_lock:
        for old in [k for k in _home_rounds_cache if k[2] != key[2]]:  # yesterday's entries never hit again
            del _home_rounds_cache[old]
        _home_rounds_cache[key] = (value, now)
    return value


@router.get("/api/dashboard")
def api_dashboard():
    """Aggregated stats for the owner-only /admin page (2026-09-04 conversation):
    startup/link/user counts, data completeness, sector breakdown, ingestion
    health, Mistral cost, and a recent-additions feed. Owner-gating is enforced
    by auth_gate (Design Notes), not here. Plain `def` like the other read-only
    endpoints above -- every storage.py call underneath is synchronous.
    """
    return dashboard.get_dashboard()


@router.get("/api/dashboard/core")
def api_dashboard_core():
    """Progressive dashboard payload without failures."""
    return dashboard.get_dashboard_core()


def _is_missing_heartbeat_table(exc: Exception) -> bool:
    """Only classify an explicit PostgREST missing-relation response as unavailable."""
    code = str(getattr(exc, "code", "") or "")
    text = " ".join(str(getattr(exc, field, "") or "") for field in ("message", "details", "hint"))
    text = f"{text} {exc}".lower()
    return (
        "background_heartbeat" in text
        and code in {"PGRST205", "42P01"}
        and any(marker in text for marker in ("table", "relation", "does not exist", "schema cache"))
    )


@router.get("/api/dashboard/heartbeat")
def api_dashboard_heartbeat():
    """Owner-only liveness rows; absence of migration 057 is rendered as unavailable."""
    try:
        response = (
            _client().table("background_heartbeat")
            .select("loop_name, state, last_beat_at, last_progress_at, details, process_started_at")
            .limit(4)
            .execute()
        )
    except APIError as e:
        if _is_missing_heartbeat_table(e):
            return {"available": False}
        raise

    now = datetime.now(timezone.utc)
    stale_after = timedelta(seconds=3 * heartbeat.HEARTBEAT_INTERVAL_S)
    rows = []
    for source in list(response.data or [])[:4]:
        row = {key: source.get(key) for key in (
            "loop_name", "state", "last_beat_at", "last_progress_at", "details", "process_started_at"
        )}
        try:
            beat_at = datetime.fromisoformat(str(row["last_beat_at"]).replace("Z", "+00:00"))
            if beat_at.tzinfo is None:
                beat_at = beat_at.replace(tzinfo=timezone.utc)
            beat_at = beat_at.astimezone(timezone.utc)
            row["beat_stale"] = now - beat_at > stale_after
        except (TypeError, ValueError):
            row["beat_stale"] = True
        rows.append(row)
    return {"available": True, "rows": rows}


@router.get("/api/dashboard/failures")
def api_dashboard_failures(limit: int = 100, page: int = 1):
    """Bounded, owner-only dashboard failures page."""
    if not 1 <= limit <= 100:
        raise HTTPException(status_code=400, detail="limit doit être compris entre 1 et 100")
    if page < 1:
        raise HTTPException(status_code=400, detail="page doit être supérieur ou égal à 1")
    return dashboard.get_recent_failures(limit=limit, page=page)


@router.get("/api/graph/all")
def api_graph_all():
    db = _client()
    now = time.monotonic()
    with _graph_all_lock:
        cached, cached_at, cached_client = (_graph_all_cache.get("value"), _graph_all_cache.get("at", 0.0),
                                            _graph_all_cache.get("client"))
    if cached is not None and cached_client is db and now - cached_at < _GRAPH_ALL_TTL:
        return cached

    # Supabase caps responses at 1000 rows — paginate to fetch every startup
    startups = [r for r in select_all(
        lambda: db.table("compspro").select("id, name, name_native, domain, sectors, tags, admission, flaticon_url, favicon_bg, logo_url, description, website, linkedin_url, country, founding_year"),
        ("id",)
    ) if is_admitted(r)]

    # The whole alias table in one paged read (small, and this payload is cached): never a query per startup.
    former = {}
    for a in select_all(lambda: db.table("startup_name_aliases").select("startup_id, alias"), ("startup_id", "alias")):
        former.setdefault(a["startup_id"], []).append(a["alias"])

    # Same 1000-row cap as the startups query above — paginate or links get silently truncated
    links_raw = select_all(lambda: db.table("competitors").select("company_a_id, company_b_id, score").eq("active", True), ("id",))
    # Nodes are identified by domain (unique) rather than name (two startups
    # can share a display name) -- a row with no domain yet (pre-migration,
    # no website) can't be placed unambiguously, so it's skipped here.
    nodes = [
        {
            "domain":      s["domain"],
            "name":        s["name"],
            # only when set (rare): /api/graph/all lists every startup, an empty key per node is dead weight
            **({"name_native": s["name_native"]} if s.get("name_native") else {}),
            **({"former_names": former[s["id"]]} if former.get(s["id"]) else {}),
            "sectors":     s.get("sectors")     or [],
            "tags":        s.get("tags")        or [],
            "flaticon_url":    s.get("flaticon_url")    or "",
            "favicon_bg":      s.get("favicon_bg")      or "",
            "logo_url":    s.get("logo_url")    or "",
            "description": s.get("description") or "",
            "website":     s.get("website")     or "",
            "linkedin_url": s.get("linkedin_url") or "",
            "country": s.get("country") or None,
            "founding_year": s.get("founding_year"),
        }
        for s in startups if s.get("domain")
    ]
    id_to_domain = {s["id"]: s["domain"] for s in startups if s.get("domain")}
    # Drop links whose endpoints are missing from nodes — one bad link
    # would make d3.forceLink throw and blank the whole graph
    node_domains = {n["domain"] for n in nodes}
    links = [
        {"source": id_to_domain[r["company_a_id"]], "target": id_to_domain[r["company_b_id"]], "score": r.get("score") or 0}
        for r in links_raw
        if r.get("company_a_id") in id_to_domain and r.get("company_b_id") in id_to_domain
        and id_to_domain[r["company_a_id"]] in node_domains and id_to_domain[r["company_b_id"]] in node_domains
    ]
    value = {"nodes": nodes, "links": links}
    with _graph_all_lock:
        _graph_all_cache.update(value=value, at=now, client=db)
    return value


@router.get("/api/graph/{domain}")
def api_graph(domain: str):
    db = _client()
    domain = normalize_domain(domain)

    center_rows = (
        db.table("compspro")
        .select("id, name, name_native, domain, sectors, subsectors, tags, admission, description, website, flaticon_url, favicon_bg, logo_url, linkedin_url, country, founding_year")
        .eq("domain", domain)
        .limit(1)
        .execute()
        .data or []
    )
    if not center_rows or not is_admitted(center_rows[0]):
        return {"center": None, "nodes": [], "links": []}
    center_row = center_rows[0]
    center_id = center_row["id"]

    as_a = db.table("competitors").select("company_b_id, score").eq("company_a_id", center_id).eq("active", True).execute().data or []
    as_b = db.table("competitors").select("company_a_id, score").eq("company_b_id", center_id).eq("active", True).execute().data or []

    neighbor_ids: set[str] = set()
    edges: list[tuple[str, str, float]] = []
    seen_pairs: set[frozenset] = set()

    for row in as_a:
        b_id = row["company_b_id"]
        if b_id is None:
            continue
        neighbor_ids.add(b_id)
        pair = frozenset({center_id, b_id})
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            edges.append((center_id, b_id, row.get("score", 0)))

    for row in as_b:
        a_id = row["company_a_id"]
        if a_id is None:
            continue
        neighbor_ids.add(a_id)
        pair = frozenset({center_id, a_id})
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            edges.append((a_id, center_id, row.get("score", 0)))

    neighbors = (
        db.table("compspro")
        .select("id, name, name_native, domain, sectors, subsectors, tags, admission, description, website, flaticon_url, favicon_bg, logo_url, linkedin_url, country, founding_year")
        .in_("id", list(neighbor_ids))
        .execute()
        .data or []
    ) if neighbor_ids else []
    by_id = {r["id"]: r for r in neighbors if is_admitted(r)}
    by_id[center_id] = center_row
    name_aliases.attach(list(by_id.values()), db)   # one batched alias read for the center and its neighbours

    def node(company_id: str) -> dict:
        s = by_id.get(company_id, {})
        return {
            "domain":      s.get("domain")      or "",
            "name":        s.get("name")        or "",
            **({"name_native": s["name_native"]} if s.get("name_native") else {}),  # as /api/graph/all
            **({"former_names": s["name_aliases"]} if s.get("name_aliases") else {}),
            "sectors":     s.get("sectors")     or [],
            "subsectors":  s.get("subsectors")  or [],
            "tags":        s.get("tags")        or [],
            "description": s.get("description") or "",
            "website":     s.get("website")     or "",
            "flaticon_url":    s.get("flaticon_url")    or "",
            "favicon_bg":      s.get("favicon_bg")      or "",
            "logo_url":    s.get("logo_url")    or "",
            "linkedin_url": s.get("linkedin_url") or "",
            "country": s.get("country") or None,
            "founding_year": s.get("founding_year"),
        }

    links = [
        {"source": by_id[a]["domain"], "target": by_id[b]["domain"], "score": score}
        for a, b, score in edges
        if a in by_id and b in by_id
    ]

    return {
        "center": node(center_id),
        "nodes":  [node(nid) for nid in neighbor_ids if nid in by_id],
        "links":  links,
    }


# ── Investor pages (Julien, 2026-10-10) ──────────────────────────────────────

@router.get("/api/investor/{slug}")
def api_investor(slug: str, request: Request):
    """One investor page's data (web/templates/investor.py fetches this client-side, same pattern as
    /api/graph/{domain} for the startup page). Public to every logged-in member -- the owner-only gate
    (web/middleware.py) is on /api/investors (the admin write endpoints below), not this one.

    investor_links.py (migration 043): a 'same' child's slug serves its root's page (`redirect_slug` tells the
    page to move there when the root has one); a subfund carries `parent`, a firm its `vehicles`; rounds taken
    through a vehicle carry `via`."""
    db = _client()
    investor, redirect_slug = investors.get_page_investor(db, slug)
    if investor is None:
        raise HTTPException(status_code=404, detail="Investisseur introuvable.")
    page = investors.get_investor_page_data(db, investor)
    try:
        relations = investors.get_investor_relations(db, investor)
    except Exception as e:   # fail open: the page renders without the link block
        print(f"[investors] relations for {slug} unavailable: {type(e).__name__}: {e}", flush=True)
        relations = {"parent": None, "vehicles": [], "also_known_as": []}
    response = {
        "name": investor["name"],
        "slug": investor.get("slug") or slug,
        "redirect_slug": redirect_slug,
        "type": investor.get("type"),
        "website": investor.get("website"),
        "linkedin_url": investor.get("linkedin_url"),
        "favicon_url": investor.get("favicon_url"),
        "favicon_bg": investor.get("favicon_bg"),
        "logo_url": investor.get("logo_url"),
        "logo_bg": investor.get("logo_bg"),
        "thesis": investor.get("thesis"),
        "portfolio": page["portfolio"],
        "portfolio_count": len(page["portfolio"]),
        # French display labels, as on the startup panel; the raw ISO date stays in announced_iso (KPIs, 12-month
        # count) and portfolio[].latest_round_date. amount_eur_approx is the whole round's size, from the same read.
        "rounds": [{**r, "round_type": fmt_type(r["round_type"]), "announced_iso": r["announced_date"],
                    "announced_date": r["announced_date"] and fmt_date(r["announced_date"])} for r in page["rounds"]],
        "news": [{**n, "published_date": n.get("published_date") and fmt_date(n["published_date"])}
                 for n in page["news"]],
        "exits": page.get("exits", []),
        "alias_contexts": investors.get_investor_alias_contexts(db, investor),
        "parent": relations["parent"],
        "vehicles": relations["vehicles"],
        "also_known_as": relations["also_known_as"],
        "can_crawl_portfolio": bool((getattr(request.state, "user", None) or {}).get("is_owner")),
        "can_edit": edit_mode.is_on(request),
    }
    user = getattr(request.state, "user", None) or {}
    if user.get("is_owner"):
        try:
            counts = investors.get_portfolio_observation_counts(db, slug)
        except Exception as e:
            print(f"[investors] portfolio observations for {slug} unavailable: {type(e).__name__}: {e}", flush=True)
            counts = None
        if counts is not None:
            response["portfolio_observed_count"] = counts["observed_count"]
            response["portfolio_linked_count"] = counts["linked_count"]
    return response


@router.post("/api/investor/{slug}/logo")
async def api_investor_logo(slug: str, request: Request):
    """Edit mode: raw image body (drag & drop on the investor page) -> the logo startup fiches show for this fund."""
    edit_mode.require_edit(request)
    db = _client()
    investor = investors.get_investor_by_slug(db, slug)
    if investor is None:
        raise HTTPException(status_code=404, detail="Investisseur introuvable.")
    try:
        return investors.set_logo(db, investor, await request.body())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class PortfolioCrawlAccept(BaseModel):
    crawl_id: str = Field(min_length=1, max_length=100)
    selected_urls: list[str]


@router.post("/api/investor/{slug}/portfolio/crawl")
async def api_investor_portfolio_crawl(slug: str, request: Request):
    """Owner-only read-only crawl preview; the stored investor website is the only scope input."""
    _require_owner(request)
    db = _client()
    investor = investors.get_investor_by_slug(db, slug)
    if investor is None:
        raise HTTPException(status_code=404, detail="Investisseur introuvable.")
    if investor.get("type") not in _PORTFOLIO_FUND_TYPES:
        raise HTTPException(status_code=400, detail="Cette fiche n'est pas un fonds de capital-risque.")
    website = investor.get("website")
    if not isinstance(website, str) or not website.strip():
        raise HTTPException(status_code=400, detail="Cette fiche n'a pas de site web.")
    await _validate_ingest_url(website)
    with tempfile.TemporaryDirectory(prefix="smap-investor-portfolio-") as directory:
        artifact_path = f"{directory}/crawl.json"
        scope_urls = _portfolio_scope_urls(website)
        scope = {"fund_id": slug, "name": investor.get("name") or slug,
                 ("url" if len(scope_urls) == 1 else "urls"): scope_urls[0] if len(scope_urls) == 1 else scope_urls}
        async with _portfolio_batch_lock:
            try:
                results = await asyncio.to_thread(
                    portfolio_ingest.run,
                    [scope],
                    artifact_path,
                    max_funds=1,
                    max_enqueues=PORTFOLIO_BATCH_ENQUEUES,
                    max_candidates=PORTFOLIO_BATCH_CANDIDATES,
                    enqueue=False,
                    check_history=False,
                    allow_partial=True,
                )
            except (portfolio_runner.ScopeError, portfolio_runner.RunError,
                    portfolio_ingest.IngestRunError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=_portfolio_investor_crawl_diagnostic(artifact_path, exc)) from exc
            partial = _portfolio_artifact_is_partial(artifact_path)
    proposals = [
        {"name": result.get("name") or "", "url": result["url"], "domain": result.get("domain")}
        for result in results if result.get("status") == "would_enqueue"
    ][:PORTFOLIO_BATCH_ENQUEUES]
    crawl_id = _remember_portfolio_crawl(slug, proposals)
    return {"crawl_id": crawl_id, "partial": partial, "proposals": proposals}


@router.post("/api/investor/{slug}/portfolio/accept")
async def api_investor_portfolio_accept(slug: str, body: PortfolioCrawlAccept, request: Request):
    """Owner-only acceptance of URLs from one preview, using the normal ingestion worker queue."""
    user = _require_owner(request)
    if not body.selected_urls:
        raise HTTPException(status_code=400, detail="Sélectionnez au moins une startup.")
    if len(body.selected_urls) > PORTFOLIO_BATCH_ENQUEUES:
        raise HTTPException(status_code=400, detail="La sélection dépasse la limite d'ingestions.")
    if len(set(body.selected_urls)) != len(body.selected_urls):
        raise HTTPException(status_code=400, detail="La sélection contient une URL en double.")
    crawl = _portfolio_crawl_for_accept(body.crawl_id, slug)
    proposals = crawl["proposals"]
    if any(url not in proposals for url in body.selected_urls):
        raise HTTPException(status_code=400, detail="Une URL ne provient pas de ce crawl.")
    queued, already_queued, rejected = [], [], []
    for url in body.selected_urls:
        # Validate per-URL (not pre-pass over the whole batch): one dead domain
        # (DNS gone, e.g. an expired startup domain) must not block the rest of
        # the selection from being queued.
        try:
            await _validate_ingest_url(url)
        except HTTPException as exc:
            rejected.append({**proposals[url], "reason": exc.detail})
            continue
        with _portfolio_crawl_store_lock:
            if url in crawl["queued_urls"]:
                already_queued.append(proposals[url])
                continue
            crawl["queued_urls"].add(url)
        try:
            row, is_new = await asyncio.to_thread(enqueue_ingestion, url, user.get("id"))
            if is_new:
                _tracked_ingestion_ids.add(row["id"])
                await _ingestion_queue.put((row["id"], url, user.get("id")))
                queued.append({**proposals[url], "queue_id": row["id"]})
            else:
                already_queued.append({**proposals[url], "queue_id": row["id"]})
        except Exception as exc:
            with _portfolio_crawl_store_lock:
                crawl["queued_urls"].discard(url)
            raise HTTPException(status_code=502, detail=f"Échec de la mise en file d'attente : {exc}") from exc
    return {"crawl_id": body.crawl_id, "queued": queued, "already_queued": already_queued, "rejected": rejected}


@router.get("/api/investors/search")
def api_search_investors_admin(q: str = "", scope: str = "duplicates"):
    """The admin form's picker (/admin/investors): every matching row, enriched or not -- owner-only
    (web/middleware.py's _OWNER_ONLY_PREFIXES), unlike /api/search's filtered investor results."""
    try:
        # Keep the default call compatible with small test/integration adapters;
        # the form explicitly opts into the filtered scope.
        if scope == "duplicates":
            return investors.search_investors_admin(_client(), q)
        return investors.search_investors_admin(_client(), q, scope=scope)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class InvestorLinkTarget(BaseModel):
    parent_key: str = Field(min_length=1, max_length=300)
    relation: Literal["same", "subfund"]


class InvestorSubmit(BaseModel):
    investor_id: int | None = None
    name: str | None = Field(default=None, max_length=300)
    website: str | None = Field(default=None, max_length=500)
    linkedin_url: str | None = Field(default=None, max_length=500)
    type: str | None = Field(default=None, max_length=50)
    duplicate_domain_confirmed: bool = False
    canonical_collision_confirmed: bool = False
    link: InvestorLinkTarget | None = None  # the owner's answer to a duplicate_domain 409


class InvestorExclusionIn(BaseModel):
    canonical_key: str = Field(min_length=1, max_length=300)
    reason: str = Field(min_length=1, max_length=500)


@router.post("/api/investors/exclusions")
def api_exclude_investor(payload: InvestorExclusionIn, request: Request):
    user = _require_owner(request)
    db = _client()
    key = payload.canonical_key.strip()
    reason = payload.reason.strip()
    if not reason:
        raise HTTPException(status_code=400, detail="La raison est requise.")
    rows = db.table("investors").select("canonical_key, name").eq("canonical_key", key).limit(1).execute().data or []
    if not rows:
        raise HTTPException(status_code=404, detail="Identité canonique introuvable.")
    try:
        db.table("investor_exclusions").insert({
            "canonical_key": key, "display_name": rows[0].get("name"),
            "reason": reason, "created_by_user_id": user.get("id"),
        }).execute()
    except Exception as e:
        raise HTTPException(status_code=409, detail=f"Exclusion déjà présente ou non enregistrée ({type(e).__name__}).")
    verified = db.table("investor_exclusions").select("*").eq("canonical_key", key).limit(1).execute().data or []
    if not verified:
        raise HTTPException(status_code=502, detail="Exclusion non vérifiée après écriture.")
    return verified[0]


@router.delete("/api/investors/exclusions/{canonical_key}")
def api_revoke_investor_exclusion(canonical_key: str, request: Request):
    _require_owner(request)
    db = _client()
    rows = db.table("investor_exclusions").select("*").eq("canonical_key", canonical_key).limit(1).execute().data or []
    if not rows:
        raise HTTPException(status_code=404, detail="Exclusion introuvable.")
    db.table("investor_exclusions").update({"revoked_at": datetime.now(timezone.utc).isoformat()}).eq("canonical_key", canonical_key).execute()
    verified = db.table("investor_exclusions").select("*").eq("canonical_key", canonical_key).limit(1).execute().data or []
    if not verified or not verified[0].get("revoked_at"):
        raise HTTPException(status_code=502, detail="Réintégration non vérifiée après écriture.")
    return verified[0]


_INVESTOR_TYPES = frozenset({"vc", "cvc", "angel", "corporate", "public", "bank", "incubator"})


@router.post("/api/investors")
async def api_create_or_enrich_investor(payload: InvestorSubmit, request: Request):
    """Steps 1-3 of the investor-pages feature (owner-only): match-or-create the investor row
    (investors.find_or_create_investor), then either:
    - type='angel', or a fund with a LinkedIn URL and no website: enrich directly without
      scraping (investors.enrich_angel, type passed through);
    - otherwise: scrape website for LinkedIn + favicon ONLY (investors.enrich_investor).
    Zero LLM cost in both paths, by design."""
    if payload.type and payload.type not in _INVESTOR_TYPES:
        raise HTTPException(status_code=400, detail=f"Type invalide. Valeurs autorisées : {', '.join(sorted(_INVESTOR_TYPES))}")

    db = _client()
    # No-scrape path: angels, and funds that only have a LinkedIn page (no website).
    no_scrape = payload.type == "angel" or (not payload.website and bool(payload.linkedin_url))
    if not no_scrape and not payload.website:
        raise HTTPException(status_code=400, detail="L'URL du site (ou, à défaut, la page LinkedIn) est requise pour un fonds.")
    if payload.website and payload.type != "angel":
        try:
            duplicate = investors.find_duplicate_website_domain(
                db, payload.website, investor_id=payload.investor_id, name=payload.name
            )
        except Exception as e:
            # The duplicate check is advisory: a read or normalization failure must
            # not turn an otherwise valid registration into an outage. Keep the
            # warning visible without masking the real 409 path above.
            logger.warning("Duplicate investor-domain check failed; continuing open: %s", e)
            duplicate = None
        if duplicate and not payload.duplicate_domain_confirmed and not payload.link:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "duplicate_domain",
                    "domain": duplicate["domain"],
                    "investors": duplicate["investors"],
                    "message": (
                        f"Le domaine {duplicate['domain']} est déjà associé à une autre fiche investisseur. "
                        "Fusionnez, rattachez comme sous-fonds, ou enregistrez séparément."
                    ),
                    "requires_confirmation": True,
                },
            )
    try:
        investor = investors.find_or_create_investor(
            db, payload.name, payload.investor_id, type=payload.type,
            website=payload.website,
            canonical_collision_confirmed=payload.canonical_collision_confirmed,
        )
    except investors.CanonicalInvestorCollision as e:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "canonical_collision",
                "investors": [{"id": e.existing.get("id"), "name": e.existing.get("name"),
                               "website": e.existing.get("website")}],
                "message": str(e) + " Confirmez explicitement s'il s'agit d'un fonds distinct.",
                "requires_confirmation": True,
            },
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Échec de la création : {e}")

    user_id = request.state.user.get("id")

    if investors.exclusion_for_row(db, investor):
        raise HTTPException(status_code=409, detail="Cet investisseur est exclu de l'enrichissement.")

    if payload.link:
        # Before the scrape: a refused link (cycle) must not leave a half-done enrichment.
        try:
            investor_links.set_link(investor["canonical_key"], payload.link.parent_key, payload.link.relation,
                                    user_id=user_id, client=db)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Lien non enregistré ({type(e).__name__}).")
        if payload.link.relation == "same":
            return investor  # folded into the existing fiche: nothing of its own to enrich

    if no_scrape:
        # No scraping: direct update with linkedin_url + type + slug + enriched_at
        try:
            return await investors.enrich_angel(db, investor, payload.linkedin_url, user_id, type=payload.type)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Échec de l'enrichissement angel : {e}")
    else:
        # Fund path: requires website, scrape for LinkedIn + favicon
        try:
            return await investors.enrich_investor(db, investor, payload.website, user_id, type=payload.type)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Échec de l'enrichissement : {e}")


@router.get("/api/investors/unenriched")
def api_investors_unenriched(
    type: str | None = None, limit: int = 20, offset: int = 0, request: Request = None
):
    """Backlog: investors referenced in round_investors but never enriched, sorted by round count desc.
    Owner-only (web/middleware.py's /api/investors prefix + _require_owner check here)."""
    _require_owner(request)  # type: ignore[arg-type]
    db = _client()
    limit = min(limit, 100)
    return investors.search_investors_unenriched(db, type_filter=type, limit=limit, offset=offset)


# ── Investor de-duplication (Julien, 2026-10-10; migration 043) ──────────────
# Owner-only twice over: auth_gate's /api/investors prefix, and _require_owner here (these WRITE). Decisions go to
# investor_links, never to the investors/round_investors projection publish.py rewrites.

def _require_owner(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not (user and user.get("is_owner")):
        raise HTTPException(status_code=403, detail="Accès réservé.")
    return user


class InvestorLinkIn(BaseModel):
    child_key: str = Field(min_length=1, max_length=300)
    parent_key: str = Field(min_length=1, max_length=300)
    relation: str


@router.post("/api/investors/links")
def api_set_investor_link(payload: InvestorLinkIn, request: Request):
    """"Même fonds" (relation='same') / "Sous-fonds" (relation='subfund'). The parent is re-pointed to its root;
    a cycle is a 400. 502 when it can't be written (the table not there yet included)."""
    user = _require_owner(request)
    db = _client()
    try:
        return investor_links.set_link(payload.child_key, payload.parent_key, payload.relation,
                                       user_id=user.get("id"), client=db)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        print(f"[investors] link {payload.child_key} -> {payload.parent_key} not saved: {type(e).__name__}: {e}", flush=True)
        raise HTTPException(status_code=502, detail=f"Lien non enregistré ({type(e).__name__}).")


@router.delete("/api/investors/links/{child_key}")
def api_delete_investor_link(child_key: str, request: Request):
    """"Annuler": the two firms are separate again."""
    _require_owner(request)
    try:
        investor_links.delete_link(child_key, client=_client())
    except Exception as e:
        print(f"[investors] link {child_key} not deleted: {type(e).__name__}: {e}", flush=True)
        raise HTTPException(status_code=502, detail=f"Lien non supprimé ({type(e).__name__}).")
    return {"child_key": child_key, "deleted": True}
