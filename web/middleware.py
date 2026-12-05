"""The app's middleware: the auth gate (with its allowlist and owner-only lists), the /assets/ security headers,
and the selective gzip. graph_app.py registers them, in that order -- the order is what makes them nest right."""
import hashlib
import hmac
import os
import re

from fastapi import Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, RedirectResponse

import auth


# Auth-gating allowlist: exact-path or prefix match only (not regex), to keep
# it auditable at a glance (Design Notes). Everything not listed here requires
# a valid session. /invite/{token} is the only way to reach the signup form
# (there is no public /signup page any more); /reset/{token} is the password
# reset form, reached from a link the owner generates.
_ALLOWLIST_EXACT = {"/login", "/api/login", "/api/signup", "/api/reset-password"}
_ALLOWLIST_PREFIXES = ("/assets/",)
# Root icon files browsers fetch on their own (web/routes/brand_files.py): public, never redirected to /login.
_PUBLIC_FILES = {"/favicon.ico", "/apple-touch-icon.png", "/apple-touch-icon-precomposed.png"}
_AUTH_FORM_PREFIXES = ("/invite/", "/reset/")


def _is_auth_form(path: str) -> bool:
    return path in _ALLOWLIST_EXACT or path.startswith(_AUTH_FORM_PREFIXES)


def _is_allowlisted(path: str) -> bool:
    return _is_auth_form(path) or path in _PUBLIC_FILES or any(path.startswith(p) for p in _ALLOWLIST_PREFIXES)


# "/api/news" is owner-only for the beta (Julien, 2026-10-05): the daily news section ships behind the owner
# account until he has judged it, so merging the branch does not put it in front of every member at once. The
# "/api/news/" PREFIX below covers the hide action and was already restricted.
# /api/investors (2026-10-10): Julien's manual investor-enrichment form -- adding/editing an investor by hand
# is owner-only. Investor pages and their read API are member-visible; only the admin write surface stays restricted.
# /admin/investors/ (prefix, 2026-10-10): any admin investor sub-page -- "/admin/investors" above is EXACT, so it would not cover them.
_OWNER_ONLY_EXACT = ("/graph", "/api/graph/all", "/admin", "/api/dashboard", "/invites", "/api/invites", "/api/users",
                     "/review", "/admin/investors",
                     # the funding panel's two WRITES (also re-checked by edit_mode.require_edit in the route)
                     "/api/funding/acquisition/reject", "/api/funding/news/reject",
                     "/api/funding/round/retract", "/api/funding/round/restore")
# /api/funding/ joins the list for the beta (2026-10-05): the panel's markup still ships to every member, but
# with the data behind the owner account it paints empty for them -- pfPaint(el, null) clears the section, no node
# gets the acquired marker and the graph legend stays hidden. One wasted request per node click is the only cost,
# and it buys not having to render two versions of both graph templates.
# 2026-10-10: Julien opens the news strip (/api/news) and the funding panel (levées, acquisitions, dernières news:
# GET /api/funding/{domain} + /api/funding/acquired) to every member. Only their writes stay owner-only: the
# "/api/news/" prefix (hide) and the two /api/funding/*/reject paths in _OWNER_ONLY_EXACT.
# /api/me/ and /api/startups/ (2026-10-09): the owner's edit mode switch and field edits (web/routes/edit.py).
_OWNER_ONLY_PREFIXES = ("/api/invites/", "/api/users/", "/api/news/", "/api/review/", "/api/me/",
                        "/api/startups/", "/api/investors", "/admin/investors/", "/api/dashboard/")


def _is_owner_only(path: str) -> bool:
    # alias-context rechecks ownership in its handler; keep the assembled legacy
    # route contract stable while the endpoint remains owner-only.
    if path == "/api/investors/alias-context":
        return False
    return path in _OWNER_ONLY_EXACT or any(path.startswith(p) for p in _OWNER_ONLY_PREFIXES)


