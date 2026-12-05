"""The app's pages: /admin, /invites, the home page, the full graph and the startup page."""
import json
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

import investors
from storage import _client
from web import edit_mode
from web.templates.admin import ADMIN_DASHBOARD_HTML, ADMIN_INVESTORS_HTML, INVITES_HTML
from web.templates.graph import GLOBAL_GRAPH_HTML, GRAPH_HTML_TEMPLATE
from web.templates.investor import INVESTOR_PAGE_HTML
from web.templates.search import NEWS_SECTION, REVIEW_NAV_LINK, SEARCH_HTML, nav_menu

router = APIRouter()
# /startup/{domain} was declared last, after the review and funding routes, so it gets a router of its own that
# graph_app.py includes last: the route table stays in the original order.
startup_router = APIRouter()


# Every page goes through edit_mode.render(): it resolves the templates' placeholders (header switch, JS colours) to
# exactly the page a member gets, and only for the owner in edit mode to the dark one with his controls.
@router.get("/admin")
def admin_page(request: Request):
    return HTMLResponse(content=edit_mode.render(ADMIN_DASHBOARD_HTML, request))


@router.get("/invites")
def invites_page(request: Request):
    return HTMLResponse(content=edit_mode.render(INVITES_HTML, request))


@router.get("/admin/investors")
def admin_investors_page(request: Request):
    """Owner-only (web/middleware.py's _OWNER_ONLY_EXACT): pick/create an investor by hand and paste its
    website (investors.py does the scrape-for-LinkedIn-and-favicon-only + save)."""
    return HTMLResponse(content=edit_mode.render(ADMIN_INVESTORS_HTML, request))


@router.get("/")
def index(request: Request):
    # request.state.user is set by auth_gate (Design Notes) -- by the time this
    # handler runs, an unauthenticated request has already been redirected to
    # /login by the middleware, so user here is always the logged-in account.
    user = getattr(request.state, "user", None)
    is_owner = bool(user and user.get("is_owner"))
    graph_link = (
        '<a href="/graph" id="graph-link" class="nav-icon-btn" aria-label="Vue graphe complet" title="Vue graphe complet">'
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/>'
        '<path d="M8.6 13.5l6.8 4M15.4 6.5l-6.8 4"/>'
        '</svg></a>'
        '<a href="/admin" id="admin-link" class="nav-icon-btn" aria-label="Dashboard" title="Dashboard">'
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/>'
        '<rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/>'
        '</svg></a>'
        + REVIEW_NAV_LINK +
        '<a href="/admin/investors" id="investors-link" class="nav-icon-btn" aria-label="Investisseurs" title="Investisseurs">'
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M12 2v20M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/>'
        '</svg></a>'
        '<a href="/invites" id="invites-link" class="nav-icon-btn" aria-label="Invitations" title="Invitations">'
        '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M19 8v6M22 11h-6"/>'
        '</svg></a>'
        if is_owner
        else ""
    )
    # Owner-only "Toutes / Mes ingestions" scope toggle -- a non-owner's view
    # is always restricted server-side regardless of this control, so there's
    # nothing for them to toggle (queueScopeBtns.length being 0 also tells
    # the frontend JS not to send a scope param at all for them).
    queue_scope_toggle = (
        '<div id="queue-scope-toggle">'
        '<button class="queue-scope-btn active" data-scope="all" type="button">Toutes</button>'
        '<button class="queue-scope-btn" data-scope="mine" type="button">Mes ingestions</button>'
        '</div>'
        if is_owner
        else ""
    )
    # First-login tour: auto-starts until finished or skipped (migration 023).
    # A session from before the tour existed has no "onboarded" key -- shown too.
    show_tour = "false" if user and user.get("onboarded") else "true"
    # Every member since 2026-10-10 (owner-only during the beta from 2026-10-05).
    news_section = NEWS_SECTION
    # The mobile ☰ menu (2026-10-09), gated like the header icons it stands for.
    menu = nav_menu(is_owner, edit_on=is_owner and edit_mode.is_on(request))
    html = (
        SEARCH_HTML.replace("__GRAPH_NAV_LINK__", graph_link)
        .replace("__QUEUE_SCOPE_TOGGLE__", queue_scope_toggle)
        .replace("__NEWS_SECTION__", news_section)
        .replace("__NAV_MENU__", menu)
        .replace("__SHOW_TOUR__", show_tour)
    )
    return HTMLResponse(content=edit_mode.render(html, request))


@router.get("/graph")
def graph_page(request: Request):
    return HTMLResponse(content=edit_mode.render(GLOBAL_GRAPH_HTML, request, editor=True))


@startup_router.get("/startup/{domain}")
def startup_page(domain: str, request: Request):
    # The template's placeholders are resolved BEFORE the domain goes in, so a domain can never inject one.
    html = edit_mode.render(GRAPH_HTML_TEMPLATE, request, editor=True)
    return HTMLResponse(content=html.replace("__STARTUP_DOMAIN_JSON__", json.dumps(domain)))


@startup_router.get("/investor/{slug}")
def investor_page(slug: str, request: Request):
    """One investor's page (Julien, 2026-10-10): portfolio, thesis, latest rounds -- data comes from
    /api/investor/{slug} (web/routes/api.py), fetched client-side exactly like /startup/{domain} fetches
    /api/graph/{domain} above. Open to every logged-in member, not owner-only -- unlike /admin/investors,
    which is where the data gets edited.

    A 'same' child (investor_links.py, migration 043) 302s to its firm's page. Best effort: when the lookup
    fails the page renders as before and its data call resolves the alias anyway."""
    try:
        redirect = investors.redirect_slug_for(_client(), slug)
    except Exception:
        redirect = None
    if redirect:
        return RedirectResponse(url="/investor/" + quote(redirect, safe=""), status_code=302)
    html = edit_mode.render(INVESTOR_PAGE_HTML, request)
    return HTMLResponse(content=html.replace("__INVESTOR_SLUG_JSON__", json.dumps(slug)))
