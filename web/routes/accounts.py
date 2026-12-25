"""Accounts: signup, login, logout, password reset, onboarding, invites and users, and the auth pages."""
import html
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from postgrest.exceptions import APIError

from storage import get_users_by_ids, create_user, get_user_by_email, create_invite, get_invite_by_token, claim_invite, release_invite, set_invite_user, revoke_invite, list_invites, mark_user_onboarded, list_non_owner_users, get_user_by_id, update_user_password, create_password_reset, get_password_reset_by_token, claim_password_reset, release_password_reset
import auth
from rate_limit import SlidingWindowRateLimiter
from web.templates.auth import LOGIN_HTML, SIGNUP_HTML, INVALID_INVITE_HTML, RESET_HTML, INVALID_RESET_HTML

router = APIRouter()


# ── Auth ──────────────────────────────────────────────────────────────────────
# JSON request bodies (not query params, unlike /api/ingest's url: str) so
# passwords never land in a URL query string -- which uvicorn's access log,
# any reverse proxy, and browser history would otherwise capture, at odds
# with "passwords ... never logged" (spec Boundaries & Constraints).

class SignupRequest(BaseModel):
    email: str
    password: str = Field(min_length=8)
    invite: str


class LoginRequest(BaseModel):
    email: str
    password: str


def _looks_like_email(email: str) -> bool:
    """Cheap shape check, not full RFC validation -- deliberately avoids
    pulling in a new dependency (pydantic's EmailStr needs email-validator)
    for a demo signup form. Just enough to reject "not-an-email" (step-04
    review), which would otherwise be silently accepted and stored.
    """
    local, _, domain = email.partition("@")
    return bool(local) and "." in domain and not domain.startswith(".") and not domain.endswith(".")


@router.post("/api/signup", status_code=201)
def api_signup(body: SignupRequest, request: Request):
    """I/O matrix: valid invite -> 201 + session, invalid/used/expired/
    revoked invite -> 403, owner email -> 403 reserved (owner is seeded
    out-of-band by seed_owner.py, not created here -- step-04 review,
    iteration 1), duplicate email -> 409 (invite released for a retry).
    """
    email = auth.normalize_email(body.email)
    password = body.password
    if not email or not password.strip():
        raise HTTPException(status_code=400, detail="Email et mot de passe requis.")
    if not _looks_like_email(email):
        raise HTTPException(status_code=400, detail="Adresse email invalide.")
    if auth.is_owner_email(email):
        raise HTTPException(status_code=403, detail="Cette adresse est réservée.")

    try:
        password_hash = auth.hash_password(password)
    except ValueError:
        raise HTTPException(status_code=400, detail="Mot de passe invalide.")

    # Claim before insert: the conditional UPDATE is the race guard, so one
    # link can never create two accounts. Any failure below releases it.
    invite = claim_invite(body.invite.strip()) if body.invite.strip() else None
    if not invite:
        raise HTTPException(status_code=403, detail="Ce lien d'invitation n'est plus valide.")

    def _release():
        try:
            release_invite(invite["id"])
        except Exception as e:
            print(f"[auth] could not release invite {invite['id']}: {e!r}")

    try:
        user = create_user(email, password_hash, is_owner=False)
    except APIError as e:
        _release()
        if e.code == "23505":
            raise HTTPException(status_code=409, detail="Un compte existe déjà avec cet email.")
        print(f"[auth] signup insert failed for {email}: {e!r}")
        raise HTTPException(status_code=502, detail="Échec de l'inscription, réessayez.")
    except Exception as e:
        _release()
        print(f"[auth] signup insert failed for {email}: {e!r}")
        raise HTTPException(status_code=502, detail="Échec de l'inscription, réessayez.")

    if not user or not user.get("id"):
        _release()
        print(f"[auth] signup insert returned no row for {email}")
        raise HTTPException(status_code=502, detail="Échec de l'inscription, réessayez.")

    try:
        set_invite_user(invite["id"], user["id"])
    except Exception as e:
        # The account exists and the invite is already spent -- only the
        # "used by" attribution on /admin is missing. Not worth failing on.
        print(f"[auth] could not attribute invite {invite['id']} to user {user['id']}: {e!r}")

    request.session["user"] = {"id": user["id"], "email": email, "is_owner": False, "onboarded": False}
    return {"email": email, "is_owner": False}


# bcrypt hash of a fixed dummy password, computed once at import time so
# api_login can spend equivalent time on both branches below (step-04
# review) -- checking an unknown email against this instead of short-
# circuiting keeps "unknown email" and "known email, wrong password"
# roughly indistinguishable by response time.
_DUMMY_PASSWORD_HASH = auth.hash_password("not-a-real-password-timing-decoy")