# Scheduled Hermes agent: a bearer token stands in for an owner session on these (method, exact path) pairs only --
# the ingestion retry, and reading /review plus its Ajouter / Ignorer / × (Julien: never "✕ faux", i.e. NOT
# /api/review/acquisitions/reject, nor the C'est elle / Homonyme answers). Anywhere else the bearer is ignored.
_AGENT_ROUTES = tuple((method, re.compile(path)) for method, path in (
    ("POST", r"/api/ingestion-queue/[0-9]+/retry"),
    ("GET", r"/review"),
    ("POST", r"/api/ingest"),                          # Ajouter (paid; daily cap in web/routes/api.py)
    ("POST", r"/api/portfolio/batch"),                 # nightly bounded portfolio crawl
    ("POST", r"/api/review/site/[^/]+"),               # Ajouter's follow-ups
    ("POST", r"/api/review/queued-counterparty"),
    ("POST", r"/api/review/news/[0-9]+/dismiss"),      # Ignorer on news sans startup (+ Ajouter's follow-up)
    ("POST", r"/api/review/proto-news/dismiss"),       # Ignorer on unlinked funding news
    ("POST", r"/api/review/company/[^/]+/dismiss"),    # ×
))
_AGENT_USER = {"id": None, "email": None, "is_owner": True, "agent": True}


def _is_agent_request(request: Request) -> bool:
    """True if this is an _AGENT_ROUTES request carrying a bearer whose sha256 matches SMAP_AGENT_RETRY_TOKEN_SHA256.
    Unset/malformed hash = feature off (fails closed)."""
    expected = os.environ.get("SMAP_AGENT_RETRY_TOKEN_SHA256", "").strip().lower()
    path = request.url.path
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or not any(
            request.method == method and rx.fullmatch(path) for method, rx in _AGENT_ROUTES):
        return False
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return False
    return hmac.compare_digest(hashlib.sha256(token.strip().encode()).hexdigest(), expected)


async def auth_gate(request: Request, call_next):
    """Single choke point for auth (spec-public-demo-auth.md) instead of
    per-route Depends, to keep the diff small across the app's 12 pre-existing
    routes. Order of checks: allowlist -> session presence -> owner-only
    /graph, /api/graph/all block. /api/graph/{domain} (per-startup neighborhood,
    used by /startup/{domain}) is deliberately NOT blocked here -- the PRD marks
    /startup/{domain} as eligible for public/beta opening, unlike the full graph.

    request.state.user is set here (to the session's user dict, or None) so
    index()/startup_page() can read it synchronously afterwards to decide
    whether to render the Graph nav link, without a second DB round-trip --
    by the time either handler runs, a None user has already been redirected
    away by this middleware, so in practice they only ever see a real user.
    """
    path = request.url.path
    if _is_allowlisted(path):
        # The "already logged in" redirect below only makes sense for the
        # auth-FORM routes (_ALLOWLIST_EXACT, /invite/*) -- an already-logged-in
        # caller hitting /login or an invite link would otherwise silently spawn a second
        # account or clobber their own session, since these paths never reach
        # the checks below (step-04 review). It must NOT apply to the
        # _ALLOWLIST_PREFIXES bucket (/assets/*): those are static files that
        # have to be served unconditionally regardless of session state, or
        # every logged-in request for a startup's favicon gets redirected to
        # "/" (HTML) instead of the image, breaking every icon whose browser
        # cache doesn't already have a copy from an earlier session.
        if _is_auth_form(path):
            user = auth.get_current_user(request)
            if user is not None:
                if path.startswith("/api/"):
                    return JSONResponse({"detail": "Déjà connecté."}, status_code=400)
                return RedirectResponse(url="/", status_code=303)
        return await call_next(request)

    user = auth.get_current_user(request)
    if user is None and _is_agent_request(request):
        print(f"[agent] {request.method} {path}", flush=True)
        user = dict(_AGENT_USER)
    request.state.user = user

    if user is None:
        if path.startswith("/api/"):
            return JSONResponse({"detail": "Authentification requise."}, status_code=401)
        return RedirectResponse(url="/login", status_code=303)

    if not user.get("is_owner") and _is_owner_only(path):
        return JSONResponse({"detail": "Accès réservé."}, status_code=403)

    return await call_next(request)


