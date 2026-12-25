# pip install fastapi uvicorn supabase python-dotenv
# python graph_app.py  →  open http://localhost:8000
#
# The entry point: builds the app, registers the middleware and includes the routes, all of which live in web/.
# The few web/ names re-exported below are the ones tests still reach as `graph_app.<name>`.

import os
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
import review as manual_review  # noqa: F401  (tests patch graph_app.manual_review)

load_dotenv()

from web.background import (  # noqa: F401
    _ingestion_worker,
    _funding_worker,
    _settle_queued_counterparties,
    _lifespan,
)
from web.middleware import (  # noqa: F401
    _is_allowlisted,
    _is_owner_only,
    auth_gate,
    asset_security_headers,
    SelectiveGZipMiddleware,
)
from web.templates.graph import (  # noqa: F401
    GRAPH_HTML_TEMPLATE,
    GLOBAL_GRAPH_HTML,
)
from web.routes.accounts import (  # noqa: F401
    _LOGIN_IP_RATE_LIMITER,
    _LOGIN_EMAIL_IP_FAILURE_LIMITER,
)
from web.routes import accounts as _accounts_routes, api as _api_routes, funding as _funding_routes
from web.routes import edit as _edit_routes, pages as _pages_routes, review as _review_routes
from web.routes import brand_files as _brand_files_routes

app = FastAPI(lifespan=_lifespan)
os.makedirs("assets/logos", exist_ok=True)  # fresh clone: git doesn't track empty dirs
app.mount("/assets", StaticFiles(directory="assets"), name="assets")

# Middleware (web/middleware.py). Registration order matters: each one registered wraps the ones before it.
app.middleware("http")(auth_gate)

# Server-side sessions (spec-public-demo-auth.md): a signed httponly cookie,
# no new session table -- the cookie itself carries {id, email, is_owner}.
# Registered AFTER auth_gate: Starlette's add_middleware()/@app.middleware("http")
# both insert at the front of the middleware stack, so whichever is registered
# LAST ends up OUTERMOST (runs first). SessionMiddleware must run before
# auth_gate reads request.session, so it must be added after auth_gate is
# registered above -- registering it earlier (as originally written) put
# auth_gate outside SessionMiddleware and crashed every request with
# "SessionMiddleware must be installed to access request.session".
#
# Fails fast at import time on a blank secret (step-04 review) -- unlike
# OWNER_EMAIL, an empty SESSION_SECRET_KEY isn't a "closed" state,
# it's a weak, guessable signing key silently accepted by itsdangerous, so
# this must refuse to start rather than degrade quietly.
_session_secret = os.environ["SESSION_SECRET_KEY"]
if not _session_secret.strip():
    raise RuntimeError("SESSION_SECRET_KEY must not be blank.")
# SESSION_COOKIE_HTTPS_ONLY defaults to false because no TLS-terminated host
# is chosen yet (Verification is run over http://localhost) -- flip it to
# "true" once the demo is deployed behind HTTPS. max_age is shortened from
# Starlette's 14-day default to 7 days, more appropriate for a time-boxed demo.
app.add_middleware(
    SessionMiddleware,
    secret_key=_session_secret,
    https_only=os.environ.get("SESSION_COOKIE_HTTPS_ONLY", "false").strip().lower() == "true",
    max_age=7 * 24 * 60 * 60,
)

app.middleware("http")(asset_security_headers)
app.add_middleware(SelectiveGZipMiddleware)

# Routes, in the order they were declared when they all lived here: FastAPI matches in that order (e.g.
# /api/funding/acquired before /api/funding/{domain}).
app.include_router(_brand_files_routes.router)
app.include_router(_api_routes.router)
app.include_router(_accounts_routes.router)
app.include_router(_pages_routes.router)
app.include_router(_review_routes.router)
app.include_router(_funding_routes.router)
app.include_router(_edit_routes.router)
app.include_router(_pages_routes.startup_router)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
