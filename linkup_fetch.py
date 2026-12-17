"""Linkup /v1/fetch: reads a page through Linkup's network when the VPS itself is refused -- official sites that
403/429 our scraper (main.ingest) and web.archive.org, which 429s the VPS's whole ASN (main._fallback_content).

Paid per request, so: only when LINKUP_API_KEY is set and LINKUP_FETCH != "0" (kill switch), at most
MAX_REQUESTS_PER_INGEST per ingestion (budget opened by main.ingest; no budget = no call), one bounded attempt and
no retry. Returns Linkup's raw HTML (includeRawContent), never its markdown: callers run it through main's own
parsers so the 'PAGE TITLE:' line the identity guard relies on is built the same way as for a live page.
"""
from __future__ import annotations

import contextvars
import os

import httpx

from storage import log_api_call

FETCH_URL = "https://api.linkup.so/v1/fetch"
MODEL = "linkup-fetch-standard"   # priced per request in pricing.py
TIMEOUT_S = 60.0
MAX_REQUESTS_PER_INGEST = 2

# A one-item list so the count is shared with the to_thread workers, which run on a copy of the context.
_budget: contextvars.ContextVar[list | None] = contextvars.ContextVar("linkup_budget", default=None)


def enabled() -> bool:
    return bool(os.environ.get("LINKUP_API_KEY")) and os.environ.get("LINKUP_FETCH") != "0"


def open_budget(n: int = MAX_REQUESTS_PER_INGEST) -> contextvars.Token:
    return _budget.set([n])


def close_budget(token: contextvars.Token) -> None:
    _budget.reset(token)


def fetch_html(url: str, render_js: bool = False) -> str | None:
    """The raw HTML of `url` as Linkup fetched it, or None (disabled, budget spent, any error, non-HTML).
    render_js=True asks Linkup to execute the page's JavaScript before returning it -- for the blocked-site
    fallback, where a client-rendered app (e.g. getarch.com's Next.js shell) leaves trafilatura under 200 chars
    of real text otherwise; wayback snapshots are static HTML already, so that path keeps the default."""
    budget = _budget.get()
    if not enabled() or not budget or budget[0] <= 0:
        return None
    budget[0] -= 1
    try:
        resp = httpx.post(FETCH_URL, timeout=TIMEOUT_S,
                          headers={"Authorization": f"Bearer {os.environ['LINKUP_API_KEY']}"},
                          json={"url": url, "mode": "standard", "renderJs": render_js, "includeRawContent": True})
    except httpx.HTTPError as e:
        print(f"[linkup] {url[:120]}: {type(e).__name__}", flush=True)
        return None
    if resp.status_code != 200:
        try:
            code = (resp.json().get("error") or {}).get("code")
        except Exception:
            code = None
        print(f"[linkup] {url[:120]}: HTTP {resp.status_code} {code or ''}".rstrip(), flush=True)
        return None
    log_api_call("linkup_fetch", MODEL, 0, 0, item_count=1)  # assumed billed on 200 only
    try:
        body = resp.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return None
    raw, content_type = body.get("rawContent"), body.get("contentType") or ""
    if not isinstance(raw, str) or not raw.strip() or (content_type and "html" not in content_type.lower()):
        print(f"[linkup] {url[:120]}: no HTML ({content_type or 'empty'})", flush=True)
        return None
    return raw
