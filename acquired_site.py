"""Startup sites that now live on another company's domain -- typically an acquired company whose site
301s to its acquirer (aechelon.com -> https://shield.ai/aechelon/, Julien's /review on 2026-10-10).

Before this module, main.ingest() read whatever page the redirect landed on and stored it under the
SUBMITTED domain: pasting aechelon.com created a second Shield AI (name, logo, classification, competitor
links) keyed aechelon.com. The rules, as validated by the owner:

0. Protection. After the live fetch, the registrable domain of the final URL is compared with the submitted
   one. When it differs and the move is not the same brand (foo.com -> getfoo.com / foo.ai, see same_brand)
   -- or whenever the final domain is already a company of the map -- the live page is NOT the company's
   content and is never used, nor is its favicon/logo. The row keeps domain = submitted domain and
   website = submitted URL.
1. Wayback fallback: the newest archived capture of the submitted domain's home page that is the company's
   own page (status 200, still on the submitted domain after Wayback's own redirects, no meta-refresh off the
   domain), preferably dated before the acquisition when the deal is known. Raw mode (`{ts}id_/`) so the
   HTML carries no Wayback toolbar or rewritten links; logo URLs are re-pointed at the archive (`{ts}im_/`)
   since they name a dead domain.
2. Press fallback: the acquisition deal's source articles stored by the funding pipeline
   (acquisitions -> funding_fact_sources -> funding_sources), labelled so extraction describes the ACQUIRED
   company and not the acquirer.
3. Otherwise ingestion fails with a French message rather than creating a duplicate.

Network: every fetch goes through net_security.safe_get (SSRF check on every redirect hop, capped body).
web.archive.org rate-limits hard (HTTP 429): _archive_get treats it as unavailable immediately, without
sleep or retry. Other transient failures have bounded retries. DB reads are best-effort (`.execute()` in a
try/except, no storage._execute retries) and never write anything.

Deliberately free of main.py imports (main imports this module): HTML parsing is passed in by the caller.
Only stdlib + httpx + root-requirements modules here; funding.homonyms is stdlib-only and already imported
in production by web/routes/review.py.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from html import unescape
from urllib.parse import urlencode, urljoin, urlsplit

import httpx

import net_security
from funding.homonyms import AFFIXES, SUFFIXES, registrable as _registrable
from storage import normalize_domain

WAYBACK_HOST = "https://web.archive.org"
CDX_URL = f"{WAYBACK_HOST}/cdx/search/cdx"

# A 429 is a hard rate-limit, not a transient error: never sleep or retry it.
ARCHIVE_RETRY_DELAYS = (1.0, 2.0)
ARCHIVE_TIMEOUT_S = 30.0
_RETRYABLE_STATUSES = {500, 502, 503, 504}
_MAX_SNAPSHOT_BYTES = 3 * 1024 * 1024
_MAX_CDX_BYTES = 256 * 1024
# Snapshots tried at most per CDX window (newest first) before giving up on that window.
MAX_SNAPSHOTS_TRIED = 4

_UA = "SMAP-ingest/1.0 (+startup map; archived-site fallback)"


# ── domains ─────────────────────────────────────────────────────────────────

def registrable_domain(url_or_host: str | None) -> str:
    """https://www.shield.ai/aechelon/ -> shield.ai ; about.doctolib.fr -> doctolib.fr ; '' when there is no host."""
    host = normalize_domain(url_or_host or "") if url_or_host else ""
    return _registrable(host) if host else ""


def _stem(reg: str) -> str:
    return reg.split(".")[0].replace("-", "") if reg else ""


def same_brand(a: str, b: str) -> bool:
    """Two registrable domains of the same brand: same label on another TLD (foo.com / foo.ai) or the label with a
    marketing affix (foo.com / getfoo.com / foohq.com). A company moving its own site there keeps being ingested
    from the live page as before. Labels under 3 chars never match (too many homonyms)."""
    sa, sb = _stem(a), _stem(b)
    if len(sa) < 3 or len(sb) < 3:
        return False
    if sa == sb:
        return True

    def variant(label: str, n: str) -> bool:
        return any(label == x + n for x in AFFIXES) or any(label == n + s for s in SUFFIXES)
    return variant(sa, sb) or variant(sb, sa)


