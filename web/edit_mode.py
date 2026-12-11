"""The owner's edit mode (Julien, 2026-10-09): one flag on the owner's account (users.edit_mode, migration 039), read
on the server for every page and every edit write.

  - OFF (and always, for every member): the page is exactly the member's. The templates carry a few placeholders
    (the header switch's slot, the JS colour literals) and render() resolves them to what they always were.
  - ON (owner only): the whole site turns dark (theme.EDIT_THEME_CSS + class="edit-mode" on <html>, set here so the
    first frame is already dark), a banner says so, and the owner's controls appear: the funding panel's
    "✕ faux" / "✕ pas lui" (can_reject*, web/routes/funding.py) and the LinkedIn editor (web/routes/edit.py).

The flag is kept on the users row, not in the session cookie, so it follows the owner across browsers and devices.
A short in-process cache keeps a page load from costing a Supabase round-trip each time; the switch updates it.
Everything here fails closed: an unreadable flag (migration 039 not applied yet, Supabase down) is "off".
"""
import threading
import time

from fastapi import HTTPException, Request

import storage
from web.templates import edit as edit_tpl
from web.templates.theme import EDIT_THEME_CSS, THEME_CSS, resolve_js_colours

TOGGLE_SLOT = "__EDIT_TOGGLE__"
NOT_IN_EDIT_MODE = "Active le mode édition pour faire cette modification."
_TTL = 30.0

_cache: dict = {}          # user id -> (flag, monotonic time read)
_cache_lock = threading.Lock()


def _read_flag(user_id) -> bool | None:
    """users.edit_mode, or None when it cannot be read (patched in tests)."""
    return storage.get_user_edit_mode(user_id)


def _user(request: Request) -> dict | None:
    return getattr(request.state, "user", None)


def is_owner(request: Request) -> bool:
    user = _user(request)
    return bool(user and user.get("is_owner"))


def is_on(request: Request) -> bool:
    """True only for the owner whose flag is on. Never reads anything for a member."""
    if not is_owner(request):
        return False
    uid = _user(request).get("id")
    if uid is None:
        return False
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(uid)
    if hit is not None and now - hit[1] < _TTL:
        return hit[0]
    flag = _read_flag(uid)
    if flag is None:
        return False          # unreadable: off, and not cached, so the next page tries again
    with _cache_lock:
        _cache[uid] = (bool(flag), now)
    return bool(flag)


def remember(user_id, on: bool) -> None:
    with _cache_lock:
        _cache[user_id] = (bool(on), time.monotonic())


def require_owner(request: Request) -> None:
    if not is_owner(request):
        raise HTTPException(status_code=403, detail="Accès réservé.")


def require_edit(request: Request) -> None:
    """For every edit WRITE: the owner, in edit mode. Re-checked on the server whatever the page showed -- a tab left
    open from before the switch was turned off must not keep writing."""
    require_owner(request)
    if not is_on(request):
        raise HTTPException(status_code=403, detail=NOT_IN_EDIT_MODE)


def render(html: str, request: Request, *, editor: bool = False) -> str:
    """Resolve a page template for this request. `editor`: the page has the startup panel (#panel-linkedin), which
    gets the LinkedIn editor in edit mode."""
    owner = is_owner(request)
    on = owner and is_on(request)
    html = resolve_js_colours(html, dark=on)
    html = html.replace(TOGGLE_SLOT, edit_tpl.toggle(on) if owner else "")
    if not on:
        return html
    html = html.replace('<html lang="fr">', '<html lang="fr" class="edit-mode">', 1)
    html = html.replace(THEME_CSS, THEME_CSS + EDIT_THEME_CSS + edit_tpl.BANNER_CSS, 1)
    html = html.replace("<body>", "<body>\n" + edit_tpl.BANNER, 1)
    if editor:
        head, sep, tail = html.rpartition("</body>")
        if sep:
            html = head + edit_tpl.LINKEDIN_EDITOR + edit_tpl.REROLL_PANEL + sep + tail
    return html