# Login brute-force throttle: two independent, differently-scoped limits --
# neither alone is a full defense.
#
# _LOGIN_IP_RATE_LIMITER counts EVERY attempt (success or failure), keyed by
# request.client.host -- the TCP peer address Starlette/uvicorn records from
# the actual socket, never a client-supplied header (a forged
# X-Forwarded-For is never read anywhere in this file, so it cannot move
# which bucket an attacker is charged against). Catches a single attacker
# hammering many different email addresses from one place.
#
# _LOGIN_EMAIL_IP_FAILURE_LIMITER counts only FAILED attempts, keyed by
# (email, ip) together rather than email alone. Email-alone would let an
# attacker who merely knows a victim's address lock that victim out just by
# submitting wrong passwords for it (an availability attack that needs no
# real guessing at all); keying on the pair instead means that only repeated
# failures from the SAME source against that email are throttled, while a
# legitimate user's own correct logins never count against it at all (only
# failures do). Distributed brute force (many IPs, one target email) isn't
# caught by this pair-keyed limiter, but it still has to get past the
# per-IP limiter on every one of those IPs individually.
#
# Both in-process, resets on restart -- see rate_limit.py's docstring for
# why that's an accepted tradeoff here.
_LOGIN_IP_RATE_LIMITER = SlidingWindowRateLimiter(max_calls=20, window_seconds=60)
_LOGIN_EMAIL_IP_FAILURE_LIMITER = SlidingWindowRateLimiter(max_calls=5, window_seconds=60)


def _login_email_ip_key(email: str, client_ip: str) -> str:
    # "|" can't appear in a normalized email or an IP literal, so this can't
    # collide two distinct (email, ip) pairs onto the same key.
    return f"{email}|{client_ip}"


@router.post("/api/login")
def api_login(body: LoginRequest, request: Request):
    """I/O matrix: valid creds -> 200 + session; invalid creds (wrong
    password or unknown email) -> 401 with the same generic message either
    way, so the response can't be used to enumerate registered emails.
    """
    email = auth.normalize_email(body.email)
    client_ip = request.client.host if request.client else "unknown"
    email_ip_key = _login_email_ip_key(email, client_ip) if email else None

    # The per-IP limiter charges this attempt immediately (every attempt
    # counts, per its docstring above). The per-(email,ip) limiter is only
    # PEEKED here (check(), not allow()/record()) -- it must not charge a
    # hit until we actually know the attempt failed, below.
    ip_ok = _LOGIN_IP_RATE_LIMITER.allow(client_ip)
    email_ip_ok = _LOGIN_EMAIL_IP_FAILURE_LIMITER.check(email_ip_key) if email_ip_key else True
    if not ip_ok or not email_ip_ok:
        raise HTTPException(status_code=429, detail="Trop de tentatives, réessayez plus tard.")

    user = get_user_by_email(email) if email else None
    if user:
        password_ok = auth.verify_password(body.password, user["password_hash"])
    else:
        auth.verify_password(body.password, _DUMMY_PASSWORD_HASH)
        password_ok = False
    if not user or not password_ok:
        if email_ip_key:
            _LOGIN_EMAIL_IP_FAILURE_LIMITER.record(email_ip_key)
        raise HTTPException(status_code=401, detail="Email ou mot de passe incorrect.")

    is_owner = bool(user.get("is_owner"))
    request.session["user"] = {
        "id": user["id"], "email": user["email"], "is_owner": is_owner,
        "onboarded": bool(user.get("onboarded_at")),
    }
    return {"email": user["email"], "is_owner": is_owner}


@router.post("/api/logout")
def api_logout(request: Request):
    request.session.clear()
    return {"ok": True}


# ── Password reset (migration 025) ──────────────────────────────────────────
# No email: the owner generates a link on /invites (owner-only routes, gated
# by auth_gate) and sends it; /reset/{token} + POST /api/reset-password are
# public, allowlisted like the invite flow.

class ResetPasswordRequest(BaseModel):
    token: str
    password: str = Field(min_length=8)


@router.get("/api/users")
def api_list_users():
    return {"users": list_non_owner_users(), "ttl_hours": auth.RESET_TTL_HOURS}


@router.post("/api/users/{user_id}/reset-link", status_code=201)
def api_create_reset_link(user_id: int):
    user = get_user_by_id(user_id)
    if not user or user.get("is_owner"):
        raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
    reset = create_password_reset(user_id, auth.new_invite_token(), auth.reset_expires_at())
    if not reset or not reset.get("id"):
        raise HTTPException(status_code=502, detail="Échec de la création du lien.")
    return {"token": reset["token"], "email": user["email"], "expires_at": reset["expires_at"]}