@dataclass
class RedirectCheck:
    submitted_url: str
    submitted_domain: str          # normalize_domain(submitted) -- what the row is keyed by
    final_url: str
    final_domain: str              # registrable domain of the final URL
    acquirer: dict | None = None   # the compspro row ({id, name, domain}) owning final_domain, if any
    triggered: bool = False        # True: the live page must not be used as this company's content
    reason: str = ""               # acquirer_in_map | off_domain | same_brand_move
    landing_parked: bool = False   # the landing page is a parking/for-sale page (set by main._rebrand_content)


def lookup_compspro(domains: list[str]) -> dict[str, dict] | None:
    """Read destination owners; None means unavailable (never assume an unowned same-brand move)."""
    try:
        from storage import _client
        unique = sorted({d for d in domains if d})
        if not unique:
            return {}
        rows = _client().table("compspro").select("id, name, domain").in_("domain", unique).execute().data or []
        return {r["domain"]: r for r in rows}
    except Exception as e:
        print(f"[redirect] compspro lookup unavailable ({type(e).__name__}: {e})", flush=True)
        return None


def check_redirect(submitted_url: str, final_url: str | None, lookup=None) -> RedirectCheck | None:
    """None when the live fetch stayed on the submitted registrable domain (www., http->https, locale paths, a
    sub-domain of the same site) -- the common case, nothing changes. Otherwise a RedirectCheck saying whether
    the protection applies (`triggered`)."""
    if not final_url:
        return None
    sub_reg, fin_reg = registrable_domain(submitted_url), registrable_domain(final_url)
    if not sub_reg or not fin_reg or sub_reg == fin_reg:
        return None
    check = RedirectCheck(submitted_url, normalize_domain(submitted_url), final_url, fin_reg)
    found = (lookup or lookup_compspro)([normalize_domain(final_url), fin_reg])
    if found is None:
        check.triggered, check.reason = True, "lookup_unavailable"
        return check
    check.acquirer = found.get(normalize_domain(final_url)) or found.get(fin_reg)
    if check.acquirer and same_brand(sub_reg, fin_reg):
        # The submitted host is an alias of an existing canonical same-brand fiche.
        # This is a successful idempotent no-op, not an acquired-company fallback:
        # the destination row is the canonical result and no content from either
        # host should be classified or saved again.
        check.triggered, check.reason = True, "same_brand_in_map"
    elif check.acquirer and registrable_domain(check.acquirer.get("domain")) != sub_reg:
        check.triggered, check.reason = True, "acquirer_in_map"
    elif same_brand(sub_reg, fin_reg):
        check.reason = "same_brand_move"
    else:
        check.triggered, check.reason = True, "off_domain"
    print(f"[redirect] {submitted_url} -> {final_url}: {check.reason}"
          + (f" (already on the map as {check.acquirer.get('name')!r})" if check.acquirer else "")
          + ("; live content NOT used" if check.triggered else "; live content kept"), flush=True)
    return check


# Explicit domain-parking pages ("Future home of heronsystems.com", registrar "for sale" pages). Matched on
# the first lines only (the PAGE TITLE line main.py prepends, and the opening text), never deep in a real page.
_PARKED_RE = re.compile(
    r"future home of|this domain (?:name )?(?:is|may be) for sale|domain (?:name )?is for sale|buy this domain|"
    r"this domain is parked|parked (?:free|domain)|domain parking|this domain has (?:just )?been registered|"
    r"is available for (?:purchase|registration)", re.I)


def is_parked_page(markdown: str | None) -> bool:
    return bool(markdown) and bool(_PARKED_RE.search(markdown[:600]))


# Off-domain destinations that are never a renamed company's own site: domain marketplaces/parkers, and the
# profile platforms a dead startup's domain often points to.
_NOT_A_COMPANY_SITE = frozenset({
    "hugedomains.com", "sedo.com", "dan.com", "afternic.com", "godaddy.com", "bodis.com", "parkingcrew.net",
    "sav.com", "atom.com", "squadhelp.com", "brandbucket.com", "undeveloped.com", "namecheap.com", "porkbun.com",
    "linkedin.com", "facebook.com", "instagram.com", "x.com", "twitter.com", "youtube.com", "crunchbase.com",
    "wellfound.com", "angel.co",
})


