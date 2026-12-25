"""Reading an article that plain HTTP cannot: a Google News relay link, or a page behind a Cloudflare challenge.

FinSMEs (finsmes.com) answers every request from this VPS with Cloudflare's "Just a moment" interstitial, so the
watch polls it through Google News RSS (news.is_relay_feed) and every FinSMEs news_items.url is a
news.google.com/rss/articles/... redirect. That redirect is JavaScript, and the publisher's page needs a real browser
to clear the challenge: a headless Chromium does both (2026-10-09: 6/6 then 8/8 FinSMEs articles resolved and read).

Two consumers, one machinery:
  * site_finder.py reads an article for its LINKS (the company's own site);
  * news_facts.py reads it for its TEXT (the round, through the funding pipeline's extraction).

PageReader is the fetcher both use for a whole pass: plain HTTP first for the media that answer it (Tech.eu,
TechCrunch, Maddyness), the browser for a relay link or a page that answered with a challenge. The browser is
launched on first need only -- at most once per pass -- and closed by close() / the `with` block, whatever happens.
ChromiumReader is that browser: a fresh context per page, Google's SOCS consent cookie, the SSRF guard on every
request the page makes and on the URL it ends up at.

Moved here from site_finder.py (aed6e99) unchanged in behaviour; site_finder re-exports every name it had.
"""
import builtins
import os
import time
from urllib.parse import urlsplit

import net_security

_MAX_PAGE_BYTES = 4 * 1024 * 1024

_CHALLENGE_MARKS = (b"Just a moment", b"challenge-platform", b"cf-chl", b"cf_chl")


def is_challenge(status, body: bytes | str | None) -> bool:
    """A Cloudflare "Just a moment" interstitial: a JS challenge a real browser clears by itself and plain HTTP
    never will (finsmes.com from this VPS, 2026-10-09: the feed, the articles, wp-json, everything)."""
    if status not in (403, 503) or not body:
        return False
    raw = body.encode("utf-8", "replace") if isinstance(body, str) else body
    return any(mark in raw[:200_000] for mark in _CHALLENGE_MARKS)


