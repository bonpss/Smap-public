# python backfill_linkedin_urls.py [--limit N] [--dry-run]
"""One-off backfill: recover linkedin_url for compspro rows that have none,
by re-scraping each startup's own website and looking for a linkedin.com/
company/ link in the raw HTML.

Deliberately reuses main.scrape() -- not main.ingest() -- so this never calls
extract()/compare() and therefore never touches Mistral: scrape() only does
an HTTP fetch (or a Playwright fallback for JS-rendered sites) plus
deterministic regex/trafilatura parsing, and the LinkedIn link itself is
found by main._linkedin_url_from_html(), a plain regex scan, not an LLM call.
When the homepage has none, a few usual subpages (/about, /careers, /contact,
legal notice...) are fetched over plain HTTP and scanned the same way.

Safe to interrupt and rerun -- progress is the `linkedin_url is null` filter
itself, not a separate progress file.

Never touches a LinkedIn URL the owner set by hand (compspro.manual_fields,
migration 039) -- including one he CLEARED, which is NULL like a missing one:
such rows are skipped when listed, and the write itself is conditional on the
lock still being absent, so an edit made while the backfill runs survives too.
"""

import argparse
import asyncio
from urllib.parse import urljoin

import httpx

from dotenv import load_dotenv

from main import _FULL_BROWSER_UA, _linkedin_url_from_html, _safe_httpx_get_async, scrape
from storage import MANUAL_FIELDS_COLUMN, _client, _select_compspro_with_lock, locked_fields, respect_manual_fields

FIELD = "linkedin_url"

# Where a site that keeps its homepage bare usually links its LinkedIn page, in the order tried.
SUBPAGES = ("/about", "/about-us", "/company", "/careers", "/contact", "/team",
            "/a-propos", "/mentions-legales", "/imprint", "/impressum", "/legal")

load_dotenv()


def fetch_pending(limit: int, client=None) -> list[dict]:
    """Rows with no linkedin_url that the owner has not locked. Before migration 039 there is no lock column and
    every NULL row is pending, as before."""
    client = client or _client()
    rows = _select_compspro_with_lock(
        client, "id, name, website",
        lambda q: q.is_(FIELD, "null").neq("website", "").order("id").limit(limit),
    ).data or []
    return [r for r in rows if FIELD not in locked_fields(r)]


async def linkedin_from_subpages(website: str, name: str | None = None, subpages=SUBPAGES) -> str | None:
    """First LinkedIn page found on one of `subpages` of `website` (plain HTTP, SSRF-guarded like scrape()'s
    light fetch); None when none of them links one or they all fail."""
    headers = {"User-Agent": _FULL_BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
    async with httpx.AsyncClient(timeout=15) as client:
        for path in subpages:
            url = urljoin(website, path)
            try:
                resp = await _safe_httpx_get_async(client, url, headers=headers)
            except Exception:
                continue
            if resp.status_code >= 400:
                continue
            found = _linkedin_url_from_html(resp.text, str(resp.url), name)
            if found:
                return found
    return None


async def find_linkedin_url(website: str, name: str | None = None) -> str | None:
    """The startup's LinkedIn page from its homepage (scrape(): light fetch, Playwright fallback), else from
    the usual subpages."""
    _markdown, _logo_candidates, linkedin_url = await scrape(website)
    return linkedin_url or await linkedin_from_subpages(website, name)


def save_found(client, row: dict, linkedin_url: str) -> bool:
    """Write the URL found for `row` unless it is locked. The update is filtered on the lock being absent (when the
    column exists), so an owner edit landing between the listing and this write is not overwritten. Returns
    whether a write was attempted."""
    update = respect_manual_fields({FIELD: linkedin_url}, row)
    if not update:
        return False
    q = client.table("compspro").update(update).eq("id", row["id"]).is_(FIELD, "null")
    if MANUAL_FIELDS_COLUMN in row:
        q = q.not_.contains(MANUAL_FIELDS_COLUMN, [FIELD])
    q.execute()
    return True


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=100, help="max rows to process")
    parser.add_argument("--dry-run", action="store_true", help="scrape and report, no writes")
    args = parser.parse_args()

    client = _client()
    pending = fetch_pending(args.limit, client)
    print(f"{len(pending)} row(s) missing linkedin_url (limit {args.limit})\n")

    found, not_found, errors = 0, 0, []

    for i, row in enumerate(pending, 1):
        name, website = row["name"], row["website"]
        print(f"[{i}/{len(pending)}] {name} ({website})", flush=True)
        try:
            linkedin_url = await find_linkedin_url(website, name)
        except Exception as e:
            print(f"    error: {e}")
            errors.append((name, str(e)))
            continue

        if not linkedin_url:
            print("    no linkedin link found")
            not_found += 1
            continue

        print(f"    found: {linkedin_url}")
        found += 1
        if not args.dry_run:
            save_found(client, row, linkedin_url)

    print(f"\nDone — {found} found{' (dry run, not saved)' if args.dry_run else ' and saved'}, {not_found} not found, {len(errors)} error(s)")
    if errors:
        for name, msg in errors:
            print(f"  error: {name}: {msg}")


if __name__ == "__main__":
    asyncio.run(main())