class RebrandForward(ValueError):
    """failure_message for an off-domain redirect to a site nobody on the map owns, with no known deal and no old
    content: most often a rebrand. url: the destination the ingestion worker queues instead (one hop)."""

    def __init__(self, message: str, url: str):
        super().__init__(message)
        self.url = url


def forwardable(check: RedirectCheck) -> bool:
    return (check.reason == "off_domain" and not check.landing_parked
            and check.final_domain not in _NOT_A_COMPANY_SITE)


# ── web.archive.org ──────────────────────────────────────────────────────────

class WaybackUnavailable(RuntimeError):
    """web.archive.org did not answer usefully after the bounded retries. rate_limited: the last answer was 429."""

    def __init__(self, message: str, rate_limited: bool = False):
        super().__init__(message)
        self.rate_limited = rate_limited


def _archive_get(url: str, *, max_bytes: int, delays=None, sleep=time.sleep) -> net_security.CappedResponse:
    """GET via safe_get: 429 fails immediately; 5xx/transport retries are bounded."""
    delays = ARCHIVE_RETRY_DELAYS if delays is None else delays
    last = ""
    for attempt in range(len(delays) + 1):
        try:
            resp = net_security.safe_get(url, max_bytes=max_bytes, timeout=ARCHIVE_TIMEOUT_S,
                                         headers={"User-Agent": _UA})
            if resp.status_code == 429:
                raise WaybackUnavailable("web.archive.org n'a pas répondu (HTTP 429)", rate_limited=True)
            if resp.status_code not in _RETRYABLE_STATUSES:
                return resp
            last = f"HTTP {resp.status_code}"
        except httpx.TransportError as e:
            last = f"{type(e).__name__}"
        if attempt < len(delays):
            print(f"[wayback] {last} on {url[:120]}, retry in {delays[attempt]:.0f}s", flush=True)
            sleep(delays[attempt])
    raise WaybackUnavailable(f"web.archive.org n'a pas répondu ({last})")


def wayback_bound(date_text: str | None) -> str | None:
    """'2026-03-28' / '2026-03' / '2026' -> '20260328' / '202603' / '2026' (CDX accepts 1-14 digit bounds)."""
    digits = re.sub(r"\D", "", date_text or "")
    return digits[:14] if len(digits) >= 4 else None


def list_snapshots(domain: str, before: str | None = None, limit: int = 8, get=_archive_get) -> list[tuple[str, str]]:
    """[(timestamp, original)] of the home page captures of `domain` answered 200 as HTML, newest first, at most one
    per month, at or before `before` (a YYYY[MM[DD]] bound) when given. Raises WaybackUnavailable."""
    params = [("url", domain), ("output", "json"), ("fl", "timestamp,original,statuscode"),
              ("filter", "statuscode:200"), ("filter", "mimetype:text/html"), ("collapse", "timestamp:6"),
              ("fastLatest", "true"), ("limit", str(-abs(limit)))]
    if before:
        params.append(("to", before))
    resp = get(f"{CDX_URL}?{urlencode(params)}", max_bytes=_MAX_CDX_BYTES)
    if resp.status_code == 400:
        # Older CDX deployments reject a negative limit: ask oldest-first instead (one row per month, so 600 rows
        # is 50 years) and keep the tail below.
        params = [p for p in params if p[0] not in ("limit", "fastLatest")] + [("limit", "600")]
        resp = get(f"{CDX_URL}?{urlencode(params)}", max_bytes=_MAX_CDX_BYTES)
    if resp.status_code != 200:
        raise WaybackUnavailable(f"index web.archive.org : HTTP {resp.status_code}")
    text = resp.content.decode("utf-8", "replace").strip()
    if not text:
        return []
    try:
        rows = json.loads(text)
    except ValueError:
        raise WaybackUnavailable("index web.archive.org illisible")
    out = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 2 or row[0] == "timestamp":
            continue
        ts, original = str(row[0]), str(row[1])
        if re.fullmatch(r"\d{14}", ts) and original and registrable_domain(original) == registrable_domain(domain):
            out.append((ts, original))
    out.sort(key=lambda r: r[0], reverse=True)
    return out[:abs(limit)]


