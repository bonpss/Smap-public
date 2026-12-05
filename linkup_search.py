"""Minimal Linkup /v1/search client for offline-tested startup discovery.

The caller receives Linkup's ordered ``results`` list unchanged on a successful
response, or ``None`` when search is disabled or cannot be read safely. The
explicit ``log_usage=False`` mode is used by dry-runs so they do not write
billing telemetry.
"""
from __future__ import annotations

import os

import httpx

from storage import log_api_call

SEARCH_URL = "https://api.linkup.so/v1/search"
MODEL = "linkup-search-fast"  # priced per successful HTTP 200 in pricing.py
TIMEOUT_S = 60.0


def enabled() -> bool:
    return bool(os.environ.get("LINKUP_API_KEY")) and os.environ.get("LINKUP_SEARCH") != "0"


def search(startup_name: str, *, query: str | None = None, log_usage: bool = True) -> list[dict] | None:
    """Return ordered raw Linkup search results, or ``None`` on a safe failure.

    ``query`` is optional for existing official-site callers; dedicated passes can
    supply a provider query without changing this transport client.
    """
    if not enabled():
        return None

    try:
        response = httpx.post(
            SEARCH_URL,
            timeout=TIMEOUT_S,
            headers={
                "Authorization": f"Bearer {os.environ['LINKUP_API_KEY']}",
                "Content-Type": "application/json",
            },
            json={
                "q": query or f'"{startup_name}" official website',
                "depth": "fast",
                "outputType": "searchResults",
                "maxResults": 5,
            },
        )
    except httpx.HTTPError as error:
        print(f"[linkup_search] {type(error).__name__}", flush=True)
        return None

    if response.status_code != 200:
        print(f"[linkup_search] HTTP {response.status_code}", flush=True)
        return None

    if log_usage:
        log_api_call("linkup_search", MODEL, 0, 0, item_count=1)
    try:
        body = response.json()
    except ValueError:
        print("[linkup_search] invalid JSON", flush=True)
        return None

    results = body.get("results") if isinstance(body, dict) else None
    if not isinstance(results, list) or not all(isinstance(result, dict) for result in results):
        print("[linkup_search] invalid results", flush=True)
        return None
    return results
