"""Minimal Linkup /v1/search client for offline-tested startup discovery.

The caller receives Linkup's ordered ``results`` list unchanged on a successful
response, or ``None`` when search is disabled or cannot be read safely. The
explicit ``log_usage=False`` mode is used by dry-runs so they do not write
billing telemetry.
"""
from __future__ import annotations

import json
import os
import threading
import time

import httpx

from storage import log_api_call

SEARCH_URL = "https://api.linkup.so/v1/search"
MODEL = "linkup-search-fast"  # priced per successful HTTP 200 in pricing.py
ANSWER_MODEL = "linkup-search-standard"  # sourcedAnswer, standard depth; price confirmed on the dashboard
STRUCTURED_MODEL = "linkup-search-structured"  # outputType=structured, standard depth
TIMEOUT_S = 60.0
ANSWER_TIMEOUT_S = 90.0
# Funding gather: 3 startups x 4 windows hit Linkup at once and drew HTTP 429s. Cap in-flight window searches and
# retry a 429/5xx/network failure twice; other callers (site resolution, press fallback) keep one attempt.
WINDOW_SLOTS = threading.BoundedSemaphore(4)
WINDOW_RETRY_WAITS = (2.0, 5.0)
MAX_RETRY_AFTER_S = 10.0


class NoCredit(Exception):
    """The Linkup account is out of funds: a 429 that no retry can fix, unlike throttling."""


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
        return _search_results({
            "q": query or f'"{startup_name}" official website',
            "depth": "fast",
            "outputType": "searchResults",
            "maxResults": 5,
        }, log_usage)
    except NoCredit:
        return None


def search_window(query: str, from_date: str | None = None, to_date: str | None = None,
                  exclude_domains=(), *, log_usage: bool = True) -> list[dict] | None:
    """Fast searchResults bounded to [from_date, to_date] (ISO dates, either may be None), up to 20 results, for the
    funding gather (FUNDING_GATHER=linkup). None on any safe failure, like ``search``, except
    an empty account, which raises NoCredit so the gather can fall back to Google News."""
    if not enabled():
        return None
    payload = {"q": query, "depth": "fast", "outputType": "searchResults", "maxResults": 20,
               "excludeDomains": list(exclude_domains)}
    if from_date:
        payload["fromDate"] = from_date
    if to_date:
        payload["toDate"] = to_date
    with WINDOW_SLOTS:
        return _search_results(payload, log_usage, WINDOW_RETRY_WAITS)


def _retry_wait(response: httpx.Response, default: float) -> float:
    retry_after = response.headers.get("Retry-After", "").strip()
    # delta-seconds only; absent or an HTTP date keeps the default backoff
    return min(float(retry_after), MAX_RETRY_AFTER_S) if retry_after.isdigit() else default


def _search_results(payload: dict, log_usage: bool, retry_waits=()) -> list[dict] | None:
    for attempt in range(len(retry_waits) + 1):
        last = attempt == len(retry_waits)
        try:
            response = httpx.post(
                SEARCH_URL,
                timeout=TIMEOUT_S,
                headers={
                    "Authorization": f"Bearer {os.environ['LINKUP_API_KEY']}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        except httpx.HTTPError as error:
            print(f"[linkup_search] {type(error).__name__}", flush=True)
            if last:
                return None
            time.sleep(retry_waits[attempt])
            continue

        if response.status_code == 200:
            break
        print(f"[linkup_search] HTTP {response.status_code}", flush=True)
        if response.status_code == 429 and "INSUFFICIENT_FUNDS" in response.text:
            raise NoCredit
        if last or not (response.status_code == 429 or response.status_code >= 500):
            return None
        time.sleep(_retry_wait(response, retry_waits[attempt]))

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


def sourced_answer(query: str, *, depth: str = "standard", log_usage: bool = True) -> dict | None:
    """Return {"answer": str, "sources": [{"name","url"}, ...]} for a sourced-answer search, or None on a
    safe failure. Used by the shadow run to measure investor recall; it is a richer (and pricier) mode than
    ``search`` and is called only on rounds with an investor gap."""
    if not enabled():
        return None
    try:
        response = httpx.post(
            SEARCH_URL,
            timeout=ANSWER_TIMEOUT_S,
            headers={
                "Authorization": f"Bearer {os.environ['LINKUP_API_KEY']}",
                "Content-Type": "application/json",
            },
            json={"q": query, "depth": depth, "outputType": "sourcedAnswer"},
        )
    except httpx.HTTPError as error:
        print(f"[linkup_search] sourcedAnswer {type(error).__name__}", flush=True)
        return None

    if response.status_code != 200:
        print(f"[linkup_search] sourcedAnswer HTTP {response.status_code}", flush=True)
        return None

    if log_usage:
        log_api_call("linkup_search_answer", ANSWER_MODEL, 0, 0, item_count=1)
    try:
        body = response.json()
    except ValueError:
        print("[linkup_search] sourcedAnswer invalid JSON", flush=True)
        return None
    if not isinstance(body, dict) or not isinstance(body.get("answer"), str):
        print("[linkup_search] sourcedAnswer invalid body", flush=True)
        return None
    sources = body.get("sources")
    return {"answer": body["answer"], "sources": sources if isinstance(sources, list) else []}


def structured(query: str, schema: dict, *, from_date: str | None = None, to_date: str | None = None,
               log_usage: bool = True) -> dict | None:
    """Return {"data": dict, "sources": [...]} for an outputType=structured search filled against ``schema``
    (a JSON-schema dict, root type object), or None on a safe failure. includeSources=true wraps the payload as
    {"data", "sources"}; a bare object (no sources) is accepted too since the wrapped shape is unverified live."""
    if not enabled():
        return None
    payload = {"q": query, "depth": "standard", "outputType": "structured",
               "structuredOutputSchema": json.dumps(schema), "includeSources": True}
    if from_date:
        payload["fromDate"] = from_date
    if to_date:
        payload["toDate"] = to_date
    try:
        response = httpx.post(
            SEARCH_URL,
            timeout=ANSWER_TIMEOUT_S,
            headers={
                "Authorization": f"Bearer {os.environ['LINKUP_API_KEY']}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
    except httpx.HTTPError as error:
        print(f"[linkup_search] structured {type(error).__name__}", flush=True)
        return None

    if response.status_code != 200:
        print(f"[linkup_search] structured HTTP {response.status_code}", flush=True)
        return None

    if log_usage:
        log_api_call("linkup_search_structured", STRUCTURED_MODEL, 0, 0, item_count=1)
    try:
        body = response.json()
    except ValueError:
        print("[linkup_search] structured invalid JSON", flush=True)
        return None
    if not isinstance(body, dict):
        print("[linkup_search] structured invalid body", flush=True)
        return None
    if isinstance(body.get("data"), dict):
        sources = body.get("sources")
        return {"data": body["data"], "sources": sources if isinstance(sources, list) else []}
    return {"data": body, "sources": []}