_SNAPSHOT_URL_RE = re.compile(r"^/web/(\d{14})(?:[a-z]{2}_)?/(.+)$")


def snapshot_url(ts: str, original: str) -> str:
    return f"{WAYBACK_HOST}/web/{ts}id_/{original}"


def is_archived_asset(url: str, submitted_reg: str) -> bool:
    """The archive URL must embed the old company's domain, not the acquirer's."""
    parsed = urlsplit(url)
    match = _SNAPSHOT_URL_RE.match(parsed.path)
    return (parsed.scheme == "https" and parsed.hostname == "web.archive.org" and
            bool(match) and registrable_domain(match.group(2)) == registrable_domain(submitted_reg))


def archived_asset_url(ts: str, url: str, submitted_reg: str | None = None) -> str | None:
    """Archive only an image belonging to the submitted company's old domain."""
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        return None
    if parsed.hostname == "web.archive.org":
        match = _SNAPSHOT_URL_RE.match(parsed.path)
        if not match or registrable_domain(match.group(2)) != submitted_reg:
            return None
        return url
    if submitted_reg and registrable_domain(url) != submitted_reg:
        return None
    return f"{WAYBACK_HOST}/web/{ts}im_/{url}"


_META_REFRESH_RE = re.compile(r"<meta[^>]+http-equiv=[\"']?refresh[\"']?[^>]*>", re.I)
_JS_REDIRECT_RE = re.compile(
    r"(?:window|document|top|self)\.location(?:\.href)?\s*=\s*[\"']([^\"']+)[\"']|location\.replace\(\s*[\"']([^\"']+)[\"']",
    re.I)


def redirect_target_in_html(html: str, base_url: str) -> str | None:
    """The URL an archived page sends the browser to straight away (meta refresh, or an inline location
    assignment in a tiny page), absolute, or None."""
    for tag in _META_REFRESH_RE.findall(html):
        m = re.search(r"content=[\"']?\s*\d*\s*;?\s*url\s*=\s*([^\"'>\s]+)", tag, re.I)
        if m:
            return urljoin(base_url, unescape(m.group(1)))
    if len(html) < 4000:  # a real page mentioning location.href in a script is not a redirect page
        m = _JS_REDIRECT_RE.search(html)
        if m:
            return urljoin(base_url, unescape(m.group(1) or m.group(2)))
    return None


class OffDomainSnapshot(ValueError):
    pass


@dataclass
class Snapshot:
    ts: str
    original: str
    html: str


def fetch_snapshot(ts: str, original: str, submitted_reg: str, get=_archive_get) -> Snapshot:
    """The raw archived HTML of one capture. Raises OffDomainSnapshot when Wayback's own redirects (it hops to the
    nearest capture, which may itself be the redirect to the acquirer) or the page's meta refresh leave the
    submitted domain; WaybackUnavailable / ValueError when it can't be read."""
    resp = get(snapshot_url(ts, original), max_bytes=_MAX_SNAPSHOT_BYTES)
    parsed = urlsplit(resp.url)
    if parsed.hostname != "web.archive.org":
        raise OffDomainSnapshot(f"snapshot left web.archive.org: {resp.url}")
    m = _SNAPSHOT_URL_RE.match(parsed.path)
    if not m:
        raise OffDomainSnapshot(f"capture {ts}: URL de rejeu Wayback non reconnue ({resp.url})")
    eff_ts, eff_original = m.group(1), m.group(2)
    if registrable_domain(eff_original) != submitted_reg:
        raise OffDomainSnapshot(f"capture {ts} redirects to {eff_original}")
    if resp.status_code != 200:
        raise ValueError(f"capture {ts}: HTTP {resp.status_code}")
    html = resp.content.decode(resp.encoding or "utf-8", "replace")
    target = redirect_target_in_html(html, eff_original)
    if target and registrable_domain(target) not in ("", submitted_reg):
        raise OffDomainSnapshot(f"capture {eff_ts} refreshes to {target}")
    return Snapshot(eff_ts, eff_original, html)


