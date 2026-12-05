"""Dry run of the acquired-site path (acquired_site.py) on real sites: live fetch, redirect detection, Wayback /
press fallback -- and nothing else. No DB write, no Mistral, no Jev, no asset upload.

    python diagnose_redirected_site.py https://aechelon.com https://martinuav.com --assume-in-map shield.ai=Shield\\ AI

--assume-in-map DOMAIN=NAME stands in for the compspro read (this command never opens the database unless --db
is given, which only READS compspro and the deal tables). web.archive.org answers 429 in bursts: a site whose
archive could not be reached for other transient reasons may be retried at the end of the run;
HTTP 429 is never retried or slept on. --retry-wait and --rounds bound non-429 retries.
"""
import argparse
import asyncio
import sys
import time

import acquired_site
import main


def _report(url, page, check, content=None, error=None) -> str:
    lines = [f"=== {url}",
             f"live final URL     : {page.final_url}",
             f"live fetch         : {'readable' if page.markdown else ('blocked: ' + str(page.blocked) if page.blocked else 'no readable content')}"]
    if check is None:
        lines.append("redirect           : none (same registrable domain)")
    else:
        lines.append(f"redirect           : {check.submitted_domain} -> {check.final_domain} ({check.reason}"
                     + (f", in map as {check.acquirer.get('name')!r}" if check.acquirer else "") + ")")
    parked = page.markdown is not None and acquired_site.is_parked_page(page.markdown)
    triggered = bool(check and check.triggered) or parked
    lines.append(f"protection         : {'TRIGGERED' if triggered else 'not triggered'}"
                 + (" (parked domain page)" if parked and not (check and check.triggered) else ""))
    if error is not None:
        lines.append(f"source chosen      : FAIL -- {error}")
    elif content is not None:
        lines.append(f"source chosen      : {content.source}")
        md = content.markdown
        title = next((l[len("PAGE TITLE: "):] for l in md.splitlines() if l.startswith("PAGE TITLE: ")), None)
        lines.append(f"page title         : {title}")
        lines.append(f"logo candidates    : {len(content.logo_candidates)}")
        for c in content.logo_candidates:
            lines.append(f"    - {c['url']} ({c['hint']})")
        lines.append(f"favicon (graph)    : {main._archived_favicon_candidate(content.logo_candidates) if content.archived else '(live: Google s2 / site favicon as before)'}")
        lines.append(f"linkedin           : {content.linkedin_url}")
        lines.append("markdown (first 400 chars):")
        lines.append("    " + md[:400].replace("\n", "\n    "))
    return "\n".join(lines)


async def _live(url):
    try:
        return await main.scrape_detailed(url), None
    except Exception as e:
        return main.ScrapeResult(None, [], None, None), e


def run(urls, in_map, use_db, rounds, retry_wait, out):
    lookup = None if use_db else (lambda domains: {d: in_map[d] for d in domains if d in in_map})
    client = main._NO_CLIENT if use_db else None
    pages = {}
    pending = list(urls)
    results = {}
    for rnd in range(1, rounds + 1):
        retry = []
        for url in pending:
            if url not in pages:
                pages[url] = asyncio.run(_live(url))
            page, live_error = pages[url]
            check = acquired_site.check_redirect(url, page.final_url, lookup=lookup)
            parked = page.markdown is not None and acquired_site.is_parked_page(page.markdown)
            if not ((check and check.triggered) or parked):
                if live_error is not None:
                    results[url] = _report(url, page, check, error=f"live fetch failed: {type(live_error).__name__}: {live_error}")
                elif page.markdown is None:
                    results[url] = _report(url, page, check, error=str(page.blocked or "no content"))
                else:
                    results[url] = _report(url, page, check, content=main.IngestContent(page.markdown, page.logo_candidates, page.linkedin_url))
                continue
            try:
                content = main._fallback_content(url, check if (check and check.triggered) else None, client=client)
                results[url] = _report(url, page, check, content=content)
            except ValueError as e:
                results[url] = _report(url, page, check, error=str(e))
                if "web.archive.org" in str(e) and "HTTP 429" not in str(e) and rnd < rounds:
                    retry.append(url)
        if not retry:
            break
        print(f"[dry-run] round {rnd}: Wayback unreachable for {retry}, retrying in {retry_wait}s", flush=True)
        time.sleep(retry_wait)
        pending = retry
    text = f"acquired-site dry run, {time.strftime('%Y-%m-%d %H:%M:%S %Z')}\n" \
           f"(no DB write, no Mistral/Jev; compspro {'read from DB' if use_db else 'assumed: ' + str(sorted(in_map))})\n\n" \
           + "\n\n".join(results[u] for u in urls) + "\n"
    print(text)
    if out:
        with open(out, "w") as f:
            f.write(text)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--assume-in-map", action="append", default=[], metavar="DOMAIN=NAME")
    ap.add_argument("--db", action="store_true", help="read compspro/acquisitions from Supabase (read-only)")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--retry-wait", type=int, default=120)
    ap.add_argument("--out")
    a = ap.parse_args()
    in_map = {}
    for item in a.assume_in_map:
        dom, _, name = item.partition("=")
        in_map[dom] = {"id": f"assumed-{dom}", "name": name or dom, "domain": dom}
    run(a.urls, in_map, a.db, a.rounds, a.retry_wait, a.out)
    sys.exit(0)