def host_of(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower().removeprefix("www.")


def is_relay_url(url: str | None) -> bool:
    """news.is_relay_url, imported lazily: news.py pulls in the feed machinery, which a reader has no use for."""
    from news import is_relay_url as relay
    return relay(url)


# ------------------------------------------------------------------ the browser

# Google's consent cookie: without it a news.google.com article link lands on consent.google.com instead of
# redirecting to the publisher. The value encodes the date consent was given; if Google ever stops honouring it,
# relay articles come back as ERR:relay_unresolved and SITE_FINDER_GOOGLE_SOCS takes a fresh one (the variable keeps
# its first consumer's name: it is already set where it is set).
_GOOGLE_SOCS = "CAESEwgDEgk0ODE3Nzk3MjQaAmVuIAEaBgiA_LyaBg"
_BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/128.0 Safari/537.36")
_GOTO_TIMEOUT_MS = 30_000
_RESOLVE_TIMEOUT_S = 15       # the Google News redirect is JS: 2-5 s measured
_CHALLENGE_TIMEOUT_S = 15     # a Cloudflare interstitial clears in a few seconds when it clears at all
_RENDER_WAIT_MS = 3_500       # the article body after the publisher's URL is reached
# Between two browser reads. One context reused for successive finsmes.com pages got 403s after the first;
# a fresh context per article with this pause went 6/6 (2026-10-09).
BROWSER_PAUSE_S = 5
# Ceiling on one pass's browser work, launch included: past it, what is left is read next pass.
BROWSER_BUDGET_S = 360
# Where the article's own body sits, first match wins -- the exact-anchor rule reads its links there only, so a
# sidebar or a related-posts block cannot vote. .td-post-content is FinSMEs's (the Newspaper theme's).
_BODY_SELECTORS = (".td-post-content", "article .entry-content", "article", "main")

# The statuses that say "this PASS could not read it", not "this article cannot be read": the browser time of the
# pass ran out, Chromium is unavailable, or bootstrap/read timed out. A caller keeps such an article queued for the
# next pass.
PASS_LEVEL_FAILURES = ("ERR:browser_budget", "ERR:no_browser", "ERR:browser_timeout", "ERR:browser:TimeoutError")


def _hold_websocket(websocket) -> None:
    """WebSocket guard: never connect the page's socket to its server.

    Not calling ``connect_to_server()`` leaves the socket mocked inside Playwright, so nothing leaves the
    browser. The handler must not call ``websocket.close()``: with the sync API that call blocks on the very
    event loop dispatching the handler and deadlocks the whole read (truckparkingclub.com press fallback hung on
    its first Google News article until the 180 s ingest deadline killed it as ERR:browser_timeout)."""
    return None


def is_browser_timeout_error(error: BaseException) -> bool:
    """Recognize built-in and both Playwright API timeout classes without masking other browser errors."""
    if isinstance(error, builtins.TimeoutError):
        return True
    error_type = type(error)
    return error_type.__name__ == "TimeoutError" and error_type.__module__.startswith("playwright.")


def is_pass_level_failure(status) -> bool:
    return isinstance(status, str) and status.startswith(PASS_LEVEL_FAILURES)


class ChromiumReader:
    """One headless Chromium for one pass, a fresh context per page. Synchronous on purpose: process_pending runs
    off the event loop (asyncio.to_thread), where sync_playwright is the right API and the async one would need a
    loop of its own.

    Every request the page makes goes through the same guard as main._scrape_playwright's: an http(s) request
    whose host fails net_security.assert_safe_url is aborted, so neither the relay's redirect nor the publisher's
    page can point the browser at an internal address. Images, media and fonts are not fetched at all.
    """

    label = "relay reader"    # the log prefix; a consumer names itself

    def __init__(self, label: str | None = None):
        from playwright.sync_api import sync_playwright
        if label:
            self.label = label
        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.launch(
                headless=True, args=["--disable-blink-features=AutomationControlled"])
        except Exception:
            self._pw.stop()
            raise

    def _guard(self, route):
        request = route.request
        if request.resource_type in ("image", "media", "font"):
            return route.abort()
        url = request.url
        scheme = urlsplit(url).scheme.lower()
        if scheme in ("data", "blob", "about"):
            return route.continue_()
        if scheme not in ("http", "https"):
            return route.abort()
        try:
            net_security.assert_safe_url(url)
            safe = True
        except net_security.UnsafeURLError:
            safe = False
            print(f"[{self.label}] browser: blocked unsafe request {url}", flush=True)
        return route.continue_() if safe else route.abort()

    def read(self, url: str) -> dict:
        """-> {"status", "html", "final_url", "body_html"}. `final_url` is where the browser ended up -- the
        publisher's article for a Google News link -- and is what the page's links are resolved against and the
        publisher is recognised by."""
        context = self._browser.new_context(user_agent=_BROWSER_UA, locale="en-US",
                                            viewport={"width": 1280, "height": 900},
                                            service_workers="block")
        try:
            context.add_cookies([{"name": "SOCS", "value": os.environ.get("SITE_FINDER_GOOGLE_SOCS") or _GOOGLE_SOCS,
                                  "domain": ".google.com", "path": "/"}])
            context.route("**/*", self._guard)
            route_web_socket = getattr(context, "route_web_socket", None)
            if not callable(route_web_socket):
                return {"status": "ERR:no_browser:websocket_guard", "html": ""}
            route_web_socket("**/*", _hold_websocket)
            page = context.new_page()
            page.set_default_timeout(_GOTO_TIMEOUT_MS)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS)
            except Exception as e:
                # a redirect aborted by the guard, or the relay navigating away mid-load: where it landed decides
                if "ERR_ABORTED" not in str(e) and "interrupted" not in str(e):
                    return {"status": f"ERR:browser:{type(e).__name__}", "html": ""}
            if is_relay_url(url):
                deadline = time.monotonic() + _RESOLVE_TIMEOUT_S
                while _on_google(page.url) and time.monotonic() < deadline:
                    page.wait_for_timeout(250)
                if _on_google(page.url):
                    return {"status": "ERR:relay_unresolved", "html": "", "final_url": page.url}
            deadline = time.monotonic() + _CHALLENGE_TIMEOUT_S
            while _challenged(page) and time.monotonic() < deadline:
                page.wait_for_timeout(500)
            final_url = page.url
            try:
                net_security.assert_safe_url(final_url)
            except net_security.UnsafeURLError as e:
                return {"status": f"ERR:unsafe_url:{e}", "html": "", "final_url": final_url}
            try:
                page.wait_for_load_state("domcontentloaded", timeout=_GOTO_TIMEOUT_MS)
            except Exception:
                pass
            page.wait_for_timeout(_RENDER_WAIT_MS)
            final_url = page.url
            try:
                net_security.assert_safe_url(final_url)
            except net_security.UnsafeURLError as e:
                return {"status": f"ERR:unsafe_url:{e}", "html": "", "final_url": final_url}
            if _challenged(page):
                return {"status": "ERR:challenge", "html": "", "final_url": final_url}
            html = page.content()[:_MAX_PAGE_BYTES]
            body_html = page.evaluate(
                "(sels) => { for (const s of sels) { const e = document.querySelector(s); "
                "if (e) return e.outerHTML; } return ''; }", list(_BODY_SELECTORS)) or ""
            return {"status": 200, "html": html, "final_url": final_url, "body_html": body_html[:_MAX_PAGE_BYTES]}
        finally:
            try:
                context.close()
            except Exception:
                pass

    def close(self):
        for step in (self._browser.close, self._pw.stop):
            try:
                step()
            except Exception:
                pass