@dataclass
class FallbackContent:
    markdown: str
    logo_candidates: list[dict] = field(default_factory=list)
    linkedin_url: str | None = None
    source: str = ""               # "wayback:<ts>" | "press:<n> articles"
    snapshot_ts: str | None = None
    title: str | None = None


def wayback_content(domain: str, parse_html, before: str | None = None, get=_archive_get,
                    note: str = "", acquirer_name: str | None = None) -> FallbackContent | None:
    """Newest usable archived home page of `domain` -> FallbackContent, else None (no capture is the company's own
    readable page). Tries the window up to `before` first, then any date. Raises WaybackUnavailable when the
    archive itself can't be reached (so the caller can say so instead of 'no archive').

    parse_html(html, base_url) -> (markdown, logo_candidates, linkedin_url) | None is main.py's parser, so the
    archived HTML goes through the same cleaning, logo-candidate and LinkedIn detection as a live page."""
    reg = registrable_domain(domain)
    windows = [before, None] if before else [None]
    tried: set[str] = set()
    for bound in windows:
        snaps = [s for s in list_snapshots(domain, before=bound, get=get) if s[0] not in tried]
        for ts, original in snaps[:MAX_SNAPSHOTS_TRIED]:
            tried.add(ts)
            try:
                snap = fetch_snapshot(ts, original, reg, get=get)
            except (OffDomainSnapshot, ValueError) as e:
                print(f"[wayback] {domain} capture {ts} skipped: {e}", flush=True)
                continue
            # Wayback may silently resolve a pre-deal CDX hit to a later capture on the same domain.
            # Never call that a pre-deal page; the unrestricted window can consider it separately.
            if bound and snap.ts[:len(bound)] > bound:
                print(f"[wayback] {domain} capture {ts} skipped: effective capture {snap.ts} after {bound}", flush=True)
                continue
            found = _snapshot_content(snap, domain, reg, parse_html, note, acquirer_name)
            if found:
                return found
    return None


def _snapshot_content(snap: Snapshot, domain: str, reg: str, parse_html, note: str,
                      acquirer_name: str | None) -> FallbackContent | None:
    """One on-domain capture -> FallbackContent, None when unreadable or the acquirer's own page."""
    parsed = parse_html(snap.html, snap.original)
    if not parsed:
        print(f"[wayback] {domain} capture {snap.ts}: no readable text", flush=True)
        return None
    markdown, candidates, linkedin = parsed
    title_match = re.match(r"PAGE TITLE: (.*)", markdown)
    title = title_match.group(1).strip() if title_match else None
    if acquirer_name and title and same_company_name(title, acquirer_name):
        print(f"[wayback] {domain} capture {snap.ts}: acquirer page", flush=True)
        return None
    logos = []
    for c in candidates:
        archived = archived_asset_url(snap.ts, c["url"], reg)
        if archived:
            logos.append({**c, "url": archived})
    date = f"{snap.ts[:4]}-{snap.ts[4:6]}-{snap.ts[6:8]}"
    header = (f"SOURCE: archived copy of {domain} (Wayback Machine capture of {date}). {note}").strip()
    return FallbackContent(f"{header}\n\n{markdown}", logos, linkedin, f"wayback:{snap.ts}", snap.ts, title)


AVAILABLE_URL = "https://archive.org/wayback/available"


def closest_capture(domain: str, timestamp: str | None = None, get=_archive_get) -> tuple[str, str, str] | None:
    """(timestamp, original, status) of the capture archive.org's availability API calls closest to `timestamp`
    (the newest without one), on the submitted registrable domain; None when there is none. This endpoint answers
    the VPS where web.archive.org's CDX 429s. Raises WaybackUnavailable."""
    params = {"url": domain, **({"timestamp": timestamp} if timestamp else {})}
    resp = get(f"{AVAILABLE_URL}?{urlencode(params)}", max_bytes=_MAX_CDX_BYTES)
    if resp.status_code != 200:
        raise WaybackUnavailable(f"archive.org/wayback/available : HTTP {resp.status_code}")
    try:
        closest = (json.loads(resp.content.decode("utf-8", "replace")).get("archived_snapshots") or {}).get("closest")
    except (ValueError, AttributeError):
        raise WaybackUnavailable("archive.org/wayback/available illisible")
    if not isinstance(closest, dict) or closest.get("available") is False:
        return None
    m = _SNAPSHOT_URL_RE.match(urlsplit(str(closest.get("url") or "")).path)
    ts = str(closest.get("timestamp") or "")
    if not m or not re.fullmatch(r"\d{14}", ts) or registrable_domain(m.group(2)) != registrable_domain(domain):
        return None
    return ts, m.group(2), str(closest.get("status") or "")


