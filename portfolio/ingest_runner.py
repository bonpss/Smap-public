"""Bounded operator crawl → exact-match → normal ingestion queue (dry-run by default).

No worker is started here: the app's existing ingestion reconciler picks up CLI rows.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from extractor import _SHARED_HOSTS
from funding.homonyms import registrable
import linkup_fetch
from net_security import UnsafeURLError, validate_outbound_url
from storage import enqueue_ingestion, normalize_domain

from . import crawl, detail_canary, match_runner, runner
from .crawl import CrawlLimits
from .match import _site_key, propose_matches
from .match_runner import load_startups_from_storage

_NEXT_DATA_RE = re.compile(rb'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
# Cap on how many internal-detail-page fetches one run will do to resolve external
# sites (see _resolve_internal_candidates below); a flat number, not scaled to fund
# size, so one huge portfolio can't turn an ordinary crawl into dozens of fetches
# without a deliberate decision to raise it.
_MAX_DETAIL_RESOLUTIONS = 120


def _fetch_with_linkup_fallback(url: str, limits):
    """crawl._default_fetch, plus one try through Linkup's own network when the direct
    fetch (already including its own UA-swap/Jina/browser fallbacks) still comes back
    401/403/429. Needed for a Vercel bot checkpoint (paleblue.vc, 2026-11-30) that never
    clears from this VPS's IP -- confirmed stuck through Jina Reader and headless
    Chromium too, so only a different egress network gets past it.

    Lives here, not portfolio/crawl.py: that module is deliberately secret-free (its own
    docstring), this one already has DB/secret access (storage import above).
    """
    result = crawl._default_fetch(url, limits)
    if result["status"] not in (401, 403, 429) or not linkup_fetch.enabled():
        return result
    remaining_requests = limits.max_requests - result["requests"]
    remaining_bytes = limits.max_bytes - result["bytes_used"]
    if remaining_requests <= 0 or remaining_bytes <= 0:
        return result
    raw = linkup_fetch.fetch_html(url, render_js=True)
    if not raw:
        return result
    body = raw.encode("utf-8", "replace")
    if len(body) > remaining_bytes:
        return result
    return {**result, "status": 200, "body": body, "url": url,
            "requests": result["requests"] + 1, "bytes_used": result["bytes_used"] + len(body)}


def _storyblok_detail_urls(listing_url: str) -> list[str] | None:
    """A Storyblok/Next.js portfolio listing (paleblue.vc, 2026-11-30) never puts its company
    cards in real <a href> HTML -- only in a __NEXT_DATA__ JSON blob, so the normal crawl+parse
    finds zero candidates on the listing page itself. Each company's own detail page, however,
    IS plain server-rendered HTML with a real external-site <a href> (confirmed offline against
    a captured sample) -- parse_portfolio_page already extracts it unmodified.

    Returns each entry's detail-page URL (to replace the listing URL in the fund's scope, see
    run() below), or None for an ordinary site, a disabled/failed Linkup call, or an unexpected
    JSON shape. One Linkup request; billed like any other fallback fetch.
    """
    if not linkup_fetch.enabled():
        return None
    raw = linkup_fetch.fetch_html(listing_url, render_js=True)
    if not raw:
        return None
    m = _NEXT_DATA_RE.search(raw.encode("utf-8", "replace"))
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return None
    entries = (data.get("props") or {}).get("pageProps", {}).get("relatedData", {}).get("portfolioList")
    if not isinstance(entries, list) or not entries:
        return None
    urls = []
    for entry in entries:
        link = entry.get("link") if isinstance(entry, dict) else None
        if isinstance(link, str) and link.strip():
            urls.append(urljoin(listing_url, "/" + link.strip().lstrip("/")))
    return urls or None


class IngestRunError(RuntimeError):
    """The batch did not complete; inspect emitted queue IDs before retrying."""


def latest_ingestion(domain: str) -> dict | None:
    from storage import _client, _execute
    result = _execute(_client().table('ingestion_queue').select('id,status')
                      .eq('domain', domain).order('id', desc=True).limit(1))
    return (result.data or [None])[0]


def _domain(url: str, fund_url: str) -> tuple[str, str]:
    if any(ord(c) <= 32 or ord(c) == 127 for c in url) or url != url.strip():
        return '', 'unsafe'
    try:
        host = validate_outbound_url(url)
        parsed = urlsplit(url)
        port = parsed.port
        if port is not None and (parsed.scheme.lower(), port) not in {('https', 443), ('http', 80)}:
            return '', 'unsafe'
        domain = normalize_domain(url)
        if not domain or '.' not in domain or not host:
            return '', 'unsafe'
        # The fund's own subdomains (welcome.<fund>.com landing pages) are never a portfolio company.
        if _site_key(url) == _site_key(fund_url) or (registrable(host) not in _SHARED_HOSTS and
                                                     registrable(host) == registrable(urlsplit(fund_url).hostname or '')):
            return '', 'internal'
        # A shared-host tenant (foo.substack.com) gives the identity guard no domain anchor: a paid certain failure.
        if registrable(host) in _SHARED_HOSTS:
            return '', 'shared_host'
        return domain, ''
    except (UnsafeURLError, ValueError, TypeError):
        return '', 'unsafe'


def _resolve_internal_candidates(funds: list[dict]) -> None:
    """A listing that links to the fund's OWN detail pages (not the startup's site --
    e.g. openspacecapital.com/companies -> openspacecapital.com/portfolio/<slug>) makes
    every candidate classify as 'internal' in _domain() and get silently dropped, even
    though the detail page itself usually carries a real external-site anchor (a plain
    <a href="https://sensorflow.co/">sensorflow.co</a>). detail_canary.py already has a
    tested, bounded extractor for exactly this anchor shape; this reuses it in place
    instead of discarding every such fund as a dead end. Mutates candidate['startup_url']
    in place when (and only when) an external site is found; leaves it untouched
    otherwise, so it still resolves to the pre-existing 'internal' outcome downstream.
    """
    targets = []
    for fund in funds:
        for candidate in fund.get('candidates', []):
            url = candidate.get('startup_url')
            if not url or candidate.get('url_only'):
                continue
            _, reason = _domain(url, fund['url'])
            if reason == 'internal':
                targets.append(candidate)
                if len(targets) >= _MAX_DETAIL_RESOLUTIONS:
                    break
        if len(targets) >= _MAX_DETAIL_RESOLUTIONS:
            break
    if not targets:
        return
    import tempfile
    canary_input = {'funds': [{'candidates': [candidate]} for candidate in targets]}
    with tempfile.TemporaryDirectory() as tmp:
        in_path, out_path = Path(tmp) / 'in.json', Path(tmp) / 'out.json'
        in_path.write_text(json.dumps(canary_input), encoding='utf-8')
        try:
            report = detail_canary.run(
                in_path, out_path, max_candidates=len(targets),
                max_input_bytes=max(1024 * 1024, len(targets) * 4096),
                limits=detail_canary.DetailLimits(
                    max_pages=len(targets), max_requests=len(targets),
                    # ~1 MiB/target: Angular detail pages weigh ~825 KB (plugandplaytechcenter.com).
                    max_bytes=max(5 * 1024 * 1024, len(targets) * 1024 * 1024)))
        except Exception:
            return
    for candidate, result in zip(targets, report['results']):
        website = result.get('external_website')
        if website:
            candidate['startup_url'] = website


def run(scope, artifact_path, *, max_enqueues: int = 10, enqueue: bool = False,
        max_candidates: int = 1000, max_funds: int = 100,
        # 5MB left no room for a real large fund's candidate list (Collaborative/collabfund.com
        # has 453 genuine portfolio companies, ~7.4MB serialized -- not a parsing bug, just a
        # legitimately big portfolio exceeding the old default), 2026-12-01.
        max_input_bytes: int = 20 * 1024 * 1024,
        check_history: bool = True, allow_partial: bool = False) -> list[dict]:
    if type(max_enqueues) is not int or max_enqueues <= 0 or type(max_candidates) is not int or max_candidates <= 0:
        raise IngestRunError('max-enqueues and max-candidates must be positive integers')
    if max_input_bytes <= 0 or max_input_bytes > 64 * 1024 * 1024:
        raise IngestRunError('max-input-bytes must be between 1 and 67108864')
    if not isinstance(scope, list) and Path(scope).expanduser().resolve() == Path(artifact_path).expanduser().resolve():
        raise IngestRunError('artifact path is the input scope')
    # Only a live, in-memory scope (the web app's own calls) can be expanded before crawling;
    # a file-path scope (CLI) is crawled as-is -- expanding it would need loading it twice.
    if isinstance(scope, list):
        for fund in scope:
            if fund.get('url') in ('https://gaingels.com', 'https://gaingels.com/'):
                fund['url'] = 'https://gaingels.com/portfolio/'
            urls = fund.get('urls') or ([fund['url']] if fund.get('url') else [])
            # _portfolio_scope_urls() guesses up to 8 candidate listing paths (one per known
            # portfolio-ish path plus the site root) when the investor's stored website isn't
            # already one -- probe each (cheap: 1 Linkup call apiece) rather than only a
            # single-URL fund.
            if not urls or len(urls) > 8:
                continue
            detail_urls = None
            for candidate in urls:
                probe_token = linkup_fetch.open_budget(1)
                try:
                    detail_urls = _storyblok_detail_urls(candidate)
                finally:
                    linkup_fetch.close_budget(probe_token)
                if detail_urls:
                    break
            if detail_urls:
                # shortcut: capped at 80 detail pages (paleblue.vc has ~40); a larger fund
                # would need a bigger per-run Linkup budget decided deliberately, not silently.
                fund.pop('url', None)
                fund['urls'] = detail_urls[:80]
    # Only the single exact Gaingels portfolio gets the larger FacetWP budget.
    # Other funds (including a mixed batch) retain their ordinary crawl limits.
    gaingels = (isinstance(scope, list) and len(scope) == 1 and
                (scope[0].get('urls') or [scope[0].get('url')]) == ['https://gaingels.com/portfolio/'])
    # Always recrawl; a stale artifact must never be silently treated as this run.
    linkup_budget = linkup_fetch.MAX_REQUESTS_PER_INGEST
    url_counts = [len(f.get('urls') or [f.get('url')]) for f in scope] if isinstance(scope, list) else []
    max_per_fund = max(url_counts, default=1)
    if isinstance(scope, list):
        linkup_budget = max(linkup_budget, 2 + sum(url_counts))
    # Any fund's page -- not only a Storyblok-expanded one -- can need the 401/403 browser
    # render fallback (bot-check challenge + client JS hydration). A real SPA's full network
    # weight (JS bundles, its own API calls) commonly runs a few MB even though the final
    # document is a fraction of that (~2.3MB observed on norte.ventures, 2026-12-01), well
    # past the ordinary single-page defaults -- so always give crawl_portfolio real budget
    # room, not only when a fund's URL count already forced it wider. Set here (not inside
    # crawl.py's own fetch) so the extra room is accounted consistently end to end; crawl.py's
    # own integrity check rejects a fetch that reports using more than it was actually given.
    limits = CrawlLimits(
        max_pages=114 if gaingels else max(CrawlLimits().max_pages, max_per_fund),
        max_requests=240 if gaingels else max(120, max_per_fund * 60),
        max_bytes=16 * 1024 * 1024 if gaingels else max(5 * 1024 * 1024, max_per_fund * 3 * 1024 * 1024),
        # The redirect budget is shared across every probed URL for a fund (runner.run()
        # decrements it after each explicit_url attempt), but was never scaled by probe
        # count like the fields above -- a site that canonicalizes on every request (e.g.
        # a bare www -> apex redirect, ~2 redirects/probe observed on alphastar.capital)
        # exhausts the flat default after just 2 of the up to 6 scope-guess probes
        # (_portfolio_scope_urls), so every later guess -- including the fund's real
        # listing path -- fails closed with "Too many redirects" before it's ever reached.
        max_redirects=max(CrawlLimits().max_redirects, max_per_fund * 2),
        # 0 meant no deadline: a batch whose funds need the Playwright render
        # fallback (401/403/SPA) could run past any client-side HTTP timeout,
        # which drove the agent to "retry in background" on timeout -- an
        # actual second POST that double-spent the 24h portfolio quota
        # (2026-12-03/04/05 nightly reports). crawl.py's deadline check fails
        # soft (TimeBudgetExhausted error on the cut page, partial result
        # returned), so bounding it here is safe.
        max_seconds=300 if gaingels else 180,
    )
    linkup_token = linkup_fetch.open_budget(linkup_budget)
    try:
        crawled = runner.run(scope, artifact_path, max_funds=max_funds, max_candidates=max_candidates,
                             max_artifact_bytes=max_input_bytes, fetch=_fetch_with_linkup_fallback,
                             limits=limits)
    finally:
        linkup_fetch.close_budget(linkup_token)
    funds = crawled['funds']
    # f['status'] already demotes to 'partial'/'error' for any hard failure (see runner.py);
    # the separate `f.get('errors')` check here used to double-count benign 404s from
    # speculatively guessed listing paths (several per fund now, see _portfolio_scope_urls) as
    # "incomplete" even when the fund's real listing page succeeded with real candidates.
    incomplete = any(f.get('status') != 'ok' or f.get('pages_succeeded', 0) < 1 for f in funds)
    if (not funds or crawled['summary']['candidates'] >= max_candidates
            or (incomplete and not allow_partial)
            or (allow_partial and not any(f.get('pages_succeeded', 0) > 0 for f in funds))):
        raise IngestRunError('crawl partial, failed, or candidate budget exhausted; no queue writes')
    loaded = match_runner.load_artifacts([str(artifact_path)], max_input_bytes=max_input_bytes,
                                         strict_candidate_identity=False)
    if len(loaded) != 1 or len(loaded[0].data['funds']) != len(funds):
        raise IngestRunError('incomplete crawl artifact; no queue writes')
    startups = load_startups_from_storage()
    _resolve_internal_candidates(loaded[0].data['funds'])
    # A conflicting identity on the same domain vetoes every occurrence, not just the later card.
    domain_names = {}
    for fund in loaded[0].data['funds']:
        for candidate in fund['candidates']:
            domain, reason = _domain(candidate['startup_url'], fund['url'])
            if domain and not reason:
                domain_names.setdefault(domain, set()).add((candidate['name'] or '').casefold())
    collisions = {domain for domain, names in domain_names.items() if len(names) > 1}
    results = []
    seen = set()
    selected = 0
    for fund in loaded[0].data['funds']:
        proposals = propose_matches(fund['candidates'], startups, source_url=fund['url'])
        for candidate, proposal in zip(fund['candidates'], proposals):
            url = candidate['startup_url']
            domain, reason = _domain(url, fund['url'])
            status = reason or ('collision' if domain in collisions else proposal['status'])
            if status == 'unknown':
                if domain in seen:
                    status = 'duplicate'
                else:
                    seen.add(domain)
                    try:
                        previous = latest_ingestion(domain) if check_history else None
                        if previous and previous['status'] in ('done', 'error'):
                            status = 'prior_' + previous['status']
                        elif selected >= max_enqueues:
                            status = 'limit'
                        elif not enqueue:
                            selected += 1
                            status = 'would_enqueue'
                        else:
                            # Recheck the complete live projection immediately before every write.
                            live = load_startups_from_storage()
                            refreshed = propose_matches([candidate], live, source_url=fund['url'])[0]
                            if refreshed['status'] != 'unknown' or any(
                                normalize_domain(row.get('domain') or '') == domain for row in live
                            ):
                                status = 'recheck_matched'
                            else:
                                selected += 1
                                row, is_new = enqueue_ingestion(url, None, requested_by_agent='agent')
                                status = 'queued' if is_new else 'already_queued'
                    except Exception as exc:
                        raise IngestRunError(f'partial queue run after {selected} selected: {type(exc).__name__}: {exc}; '
                                             'read back emitted IDs and prior error/done rows before rerun') from exc
            result = {'fund': fund.get('fund_id') or fund['url'], 'name': candidate['name'],
                      'url': url, 'domain': domain or None, 'status': status}
            if status in ('queued', 'already_queued'):
                result['queue_id'] = row['id']
            results.append(result)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)
    return results


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='Crawl portfolio and preview/queue unknown external sites')
    parser.add_argument('--scope', required=True)
    parser.add_argument('--artifact', required=True, help='new local crawler artifact (never reused)')
    parser.add_argument('--max-enqueues', type=int, default=10)
    parser.add_argument('--max-candidates', type=int, default=1000)
    parser.add_argument('--max-input-bytes', type=int, default=5 * 1024 * 1024)
    parser.add_argument('--enqueue', action='store_true', help='explicit DB queue writes; paid worker may ingest later')
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        rows = run(args.scope, args.artifact, max_enqueues=args.max_enqueues,
                   max_candidates=args.max_candidates, max_input_bytes=args.max_input_bytes,
                   enqueue=args.enqueue)
    except (IngestRunError, runner.ScopeError, runner.RunError,
            match_runner.ArtifactError, match_runner.StartupError, ValueError) as exc:
        print(f'ingest_runner: {exc}', file=sys.stderr)
        return 2
    print(json.dumps({'mode': 'enqueue' if args.enqueue else 'dry_run', 'statuses': {
        status: sum(r['status'] == status for r in rows) for status in sorted({r['status'] for r in rows})
    }}, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