def _on_google(url: str) -> bool:
    host = host_of(url)
    return host == "google.com" or host.endswith(".google.com")


def _challenged(page) -> bool:
    try:
        return "just a moment" in (page.title() or "").lower()
    except Exception:
        return False


class PageReader:
    """How one pass reads articles: `plain` (an HTTP fetch -> {"status", "html"[, "challenge"]}) for the media
    that answer it, and the browser for what plain HTTP cannot read: a Google News relay link, or a page whose
    plain answer carried `challenge` (is_challenge). The browser is launched on first need only, once per pass, and
    closed by close() (use it as a context manager); its total time is bounded by `budget_s`, past which a page
    that needs it is reported as ERR:browser_budget and simply read on a later pass.

    `plain`, `browser_factory`, `sleep` and `clock` are injected so the tests run with no network and no browser.
    """

    def __init__(self, plain, browser_factory=ChromiumReader, pause_s=BROWSER_PAUSE_S,
                 budget_s=BROWSER_BUDGET_S, sleep=time.sleep, clock=time.monotonic, label="relay reader"):
        self.plain = plain
        self._factory = browser_factory
        self._browser = None
        self._broken = None
        self._pause_s, self._budget_s = pause_s, budget_s
        self._sleep, self._clock = sleep, clock
        self._started = None
        self._last_read = None
        self.browser_reads = 0
        self.label = label

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self._browser is not None:
            self._browser.close()
            self._browser = None

    def __call__(self, url: str) -> dict:
        return self.fetch(url)

    def fetch(self, url: str) -> dict:
        if is_relay_url(url):
            return self._through_browser(url)
        page = self.plain(url)
        if page.get("challenge"):
            browsed = self._through_browser(url)
            return browsed if (
                browsed["status"] == 200
                or is_pass_level_failure(browsed["status"])
                or (isinstance(browsed["status"], str) and browsed["status"].startswith("ERR:unsafe_url:"))
            ) else page
        return page

    def _through_browser(self, url: str) -> dict:
        try:
            net_security.assert_safe_url(url)
        except net_security.UnsafeURLError as e:
            return {"status": f"ERR:unsafe_url:{e}", "html": ""}
        if self._broken:
            return {"status": self._broken, "html": ""}
        now = self._clock()
        if self._started is None:
            self._started = now
        elif now - self._started > self._budget_s:
            return {"status": "ERR:browser_budget", "html": ""}
        if self._browser is None:
            try:
                self._browser = self._factory()
            except Exception as e:
                if is_browser_timeout_error(e):
                    self._broken = "ERR:browser_timeout"
                    print(f"[{self.label}] browser bootstrap timed out: {e}", flush=True)
                    return {"status": self._broken, "html": ""}
                # no Chromium on this machine: say it once, then every relay article fails fast for this pass
                self._broken = f"ERR:no_browser:{type(e).__name__}"
                print(f"[{self.label}] browser unavailable: {type(e).__name__}: {e}", flush=True)
                return {"status": self._broken, "html": ""}
            if self._clock() - self._started > self._budget_s:
                return {"status": "ERR:browser_budget", "html": ""}
        if self._last_read is not None:
            wait = self._pause_s - (self._clock() - self._last_read)
            if wait > 0:
                self._sleep(wait)
                if self._clock() - self._started > self._budget_s:
                    return {"status": "ERR:browser_budget", "html": ""}
        page = None
        read_error = None
        try:
            page = self._browser.read(url)
        except Exception as e:
            read_error = e
        finally:
            self.browser_reads += 1
            self._last_read = self._clock()
        if self._clock() - self._started > self._budget_s:
            return {"status": "ERR:browser_budget", "html": ""}
        if read_error is not None and is_browser_timeout_error(read_error):
            return {"status": "ERR:browser_timeout", "html": ""}
        if read_error is not None:
            return {"status": f"ERR:browser:{type(read_error).__name__}", "html": ""}
        assert page is not None
        final_url = page.get("final_url")
        if final_url:
            try:
                net_security.assert_safe_url(final_url)
            except net_security.UnsafeURLError as e:
                return {"status": f"ERR:unsafe_url:{e}", "html": "", "final_url": final_url}
        return page