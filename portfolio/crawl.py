"""Passive, fail-closed portfolio crawler. The default fetcher is the shared SSRF-safe helper;
 tests can inject a mapping-backed fetcher and never touch the network."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
import html
import json
import re
import time
from typing import Callable
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit
import httpx

import net_security
try:  # Optional for HTTP/SSR deployments that never need the JS fallback.
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - exercised in deployments without Playwright
    sync_playwright = None

PORTFOLIO_PATHS = frozenset({"portfolio", "companies", "our-companies", "investments", "venture", "partners"})
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})

@dataclass(frozen=True)
class CrawlLimits:
    max_pages: int = 8
    max_depth: int = 2
    max_bytes: int = 512 * 1024
    max_redirects: int = 4
    max_requests: int = 64
    max_seconds: float = 0  # 0 preserves the ordinary crawler's existing behavior.

@dataclass
class CrawlResult:
    pages: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    visited: list[str] = field(default_factory=list)
    bytes_used: int = 0
    requests_used: int = 0
    redirects_used: int = 0


def _url(url: str) -> str:
    p = urlsplit(url)
    if p.scheme.lower() not in {"http", "https"} or not p.hostname or p.username or p.password:
        raise ValueError("unsafe portfolio URL")
    host = p.hostname.lower()
    port = p.port
    if (p.scheme.lower(), port) in {("http", 80), ("https", 443)}:
        port = None
    host_display = f"[{host}]" if ":" in host else host
    netloc = host_display if port is None else f"{host_display}:{port}"
    return urlunsplit((p.scheme.lower(), netloc, p.path or "/", p.query, ""))


def _same_site(a: str, b: str) -> bool:
    """Allow only the origin host and its explicit www/bare alias.

    Registrable-domain matching is unsafe for hosted suffixes such as
    ``github.io``: it would make every tenant on that suffix same-site.
    """
    def key(url: str):
        parsed = urlsplit(url)
        scheme = parsed.scheme.casefold()
        if scheme not in {"http", "https"}:
            return None
        host = (parsed.hostname or "").casefold()
        if not host:
            return None
        if host.startswith("www."):
            host = host[4:]
        port = parsed.port
        if (scheme, port) in {("http", 80), ("https", 443)}:
            port = None
        return host, port
    try:
        return key(a) == key(b)
    except ValueError:
        return False


def _decode_path(url: str) -> str | None:
    """Return the fully percent-decoded path, or None if missing/malformed/traversal."""
    path = urlsplit(url).path
    if not path:
        return None
    # Decode repeatedly so double-encoded separators/dot segments cannot survive
    # this check and be interpreted differently by the HTTP server.
    for _ in range(8):
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    else:
        return None
    segments = path.replace("\\", "/").split("/")
    if any(segment in {".", ".."} for segment in segments):
        return None
    return path


def _safe_path(url: str) -> bool:
    """Reject malformed/traversal paths, independent of the portfolio-path allowlist."""
    return _decode_path(url) is not None


def _candidate(url: str) -> bool:
    path = _decode_path(url)
    if path is None:
        return False
    segments = path.replace("\\", "/").split("/")
    return next((segment for segment in segments if segment), "").casefold() in PORTFOLIO_PATHS


# Some fund sites (gigascale.com, 2026-11-12) answer 403 to httpx's default UA and 200 to a browser one;
# others (Cloudflare) refuse a fake browser UA: so the default client goes first, the browser UA only on refusal.
_BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"


def fund_page_get(url: str, **kwargs):
    return _fund_page_get_with_metrics(url, **kwargs)[0]


def _fund_page_get_with_metrics(url: str, **kwargs):
    max_requests = kwargs.pop("max_requests", None)
    response = net_security.safe_get(url, **kwargs)
    requests = 1
    bytes_used = len(getattr(response, "content", b""))
    redirects = getattr(response, "redirects", 0)
    if response.status_code in (401, 403) and (max_requests is None or requests < max_requests):
        retry_kwargs = dict(kwargs)
        if "max_bytes" in retry_kwargs:
            retry_kwargs["max_bytes"] = max(0, retry_kwargs["max_bytes"] - bytes_used)
        if "max_redirects" in retry_kwargs:
            retry_kwargs["max_redirects"] = max(0, retry_kwargs["max_redirects"] - redirects)
        if retry_kwargs.get("max_bytes", 1) > 0:
            response = net_security.safe_get(url, headers={"User-Agent": _BROWSER_UA}, **retry_kwargs)
            requests += 1
            bytes_used += len(getattr(response, "content", b""))
            redirects += getattr(response, "redirects", 0)
    return response, requests, bytes_used, redirects


class _JinaFetchError(RuntimeError):
    def __init__(self, message: str, *, requests: int = 0, bytes_used: int = 0,
                 redirects: int = 0):
        super().__init__(message)
        self.requests = requests
        self.bytes_used = bytes_used
        self.redirects = redirects


_MARKDOWN_LINK_RE = re.compile(
    r"(?<!\!)\[([^]\n]{0,200})\]\(\s*((?:https?://|/)[^\s)]+)(?:\s+[^)]*)?\)"
)


# shortcut: list-item inline links only; use a Markdown parser if Reader output needs richer structure.
def _markdown_to_portfolio_html(markdown: str | bytes) -> bytes:
    """Convert only list-item Markdown links into parser-compatible card HTML."""
    text = markdown.decode("utf-8", "replace") if isinstance(markdown, bytes) else markdown
    cards = []
    for line in text.splitlines():
        if not re.match(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)", line):
            continue
        for match in _MARKDOWN_LINK_RE.finditer(line):
            raw_label = html.unescape(match.group(1))
            if "![" in raw_label:
                continue
            label = re.sub(r"[*_`~]", "", raw_label).strip()
            cards.append(
                '<article><a href="{}">{}</a></article>'.format(
                    html.escape(match.group(2), quote=True), html.escape(label)
                )
            )
    return "\n".join(cards).encode("utf-8")


def _jina_reader_url(url: str) -> str:
    public_url = _url(url)
    net_security.assert_safe_url(public_url)
    target = urlsplit(public_url)
    # Jina's public Reader endpoint accepts the original public URL as a path;
    # use HTTP there so HTTPS-only fund URLs match the proven Reader route.
    reader_target = urlunsplit(("http", target.netloc, target.path or "/", target.query, ""))
    return "https://r.jina.ai/" + quote(
        reader_target, safe=":/?&=%@-._~!$'()*+,;"
    )


def _fetch_jina_reader(url: str, limits: CrawlLimits) -> dict:
    try:
        jina_url = _jina_reader_url(url)
    except Exception as exc:
        raise _JinaFetchError(str(exc)) from exc
    try:
        response = net_security.safe_get(
            jina_url,
            max_bytes=limits.max_bytes,
            timeout=15,
            max_redirects=min(limits.max_redirects, max(0, limits.max_requests - 1)),
        )
    except Exception as exc:
        redirects = getattr(exc, "redirects", 0)
        bytes_used = getattr(exc, "bytes_consumed", 0)
        raise _JinaFetchError(
            str(exc), requests=max(1, redirects + 1), bytes_used=max(0, bytes_used),
            redirects=max(0, redirects),
        ) from exc
    body = bytes(getattr(response, "content", b""))
    redirects = getattr(response, "redirects", 0)
    if response.status_code != 200:
        raise _JinaFetchError(
            f"Jina Reader returned HTTP {response.status_code}", requests=redirects + 1,
            bytes_used=len(body), redirects=redirects,
        )
    return {
        "status": 200,
        "body": _markdown_to_portfolio_html(body),
        "url": _url(url),
        "requests": redirects + 1,
        "bytes_used": len(body),
        "redirects": redirects,
    }


def _default_fetch(url: str, limits: CrawlLimits) -> dict:
    response, requests, bytes_used, redirects = _fund_page_get_with_metrics(
        url, max_bytes=limits.max_bytes, max_requests=limits.max_requests,
        timeout=15, max_redirects=limits.max_redirects,
    )
    result = {"status": response.status_code, "body": response.content, "url": response.url,
              "requests": requests, "redirects": redirects, "bytes_used": bytes_used}
    fallback_errors = []
    if response.status_code in (401, 403):
        if requests < limits.max_requests and bytes_used < limits.max_bytes and redirects <= limits.max_redirects:
            remaining = replace(
                limits,
                max_bytes=limits.max_bytes - bytes_used,
                max_requests=limits.max_requests - requests,
                max_redirects=limits.max_redirects - redirects,
            )
            # Prefer the bounded public reader: a blocked VPS Chromium request can
            # consume the remaining response budget while still returning 403.
            if min(remaining.max_bytes, remaining.max_requests, remaining.max_redirects + 1) > 0:
                try:
                    jina = _fetch_jina_reader(url, remaining)
                except _JinaFetchError as exc:
                    fallback_errors.append(f"jina: {type(exc).__name__}: {str(exc)[:160]}")
                    result["requests"] += min(exc.requests, remaining.max_requests)
                    result["bytes_used"] += min(exc.bytes_used, remaining.max_bytes)
                    result["redirects"] += min(exc.redirects, remaining.max_redirects)
                else:
                    result["requests"] += jina["requests"]
                    result["bytes_used"] += jina["bytes_used"]
                    result["redirects"] += jina["redirects"]
                    if jina["body"]:
                        return {**jina, "requests": result["requests"],
                                "bytes_used": result["bytes_used"], "redirects": result["redirects"]}
                    # Jina's Reader doesn't execute client JS either: a 200 with no list-item
                    # links (e.g. a client-rendered portfolio grid) is not real content -- fall
                    # through to the browser render instead of returning this empty "success".
                    fallback_errors.append("jina: empty body (no list-item links found)")
            remaining = replace(
                limits,
                max_bytes=max(0, limits.max_bytes - result["bytes_used"]),
                max_requests=max(0, limits.max_requests - result["requests"]),
                max_redirects=max(0, limits.max_redirects - result["redirects"]),
            )
            if min(remaining.max_bytes, remaining.max_requests, remaining.max_redirects + 1) > 0:
                try:
                    rendered = _fetch_webflow_rendered(url, remaining)
                except _BrowserFetchError as exc:
                    fallback_errors.append(f"browser: {type(exc).__name__}: {str(exc)[:160]}")
                    result["requests"] += min(exc.requests, remaining.max_requests)
                    result["bytes_used"] += min(exc.bytes_used, remaining.max_bytes)
                    result["redirects"] += min(exc.redirects, remaining.max_redirects)
                else:
                    result["requests"] += rendered["requests"]
                    result["bytes_used"] += rendered["bytes_used"]
                    result["redirects"] += rendered["redirects"]
                    if rendered["status"] == 200:
                        return {**rendered, "requests": result["requests"],
                                "bytes_used": result["bytes_used"], "redirects": result["redirects"]}
                    fallback_errors.append(f"browser: HTTP {rendered['status']}")
        if fallback_errors:
            result["error"] = "; ".join(fallback_errors)[:256]
        return result
    if response.status_code == 200 and _is_webflow_paginated(response.content):
        remaining = replace(
            limits,
            max_bytes=limits.max_bytes - len(response.content),
            max_redirects=limits.max_redirects - redirects,
            max_requests=limits.max_requests - result["requests"],
        )
        try:
            rendered = _fetch_webflow_rendered(url, remaining)
        except _BrowserFetchError as exc:
            exc.requests += result["requests"]
            exc.bytes_used += bytes_used
            exc.redirects += result["redirects"]
            raise
        result.update(
            status=rendered["status"], body=rendered["body"], url=rendered["url"],
            requests=result["requests"] + rendered["requests"],
            redirects=result["redirects"] + rendered["redirects"],
            bytes_used=bytes_used + rendered["bytes_used"],
        )
    elif response.status_code == 200 and _is_js_app_shell(response.content) \
            and not _has_portfolio_candidates(response.content, result["url"]):
        # Client-rendered shell with no server-side portfolio: render it with a
        # browser so the JS-built cards (and nav links to /portfolio) become real
        # HTML. On any render failure keep the original shell -- it is no worse
        # than today's empty parse, just annotated.
        remaining = replace(
            limits,
            max_bytes=max(0, limits.max_bytes - result["bytes_used"]),
            max_requests=max(0, limits.max_requests - result["requests"]),
            max_redirects=max(0, limits.max_redirects - result["redirects"]),
        )
        if min(remaining.max_bytes, remaining.max_requests, remaining.max_redirects + 1) > 0:
            try:
                rendered = _fetch_webflow_rendered(url, remaining, spa=True)
            except _BrowserFetchError as exc:
                result["requests"] += min(exc.requests, remaining.max_requests)
                result["bytes_used"] += min(exc.bytes_used, remaining.max_bytes)
                result["redirects"] += min(exc.redirects, remaining.max_redirects)
                result["error"] = f"spa-render: {type(exc).__name__}: {str(exc)[:160]}"[:256]
            else:
                result["requests"] += rendered["requests"]
                result["bytes_used"] += rendered["bytes_used"]
                result["redirects"] += rendered["redirects"]
                if rendered["status"] == 200:
                    return {**rendered, "requests": result["requests"],
                            "bytes_used": result["bytes_used"], "redirects": result["redirects"]}
                result["error"] = f"spa-render: HTTP {rendered['status']}"
    return result


_WEBFLOW_LIST_RE = re.compile(rb"fs-list-instance\s*=\s*['\"]main['\"]", re.I)
_PAGINATION_LABEL_RE = re.compile(rb"aria-label\s*=\s*['\"]Page\s+\d+\s+of\s+\d+['\"]", re.I)


def _is_webflow_paginated(body: bytes | bytearray | str) -> bool:
    raw = body.encode("utf-8", "replace") if isinstance(body, str) else bytes(body)
    return bool(_WEBFLOW_LIST_RE.search(raw) and _PAGINATION_LABEL_RE.search(raw))


# A JS-app shell ships a bundler entry (ES module or hashed Vite/Next/CRA chunk)
# and almost no server-rendered HTML: the portfolio only exists after the client
# script runs. A real SSR page carries its content as text, so it never matches.
_JS_BUNDLE_RE = re.compile(
    rb"<script[^>]+type\s*=\s*['\"]module['\"]"
    rb"|<script[^>]+src\s*=\s*['\"][^'\"]*/(?:assets/index-|_next/static/|static/js/)[^'\"]*\.m?js",
    re.I,
)
_SCRIPT_STYLE_RE = re.compile(rb"(?is)<(script|style|template|noscript)\b.*?</\1>")
_TAG_RE = re.compile(rb"(?s)<[^>]+>")


def _is_js_app_shell(body: bytes | bytearray | str, *, max_text: int = 500) -> bool:
    raw = body.encode("utf-8", "replace") if isinstance(body, str) else bytes(body)
    if not _JS_BUNDLE_RE.search(raw):
        return False
    text = _TAG_RE.sub(b" ", _SCRIPT_STYLE_RE.sub(b" ", raw))
    return len(re.sub(rb"\s+", b" ", text).strip()) < max_text


def _has_portfolio_candidates(body: bytes | bytearray | str, url: str) -> bool:
    from .parse import parse_portfolio_page
    return bool(parse_portfolio_page(body, url))


def _gaingels_pages(body: bytes, url: str) -> int:
    if (urlsplit(url).hostname or "").removeprefix("www.") != "gaingels.com" or urlsplit(url).path.rstrip("/") != "/portfolio" or urlsplit(url).query:
        return 0
    match = re.search(rb'window\.FWP_JSON\s*=\s*(\{.*?\});\s*(?:window\.FWP_HTTP|</script>)', body, re.S)
    if not match:
        return 0
    try:
        config = json.loads(match.group(1))
        if config.get("ajaxurl") != "https://gaingels.com/wp-json/facetwp/v1/refresh":
            return 0
        pager = config["preload_data"]["settings"]["pager"]
        pages = pager["total_pages"]
        return pages if type(pages) is int and 1 <= pages <= 1000 else 0
    except (ValueError, KeyError, TypeError):
        return 0


def _gaingels_fetch(page: int, limits: CrawlLimits) -> dict:
    """One read-only FacetWP refresh; fixed endpoint, no redirects or unbounded body."""
    endpoint = "https://gaingels.com/wp-json/facetwp/v1/refresh"
    net_security.assert_safe_url(endpoint)
    data = {"action": "facetwp_refresh", "data": {
        "facets": {"load_more": []}, "frozen_facets": {},
        "http_params": {"get": [], "uri": "portfolio", "url_vars": []},
        "template": "portfolio_companies", "extras": {"per_page": "default", "sort": "default"},
        "soft_refresh": 0, "is_bfcache": 1, "first_load": 0, "paged": page,
    }}
    consumed = 0
    body = bytearray()
    deadline = time.monotonic() + limits.max_seconds if limits.max_seconds else None
    try:
        with httpx.Client(timeout=min(15, limits.max_seconds) if limits.max_seconds else 15,
                          follow_redirects=False) as client:
            with client.stream("POST", endpoint, json=data, headers={"Referer": "https://gaingels.com/portfolio/"}) as response:
                for chunk in response.iter_bytes():
                    consumed += len(chunk)
                    if consumed > limits.max_bytes or (deadline is not None and time.monotonic() >= deadline):
                        raise ValueError("FacetWP byte or time budget exhausted")
                    body.extend(chunk)
                if response.status_code != 200 or response.is_redirect:
                    raise ValueError("FacetWP HTTP failure or redirect")
        payload = json.loads(body)
        pager = payload["settings"]["pager"]
        template = payload["template"]
        if pager["page"] != page or not isinstance(template, str) or "company-data" not in template:
            raise ValueError("FacetWP page mismatch or empty template")
        return {"status": 200, "url": "https://gaingels.com/portfolio/", "body": template.encode(),
                "requests": 1, "bytes_used": consumed}
    except Exception as exc:
        raise _BrowserFetchError(str(exc), requests=1, bytes_used=consumed) from exc


class _BrowserFetchError(RuntimeError):
    def __init__(self, message: str, *, requests: int = 0, bytes_used: int = 0,
                 redirects: int = 0):
        super().__init__(message)
        self.requests = requests
        self.bytes_used = bytes_used
        self.redirects = redirects


def _fetch_webflow_rendered(url: str, limits: CrawlLimits, *, spa: bool = False) -> dict:
    """Render a page with a bounded, budget-counted headless browser.

    Two modes share the same SSRF/budget scaffold: the default waits for an
    explicitly detected client-paginated Webflow list; ``spa=True`` waits for a
    generic client app (empty shell + bundle) to settle via network idle. Every
    other page keeps the fast HTTP path. Browser requests are counted and guarded
    individually because page JavaScript can navigate or fetch a different URL
    after the initial SSRF check.
    """
    if sync_playwright is None:
        raise _BrowserFetchError("Playwright is unavailable")
    state = {"requests": 0, "bytes": 0, "document_bytes": 0,
             "redirects": 0, "error": None}

    def redirect_depth(request) -> int:
        depth = 0
        previous = getattr(request, "redirected_from", None)
        while previous is not None:
            depth += 1
            previous = getattr(previous, "redirected_from", None)
        return depth

    def request_handler(route) -> None:
        request = route.request
        request_url = request.url
        if urlsplit(request_url).scheme not in {"http", "https"}:
            route.continue_()
            return
        resource_type = getattr(request, "resource_type", "")
        if resource_type in {"image", "media", "font", "stylesheet"}:
            route.abort()
            return
        state["requests"] += 1
        try:
            net_security.assert_safe_url(request_url)
        except Exception as exc:
            state["error"] = exc
            route.abort()
            return
        state["redirects"] = max(state["redirects"], redirect_depth(request))
        request_host = (urlsplit(request_url).hostname or "").casefold()
        root_host = (urlsplit(url).hostname or "").casefold()
        # Webflow's runtime and list data may be third-party; only allow those
        # executable/data resource types across origins.
        if request_host.removeprefix("www.") != root_host.removeprefix("www.") \
                and resource_type not in {"script", "xhr", "fetch"}:
            route.abort()
            return
        if state["requests"] > limits.max_requests or state["redirects"] > limits.max_redirects:
            state["error"] = ValueError("browser request budget exhausted")
            route.abort()
            return
        route.continue_()

    def response_handler(response) -> None:
        response_url = getattr(response, "url", "")
        if urlsplit(response_url).scheme not in {"http", "https"}:
            return
        request = getattr(response, "request", None)
        resource_type = getattr(request, "resource_type", "")
        status = getattr(response, "status", 0)
        body_reader = getattr(response, "body", None)
        size = 0
        # A redirect response (a hop on the way to the final document, e.g. the bot-check
        # itself issuing one) has no readable body by definition -- Playwright raises calling
        # .body() on it, which is not a real fetch failure and must not be fatal.
        if callable(body_reader) and not (300 <= status < 400):
            try:
                payload = body_reader()
                size = len(payload) if isinstance(payload, (bytes, bytearray)) else 0
            except Exception:
                # Real-world pages pull in many third-party/ad/tracker subresources whose
                # body can legitimately be unreadable (aborted, already consumed, opaque) --
                # only the main document's body is load-bearing, so only fail closed on that.
                if resource_type == "document":
                    state["error"] = ValueError("browser response body unavailable")
        else:
            headers = getattr(response, "headers", {}) or {}
            try:
                size = int(headers.get("content-length", 0))
            except (TypeError, ValueError):
                if resource_type == "document":
                    state["error"] = ValueError("invalid browser response length")
                size = 0
        state["redirects"] = max(
            state["redirects"], redirect_depth(request) + (1 if 300 <= status < 400 else 0)
        )
        if resource_type == "document":
            state["document_bytes"] += size
        else:
            state["bytes"] += size

    browser = None
    try:
        with sync_playwright() as playwright:
            # --disable-blink-features=AutomationControlled + hiding navigator.webdriver:
            # some bot-protection fronts (e.g. Vercel's) serve a JS challenge page instead of
            # the real document to a fingerprinted headless browser, returning HTTP 200 with
            # an empty/placeholder body rather than an error status the retry logic would catch.
            browser = playwright.chromium.launch(
                headless=True, args=["--disable-blink-features=AutomationControlled"]
            )
            context = browser.new_context(
                ignore_https_errors=True, locale="en-US", user_agent=_BROWSER_UA
            )
            context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            context.route("**/*", request_handler)
            page = context.new_page()
            page.on("response", response_handler)
            response = page.goto(url, wait_until="domcontentloaded", timeout=60000)
            if spa:
                # Generic client app: let its initial data fetch/render settle.
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass
            else:
                try:
                    page.wait_for_function(
                        '() => document.querySelector(\'[fs-list-instance="main"]\') '
                        '&& document.querySelector(\'[aria-label^="Page "]\')',
                        timeout=10000,
                    )
                except Exception:
                    pass
                load_state = page.evaluate(
                    """() => {
                        const list = document.querySelector('[fs-list-element="list"][fs-list-instance="main"]');
                        const container = list?.closest('.w-dyn-list') || list?.parentElement;
                        const count = list?.children.length || 0;
                        const text = container?.querySelector('.w-page-count')?.textContent || '';
                        const match = text.match(/\\/\\s*(\\d+)/);
                        return {count, pages: match ? Number(match[1]) : 1};
                    }"""
                )
                try:
                    initial_items = int(load_state.get("count", 0))
                    total_pages = int(load_state.get("pages", 0))
                except (AttributeError, TypeError, ValueError) as exc:
                    raise _BrowserFetchError(
                        "invalid Webflow pagination state",
                        requests=state["requests"], bytes_used=state["bytes"],
                        redirects=state["redirects"],
                    ) from exc
                if total_pages > 1:
                    try:
                        page.wait_for_function(
                            """({selector, initial}) => {
                                const list = document.querySelector(selector);
                                if (!list) return false;
                                const count = list.children.length;
                                const now = performance.now();
                                if (list.dataset.smapLastCount !== String(count)) {
                                    list.dataset.smapLastCount = String(count);
                                    list.dataset.smapCountChangedAt = String(now);
                                    return false;
                                }
                                return count > initial
                                    && now - Number(list.dataset.smapCountChangedAt || now) >= 10000;
                            }""",
                            arg={"selector": '[fs-list-element="list"][fs-list-instance="main"]',
                                 "initial": initial_items},
                            timeout=30000,
                            polling=250,
                        )
                    except Exception as exc:
                        raise _BrowserFetchError(
                            "Webflow paginated list did not finish loading",
                            requests=state["requests"], bytes_used=state["bytes"],
                            redirects=state["redirects"],
                        ) from exc
            rendered = page.content()
            final_url = _url(getattr(page, "url", url))
            net_security.assert_safe_url(final_url)
            status = getattr(response, "status", 200) if response is not None else 200
    except Exception as exc:
        if isinstance(exc, _BrowserFetchError):
            raise
        raise _BrowserFetchError(
            str(exc), requests=state["requests"], bytes_used=state["bytes"],
            redirects=state["redirects"],
        ) from exc
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass

    if state["requests"] == 0:
        state["requests"] = 1
    rendered_body = rendered.encode("utf-8") if isinstance(rendered, str) else bytes(rendered)
    bytes_used = state["bytes"] + max(state["document_bytes"], len(rendered_body))
    if state["error"] is not None:
        raise _BrowserFetchError(
            str(state["error"]), requests=state["requests"], bytes_used=bytes_used,
            redirects=state["redirects"],
        )
    if bytes_used > limits.max_bytes or state["requests"] > limits.max_requests \
            or state["redirects"] > limits.max_redirects:
        raise _BrowserFetchError(
            "browser budget exhausted", requests=state["requests"], bytes_used=bytes_used,
            redirects=state["redirects"],
        )
    return {"status": status, "body": rendered_body, "url": final_url,
            "requests": state["requests"], "bytes_used": bytes_used,
            "redirects": state["redirects"]}


def crawl_portfolio(start_url: str, *, fetch: Callable | None = None,
                    limits: CrawlLimits | None = None,
                    discover_paths: bool = True) -> CrawlResult:
    """Fetch bounded same-site portfolio pages, closed on malformed input/errors.

    A fetcher receives ``(url, limits)`` and returns a mapping with status/body/url;
    it is the seam used by offline tests. The default fetcher only starts a browser
    for an explicit Webflow pagination marker; ordinary SSR pages stay HTTP-only.
    """
    limits = limits or CrawlLimits()
    if min(limits.max_pages, limits.max_depth, limits.max_bytes,
           limits.max_redirects, limits.max_requests, limits.max_seconds) < 0:
        raise ValueError("crawl limits must be non-negative")
    try:
        # The operator chose start_url deliberately when building the scope file (it
        # may legitimately be the site root, e.g. a homepage that lists the whole
        # portfolio). Only auto-discovered/enqueued links are gated by _candidate();
        # the trusted root still needs a well-formed, non-traversal path.
        root = _url(start_url)
        if not _safe_path(root):
            raise ValueError("unsafe portfolio path")
        net_security.validate_outbound_url(root)
    except Exception as exc:
        return CrawlResult(errors=[{"url": start_url, "error": type(exc).__name__}])
    fetch = fetch or _default_fetch
    queue = deque()
    facet_pages = 0
    facet_seen = set()
    scheduled = set()

    def enqueue(url: str, depth: int) -> None:
        if len(scheduled) >= limits.max_pages or url in scheduled:
            return
        scheduled.add(url)
        queue.append((url, depth))

    enqueue(root, 0)
    if discover_paths:
        for path in sorted(PORTFOLIO_PATHS):
            candidate = _url(urljoin(root, "/" + path + "/"))
            if _same_site(candidate, root):
                enqueue(candidate, 1)
    result = CrawlResult()
    fetches = 0
    total_bytes = 0
    deadline = time.monotonic() + limits.max_seconds if limits.max_seconds else None
    while queue and fetches < limits.max_pages and result.requests_used < limits.max_requests:
        current, depth = queue.popleft()
        if deadline is not None and time.monotonic() >= deadline:
            result.errors.append({"url": current, "error": "TimeBudgetExhausted"})
            break
        current = _url(current)
        if depth > limits.max_depth or not _same_site(current, root):
            continue
        accounted = False
        try:
            net_security.validate_outbound_url(current)
            fetches += 1
            result.visited.append(current)
            remaining_bytes = limits.max_bytes - total_bytes
            remaining_requests = limits.max_requests - result.requests_used
            remaining_redirects = limits.max_redirects - result.redirects_used
            if remaining_bytes <= 0 or remaining_requests <= 0:
                break
            page_number = int(urlsplit(current).query.removeprefix("_facetwp_page=")) if facet_pages and current != root and urlsplit(current).query.startswith("_facetwp_page=") else 0
            raw = (_gaingels_fetch(page_number, replace(
                limits, max_bytes=remaining_bytes,
                max_seconds=max(0.001, deadline - time.monotonic()) if deadline else 0,
            )) if page_number else fetch(current, replace(
                limits, max_bytes=remaining_bytes, max_requests=remaining_requests,
                max_redirects=remaining_redirects,
            )))
            if deadline is not None and time.monotonic() >= deadline:
                raise _BrowserFetchError("crawl time budget exhausted", requests=raw.get("requests", 1),
                                         bytes_used=raw.get("bytes_used", 0))
            requested = raw.get("requests", 1)
            redirects = raw.get("redirects", 0)
            if (isinstance(requested, bool) or not isinstance(requested, int) or requested < 0
                    or isinstance(redirects, bool) or not isinstance(redirects, int) or redirects < 0):
                raise ValueError("invalid fetch budget metadata")
            if requested > remaining_requests or redirects > remaining_redirects:
                result.requests_used += min(requested, remaining_requests)
                result.redirects_used += min(redirects, remaining_redirects)
                result.errors.append({"url": current, "error": "ValueError"})
                break
            result.requests_used += requested
            result.redirects_used += redirects
            accounted = True
            status = int(raw.get("status", 0))
            body = raw.get("body", b"")
            if isinstance(body, str):
                body = body.encode("utf-8")
            if not isinstance(body, (bytes, bytearray)):
                raise ValueError("portfolio page exceeds byte limit")
            consumed = raw.get("bytes_used", len(body))
            if isinstance(consumed, bool) or not isinstance(consumed, int) or consumed < 0:
                raise ValueError("invalid fetch byte metadata")
            if consumed > remaining_bytes:
                result.bytes_used += remaining_bytes
                total_bytes += remaining_bytes
                result.errors.append({"url": current, "error": "ValueError"})
                break
            total_bytes += consumed
            result.bytes_used += consumed
            # Account for the response before validating its effective URL. A
            # rejected redirect is still a network response and must consume
            # the run-wide budget just like an accepted page or HTTP error.
            final = _url(raw.get("url") or current)
            if not _same_site(final, root):
                raise ValueError("redirect outside portfolio domain")
            # The trusted root is exempt from the candidate-path check on its own
            # direct (non-redirected) response; any redirect away from it, or any
            # other page, must still land on a recognized portfolio path.
            # Same-site is checked above, so path+query equality also exempts the root's
            # own bare<->www canonical redirect (plugandplaytechcenter.com -> www.).
            if urlsplit(final)[2:4] != urlsplit(root)[2:4] and not _candidate(final):
                raise ValueError("redirect outside portfolio path")
            if status in _REDIRECT_CODES:
                location = raw.get("location")
                if location and depth < limits.max_depth:
                    target = _url(urljoin(final, location))
                    if _same_site(target, root) and _candidate(target):
                        enqueue(target, depth + 1)
                continue
            if status != 200:
                failure = {"url": current, "status": status}
                if raw.get("error"):
                    failure["error"] = str(raw["error"])[:256]
                result.errors.append(failure)
                continue
            if facet_pages or current == root:
                cards = tuple(re.findall(rb'\bdata-company\s*=\s*[\'\"](.*?)[\'\"]', bytes(body), re.S | re.I))
                if current != root and (not cards or cards in facet_seen):
                    result.errors.append({"url": current, "error": "FacetWP repeated or empty page"})
                    continue
                if cards:
                    facet_seen.add(cards)
            result.pages.append({"url": final, "body": bytes(body), "depth": depth})
            if current == root:
                facet_pages = _gaingels_pages(bytes(body), root)
                if (urlsplit(root).hostname or "").removeprefix("www.") == "gaingels.com" and not facet_pages:
                    result.errors.append({"url": root, "error": "FacetWP contract missing"})
                if facet_pages > 1:
                    for number in range(2, min(facet_pages, limits.max_pages) + 1):
                        enqueue(root + ("&" if urlsplit(root).query else "?") + f"_facetwp_page={number}", 1)
                    if facet_pages > limits.max_pages:
                        result.errors.append({"url": root, "error": "BudgetExhausted", "remaining_pages": facet_pages - limits.max_pages})
            if depth < limits.max_depth:
                from .parse import page_links
                for link in page_links(bytes(body), final):
                    if _same_site(link, root) and _candidate(link):
                        enqueue(link, depth + 1)
        except Exception as exc:
            if not accounted:
                requested = getattr(exc, "requests", 1)
                consumed = getattr(exc, "bytes_used", getattr(exc, "bytes_consumed", 0))
                redirects = getattr(exc, "redirects", 0)
                if isinstance(requested, int) and not isinstance(requested, bool) and requested >= 0:
                    result.requests_used += min(requested, max(0, limits.max_requests - result.requests_used))
                if isinstance(consumed, int) and not isinstance(consumed, bool) and consumed >= 0:
                    charged = min(consumed, max(0, limits.max_bytes - total_bytes))
                    total_bytes += charged
                    result.bytes_used += charged
                if isinstance(redirects, int) and not isinstance(redirects, bool) and redirects >= 0:
                    result.redirects_used += min(redirects, max(0, limits.max_redirects - result.redirects_used))
            result.errors.append({"url": current, "error": type(exc).__name__})
    if facet_pages and len(result.pages) < facet_pages and not result.errors:
        result.errors.append({"url": root, "error": "BudgetExhausted",
                              "remaining_pages": facet_pages - len(result.pages)})
    return result

# explicit alias for callers that prefer the noun
crawl = crawl_portfolio