def wayback_content_via_linkup(domain: str, parse_html, fetch_html, before: str | None = None, get=_archive_get,
                               note: str = "", acquirer_name: str | None = None) -> FallbackContent | None:
    """wayback_content for when web.archive.org refuses the VPS: captures picked with the availability API, the raw
    `id_` capture read through Linkup (fetch_html(url) -> html | None), then the same on-domain, meta-refresh,
    acquirer-title and archived-logo checks. None when nothing usable (never raises)."""
    reg = registrable_domain(domain)
    tried: set[str] = set()
    for bound in ([before, None] if before else [None]):
        try:
            capture = closest_capture(domain, bound, get=get)
        except WaybackUnavailable as e:
            print(f"[wayback] {domain}: availability API unavailable ({e})", flush=True)
            return None
        if not capture or capture[0] in tried:
            continue
        ts, original, status = capture
        # shortcut: Linkup does not return the final URL, so Wayback's own hop to another capture or off the domain
        # (fetch_snapshot's resp.url checks) can't be seen; only captures archived as 200 are read, which excludes
        # the redirect captures. Upgrade if Linkup ever reports the final URL.
        if status != "200":
            print(f"[wayback] {domain} capture {ts} skipped: archived status {status or '?'}", flush=True)
            continue
        if bound and ts[:len(bound)] > bound:
            # Not a pre-deal page; the unrestricted window may still pick it.
            print(f"[wayback] {domain} capture {ts} skipped: after {bound}", flush=True)
            continue
        tried.add(ts)
        html = fetch_html(snapshot_url(ts, original))
        if not html:
            continue
        target = redirect_target_in_html(html, original)
        if target and registrable_domain(target) not in ("", reg):
            print(f"[wayback] {domain} capture {ts} skipped: refreshes to {target}", flush=True)
            continue
        found = _snapshot_content(Snapshot(ts, original, html), domain, reg, parse_html, note, acquirer_name)
        if found:
            return found
    return None


# ── the acquisition deal and its press ──────────────────────────────────────