async def asset_security_headers(request: Request, call_next):
    """Every response under /assets/ -- 200s, 304s, 404s, and even a
    hypothetical redirect/401 that some future change to auth_gate's
    allowlist logic might produce for this prefix -- gets nosniff and a
    strict per-file CSP, so a saved file (a favicon/logo this app downloaded
    from an arbitrary third-party site) can never execute in this app's own
    origin no matter how it's reached:
      - X-Content-Type-Options: nosniff stops the browser from ignoring our
        asserted Content-Type based on sniffing the file's actual bytes --
        StaticFiles derives Content-Type from the file extension, which is
        itself app-controlled (main.py's _classify_downloaded_image), but a
        browser's own content-sniffing heuristic is a second, independent
        thing this closes off.
      - Content-Security-Policy: sandbox; default-src 'none' treats a direct
        navigation to (or <iframe>/<object> embed of) one of these files as
        coming from a unique, script-disabled origin with no ability to load
        further resources. This does NOT affect an <img> reference to the
        same URL from a normal page -- <img> never executes an SVG's
        embedded script or evaluates its own CSP as a document in the first
        place, so every existing flaticon_url/logo_url <img> usage keeps
        working exactly as before.

    Registered LAST (after auth_gate and SessionMiddleware above), so it's
    the OUTERMOST middleware -- Starlette's add_middleware()/
    @app.middleware("http") both insert at the front of the stack, meaning
    whichever is registered last wraps every other layer (same rule the
    SessionMiddleware comment above documents). This matters here
    specifically: /assets/ is allowlisted in auth_gate today and always
    falls through to StaticFiles, but if that allowlist were ever
    registered BEFORE auth_gate, a redirect/401 auth_gate might someday
    produce for an /assets/ path (e.g. a future bug in the allowlist check)
    would bypass it entirely, since an inner middleware never runs unless
    the outer one calls call_next(). Being outermost means every response
    for this prefix passes through here regardless of what any inner layer
    -- auth_gate, StaticFiles' own 404/405 HTTPExceptions, anything -- does
    with the request.
    """
    response = await call_next(request)
    # Global hardening headers (every response, not just /assets/): this middleware is already
    # registered outermost (see docstring above), so it's the one place that sees every response
    # regardless of path. X-Frame-Options stops this app (real accounts, real passwords) from being
    # framed for clickjacking; Referrer-Policy keeps the full URL (which can carry a path with a
    # startup/investor slug) from leaking to a third-party Referer header on an outbound link.
    # Strict-Transport-Security only makes sense once a request has actually arrived over HTTPS --
    # sending it over a plain-HTTP dev request would be a lie the browser might still cache -- so it's
    # gated on the same SESSION_COOKIE_HTTPS_ONLY flag that already marks "we're behind TLS now".
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if os.environ.get("SESSION_COOKIE_HTTPS_ONLY", "false").strip().lower() == "true":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if request.url.path.startswith("/assets/"):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
        # Freshness (2026-10-05): StaticFiles sends an ETag and a Last-Modified but no
        # lifetime at all, so a browser that already holds every one of these files still
        # pays a revalidation round-trip for each of them on each page view -- a 304, but a
        # round-trip, and a page of search results asks for ten logos at once. A font never
        # changes under its name, so it gets a year; a logo can be replaced by a re-scrape
        # under the same name, so it gets ten minutes, which is still enough to collapse
        # that burst. Only on a served file: caching a 404 would keep a logo that has since
        # been scraped looking broken for the whole window.
        if response.status_code in (200, 304):
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable"
                if request.url.path.startswith("/assets/fonts/")
                else "public, max-age=600"
            )
    return response


class SelectiveGZipMiddleware:
    """gzip for everything but /assets/ (2026-10-05). Every page this app serves is one
    self-contained HTML document with its CSS and JS inline -- the home page is ~50 KB of
    it -- and none of that was compressed on the way out, which is the single cheapest
    thing to fix about how long the page takes to arrive (it goes down to roughly a fifth).

    /assets/ is excluded rather than handed to GZipMiddleware with the rest: it holds
    nothing but woff2 fonts and scraped logos (png/jpg/svg/ico), already-compressed formats
    where a second pass spends CPU per request to save nothing, and can even add bytes.

    Registered LAST, so it is the outermost layer and sees the finished response from every
    inner one -- including asset_security_headers' headers, which are set before this ever
    looks at the body.
    """

    def __init__(self, app):
        self._app = app
        self._gzip = GZipMiddleware(app, minimum_size=500)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not scope.get("path", "").startswith("/assets/"):
            await self._gzip(scope, receive, send)
        else:
            await self._app(scope, receive, send)