@router.post("/api/reset-password")
def api_reset_password(body: ResetPasswordRequest, request: Request):
    """Claim before update, like api_signup: one link changes the password
    once. Logs the user in on success."""
    try:
        password_hash = auth.hash_password(body.password)
    except ValueError:
        raise HTTPException(status_code=400, detail="Mot de passe invalide.")

    token = body.token.strip()
    reset = claim_password_reset(token) if token else None
    if not reset:
        raise HTTPException(status_code=403, detail="Ce lien de réinitialisation n'est plus valide.")

    try:
        user = get_user_by_id(reset["user_id"])
        if not user or user.get("is_owner"):
            raise RuntimeError("no resettable user for this link")
        update_user_password(user["id"], password_hash)
    except Exception as e:
        try:
            release_password_reset(reset["id"])
        except Exception as release_error:
            print(f"[auth] could not release password reset {reset['id']}: {release_error!r}")
        print(f"[auth] password reset {reset['id']} failed: {e!r}")
        raise HTTPException(status_code=502, detail="Échec de la réinitialisation, réessayez.")

    request.session["user"] = {
        "id": user["id"], "email": user["email"], "is_owner": False,
        "onboarded": bool(user.get("onboarded_at")),
    }
    return {"email": user["email"]}


@router.post("/api/onboarding/done")
def api_onboarding_done(request: Request):
    """First-login tour finished or skipped (migration 023). The session flag
    is updated too, so the tour stops auto-starting without a re-login."""
    user = request.state.user
    try:
        mark_user_onboarded(user["id"])
    except Exception as e:
        # Worst case the tour shows again at the next login -- not worth a 5xx.
        print(f"[onboarding] could not mark user {user['id']} onboarded: {e!r}")
    request.session["user"] = {**user, "onboarded": True}
    return {"ok": True}


# ── Invites (owner-only, gated by auth_gate) ─────────────────────────────────
# The API returns the token, not a full URL: the /admin page builds the link
# from window.location.origin, which stays right behind any proxy/TLS setup.

class InviteRequest(BaseModel):
    label: str | None = Field(default=None, max_length=120)


def _invite_view(invite: dict, emails_by_id: dict) -> dict:
    status = auth.invite_status(invite)
    return {
        "id": invite["id"],
        "label": invite.get("label") or "",
        "created_at": invite["created_at"],
        "expires_at": invite["expires_at"],
        "used_at": invite.get("used_at"),
        "used_by": emails_by_id.get(invite.get("used_by_user_id"), ""),
        "status": status,
        # Only a pending link is worth copying again.
        "token": invite["token"] if status == "active" else None,
    }


@router.get("/api/invites")
def api_list_invites():
    invites = list_invites()
    emails_by_id = get_users_by_ids([i.get("used_by_user_id") for i in invites])
    return {"invites": [_invite_view(i, emails_by_id) for i in invites], "ttl_days": auth.INVITE_TTL_DAYS}


@router.post("/api/invites", status_code=201)
def api_create_invite(body: InviteRequest):
    label = (body.label or "").strip() or None
    invite = create_invite(auth.new_invite_token(), auth.invite_expires_at(), label)
    if not invite or not invite.get("id"):
        raise HTTPException(status_code=502, detail="Échec de la création du lien.")
    return _invite_view(invite, {})


@router.post("/api/invites/{invite_id}/revoke")
def api_revoke_invite(invite_id: int):
    invite = revoke_invite(invite_id)
    if not invite:
        raise HTTPException(status_code=404, detail="Invitation introuvable ou déjà utilisée.")
    return _invite_view(invite, {})


@router.get("/login")
def login_page():
    return HTMLResponse(content=LOGIN_HTML)


@router.get("/reset/{token}")
def reset_page(token: str):
    reset = get_password_reset_by_token(token)
    user = get_user_by_id(reset["user_id"]) if reset and auth.invite_status(reset) == "active" else None
    if not user or user.get("is_owner"):
        return HTMLResponse(content=INVALID_RESET_HTML, status_code=410)
    page = (
        RESET_HTML.replace("__RESET_TOKEN_JSON__", json.dumps(token))
        .replace("__RESET_EMAIL__", html.escape(user["email"]))
    )
    return HTMLResponse(content=page)


@router.get("/invite/{token}")
def invite_page(token: str):
    """The only entry point to the signup form. The token is checked here for
    a friendly error page, and claimed for real by POST /api/signup."""
    invite = get_invite_by_token(token)
    if not invite or auth.invite_status(invite) != "active":
        return HTMLResponse(content=INVALID_INVITE_HTML, status_code=410)
    html = SIGNUP_HTML.replace("__INVITE_TOKEN_JSON__", json.dumps(token))
    return HTMLResponse(content=html)