def _norm(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _target_matches_domain(target: str | None, stem: str) -> bool:
    """Only an exact brand plus a generic company descriptor, never a bare prefix homonym."""
    words = re.findall(r"[a-z0-9]+", (target or "").lower())
    normalized = ""
    for index, word in enumerate(words):
        normalized += word
        if normalized == stem:
            return all(w in {"technology", "technologies", "systems", "inc", "ltd", "ai"}
                       for w in words[index + 1:])
        if not stem.startswith(normalized):
            return False
    return False


def _acquirer_matches(deal: dict, acquirer: dict | None) -> bool:
    if not acquirer:
        return True
    known_name = _norm(acquirer.get("name"))
    known_stem = _stem(registrable_domain(acquirer.get("domain")))
    deal_name = _norm(deal.get("acquirer_name"))
    deal_key = _norm(deal.get("acquirer_key"))
    if not ((known_name and deal_name == known_name) or
            (known_stem and known_stem in (deal_name, deal_key))):
        return False
    return not (acquirer.get("id") and deal.get("acquirer_startup_id") and
                deal["acquirer_startup_id"] != acquirer["id"])


def find_deal(client, submitted_domain: str, acquirer: dict | None = None,
              ingestion_queue_id: int | None = None) -> dict | None:
    """The acquisition whose TARGET is this company, best-effort (None on any failure or no match).

    1. Provenance first: the deal the owner pasted this site on in /review (queued_counterparty_decisions,
       migration 034, side = 'target'), read without consuming it -- web/background.py settles it after a
       successful ingest.
    2. Else by name: acquisitions whose target_key starts with the domain's label (aechelon.com ->
       'aechelon%' -> "Aechelon Technology"), the deal whose acquirer is the redirect's company first."""
    stem = _stem(registrable_domain(submitted_domain))
    if len(stem) < 4:
        return None
    def valid(row):
        return (not row.get("retracted_at") and _target_matches_domain(row.get("target_name"), stem)
                and _acquirer_matches(row, acquirer))
    try:
        if ingestion_queue_id is not None:
            pairs = (client.table("queued_counterparty_decisions").select("acquirer_key, target_key, side")
                     .eq("ingestion_id", ingestion_queue_id).eq("side", "target").execute().data or [])
            for p in pairs:
                rows = (client.table("acquisitions").select("*").eq("acquirer_key", p["acquirer_key"])
                        .eq("target_key", p["target_key"]).execute().data or [])
                rows = [r for r in rows if valid(r)]
                if rows:
                    return rows[0]
        rows = (client.table("acquisitions").select("*").ilike("target_key", f"{stem}%").execute().data or [])
    except Exception as e:
        print(f"[redirect] deal lookup skipped ({type(e).__name__}: {e})", flush=True)
        return None
    rows = [r for r in rows if valid(r)]
    if not rows:
        return None
    return sorted(rows, key=lambda r: (r.get("confidence") != "confirmed", -(r.get("n_families") or 0)))[0]


def deal_sources(client, deal_id) -> list[dict]:
    """The deal's press: [{url, title, host, article_date, evidence_quote}], best-effort ([] on failure)."""
    try:
        links = (client.table("funding_fact_sources").select("source_id, evidence_quote")
                 .eq("fact_type", "acquisition").eq("fact_id", deal_id).execute().data or [])
        ids = [l["source_id"] for l in links]
        if not ids:
            return []
        srcs = (client.table("funding_sources").select("id, url, host, title, article_date")
                .in_("id", ids).execute().data or [])
    except Exception as e:
        print(f"[redirect] deal sources skipped ({type(e).__name__}: {e})", flush=True)
        return []
    quotes = {l["source_id"]: l.get("evidence_quote") for l in links}
    out = [{**s, "evidence_quote": quotes.get(s["id"])} for s in srcs]
    out.sort(key=lambda s: str(s.get("article_date") or ""), reverse=True)
    return out


_MAX_ARTICLES_FETCHED = 3
_MAX_ARTICLE_CHARS = 3000
_DESCRIBES_TARGET = re.compile(
    r"\b(?:builds?|makes?|develops?|provides?|produces?|designs?|manufactures?|speciali[sz]es?|"
    r"founded|based in|is (?:a|an|the)\b|est (?:une?|basée?)\b|développe|conçoit|fabrique|fondée?)\b", re.I)


def _target_passages(text: str, target: str, submitted_domain: str) -> list[str]:
    """Verbatim, target-specific descriptive sentences; headlines and acquisition-only quotes are not content."""
    stem = _stem(registrable_domain(submitted_domain))
    names = [target] + ([stem] if stem and stem != _norm(target) else [])
    patterns = [re.compile(r"(?<!\w)" + r"[\s\W]+".join(map(re.escape, n.split())) + r"(?!\w)", re.I)
                for n in names if n]
    passages = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text or ""):
        sentence = sentence.strip()
        if re.search(r"\bis (?:a|an) (?:company|startup|business) (?:acquired|bought|purchased)\b", sentence, re.I):
            continue
        mentions = [m for pattern in patterns for m in pattern.finditer(sentence)]
        cue = _DESCRIBES_TARGET.search(sentence)
        if (mentions and cue and any(0 <= cue.start() - m.end() <= 90 for m in mentions)
                and len(sentence.split()) >= 5):
            passages.append(sentence)
    return passages


