"""The browser's conventional root icon URLs (2026-10-10). Browsers -- Safari first -- request /favicon.ico and
/apple-touch-icon.png on their own, whatever the page links; without these routes the auth gate redirected them to
/login and Safari showed a letter monogram in the tab. Served without a session (allowlisted in web/middleware.py)."""
from fastapi import APIRouter
from fastapi.responses import FileResponse

router = APIRouter()

_CACHE = {"Cache-Control": "public, max-age=86400"}


@router.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse("assets/brand/favicon.ico", media_type="image/x-icon", headers=_CACHE)


@router.get("/apple-touch-icon.png", include_in_schema=False)
@router.get("/apple-touch-icon-precomposed.png", include_in_schema=False)
def apple_touch_icon():
    return FileResponse("assets/brand/kinn_icon_light_180.png", media_type="image/png", headers=_CACHE)