def fetch_article_text(url: str) -> str | None:
    """Readable text of one press article (SSRF-guarded GET + trafilatura), None on any failure. Google News
    redirect links are skipped: they need a JS hop and would only return Google's interstitial."""
    if not url or urlsplit(url).hostname in ("news.google.com",):
        return None
    try:
        import trafilatura
        resp = net_security.safe_get(url, max_bytes=2 * 1024 * 1024, timeout=15,
                                     headers={"User-Agent": "Mozilla/5.0 (compatible; SMAP-ingest/1.0)"})
        if resp.status_code != 200:
            return None
        text = trafilatura.extract(resp.content.decode(resp.encoding or "utf-8", "replace")) or ""
        return text[:_MAX_ARTICLE_CHARS] or None
    except Exception:
        return None


def press_markdown(deal: dict, sources: list[dict], submitted_domain: str, final_domain: str,
                   fetch_text=None) -> str | None:
    """Markdown for extraction built from the deal's press, labelled so Step 1 describes the ACQUIRED company.
    None when no fetched text or stored quote actually describes the target. Never use a headline alone."""
    if not deal or not sources:
        return None
    # Resolve at call time so offline tests can replace the network reader reliably.
    if fetch_text is None:
        fetch_text = fetch_article_text
    target, acquirer = deal.get("target_name") or submitted_domain, deal.get("acquirer_name") or final_domain
    when = f" ({deal['announced_date']})" if deal.get("announced_date") else ""
    location = (f"now redirects to {final_domain}, the site of {acquirer}"
                if final_domain != submitted_domain else "is now a parked domain")
    parts = [
        f"PAGE TITLE: {target}",
        f"IMPORTANT -- SOURCE OF THIS TEXT: {submitted_domain} no longer has a website of its own; it {location}. "
        f"{acquirer} acquired {target}{when}. The text below comes from press "
        f"articles about that acquisition. Describe {target} -- the ACQUIRED company, website {submitted_domain} -- "
        f"and NOT {acquirer}, the acquirer. The company's name is {target}. Use only what the articles say about "
        f"{target} itself (its product, technology, country, founding).",
    ]
    fetched = 0
    included = 0
    for i, s in enumerate(sources, 1):
        passages = _target_passages(s.get("evidence_quote") or "", target, submitted_domain)
        if fetch_text and fetched < _MAX_ARTICLES_FETCHED:
            fetched += 1
            text = fetch_text(s.get("url"))
            if text:
                passages.extend(_target_passages(text, target, submitted_domain))
        if not passages:
            continue
        block = [f"## Article {i}: {s.get('title') or s.get('url')}"
                 + (f" ({s.get('host')}, {s.get('article_date')})" if s.get("host") else ""),
                 f"Source: {s.get('url')}"]
        block.extend(passages)
        parts.append("\n".join(block))
        included += 1
    return "\n\n".join(parts) if included else None


# ── failure message ─────────────────────────────────────────────────────────

def failure_message(check: RedirectCheck, wayback_error: WaybackUnavailable | None = None) -> str:
    where = check.final_domain
    if check.acquirer:
        where += f" (déjà sur la carte : {check.acquirer.get('name')})"
    if wayback_error is not None:
        return (f"Le site redirige vers {where} et l'archive web.archive.org n'a pas pu être consultée "
                f"({wayback_error}) ; aucun article de presse sur le rachat n'est disponible. Réessayez plus tard "
                f"plutôt que de créer un doublon.")
    return (f"Le site redirige vers {where} et aucune archive ni article de presse sur le rachat n'est "
            f"disponible : rien ne décrit l'entreprise elle-même, elle n'est pas ajoutée (pas de doublon).")


def parked_failure_message(domain: str, wayback_error: WaybackUnavailable | None = None) -> str:
    if wayback_error is not None:
        return (f"Le site {domain} n'est plus qu'une page de parking de domaine et l'archive web.archive.org n'a pas "
                f"pu être consultée ({wayback_error}). Réessayez plus tard.")
    return f"Le site {domain} n'est plus qu'une page de parking de domaine et aucune archive n'est disponible."


def same_company_name(a: str | None, b: str | None) -> bool:
    """'Shield AI' / 'shield.ai' / 'SHIELD-AI' -- the extracted name is the acquirer's own."""
    na, nb = _norm(a), _norm(b)
    return bool(na) and na == nb
