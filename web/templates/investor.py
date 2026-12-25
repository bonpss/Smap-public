"""The investor page (/investor/{slug}, Julien, 2026-10-10): one investor's portfolio, key figures and entry
stages. Static markup + one JS fetch to /api/investor/{slug}, the same pattern the startup page
(web/templates/graph.py) uses for /api/graph/{domain} -- the slug goes into the placeholder AFTER the
template's own placeholders are resolved (web/routes/pages.py), so it can never inject one.

Layout 'Sage + par secteur' (Julien, 2026-12-10): portfolio at left (Grille | Par secteur), investor details at right
in a 30% light panel tinted with the entity colour (funds --company, angels --angel via body.is-angel).
Amounts are whole-round sizes (funding_rounds.amount_eur_approx), never the investor's ticket. Each portfolio card's
latest round is derived client-side from `rounds` (already sorted newest first by the API), so no extra field.
"""
from web.templates.brand import FAVICON_LINKS, LOGO_CSS, logo_link
from web.templates.search_match import ESCAPE_HTML_JS, SEARCH_MATCH_JS
from web.templates.theme import SECTOR_COLORS_JS, SECTOR_TEXT_CLOSE, SECTOR_TEXT_OPEN, THEME_CSS
from web.templates.topbar_search import TOPBAR_SEARCH_CSS, TOPBAR_SEARCH_HTML, TOPBAR_SEARCH_JS

INVESTOR_PAGE_HTML = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title id="page-title">Chargement…</title>
{FAVICON_LINKS}  <style>
{THEME_CSS}    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      background: var(--surface); color: var(--text);
      font-family: var(--font-body);
      height: 100vh; overflow: hidden; display: flex; flex-direction: column;
    }}
    #topbar {{
      position: relative; z-index: 20;
      height: 48px; background: var(--bg); border-bottom: 1px solid var(--border);
      display: flex; align-items: center; padding: 0 16px; gap: 14px; flex-shrink: 0;
    }}
{LOGO_CSS}    #topbar {{ --logo-h: 22px; --logo-shift: -1px; }}
{TOPBAR_SEARCH_CSS}
    #inv-main {{ flex: 1; display: flex; overflow: hidden; min-height: 0; }}
    #portfolio-col {{ flex: 1 1 70%; min-width: 0; overflow-y: auto; padding: 24px 20px; }}
    #inv-panel {{ flex: 0 0 30%; min-width: 300px; border-left: 1px solid var(--border);
      background: color-mix(in srgb, var(--company) 6%, var(--bg));
      padding: 24px 20px; overflow-y: auto; display: flex; flex-direction: column; gap: 18px; }}
    body.is-angel #inv-panel {{ background: color-mix(in srgb, var(--angel) 6%, var(--bg)); }}
    @media (max-width: 768px) {{
      body {{ height: auto; min-height: 100vh; overflow: auto; }}
      #inv-main {{ display: flex; flex-direction: column; overflow: visible; }}
      #portfolio-col {{ order: 2; flex: none; overflow: visible; padding: 20px 16px; }}
      #inv-panel {{ order: 1; flex: none; width: 100%; min-width: 0; overflow: visible; border-left: 0;
        border-bottom: 1px solid var(--border); padding: 20px 16px; }}
      #news-list {{ max-height: 240px; overflow-y: auto; }}
    }}

    .col-title {{ font-size: 12px; font-weight: 700;
      color: var(--text-muted); margin-bottom: 12px; }}
    #portfolio-col > .col-title {{ font: 600 15px var(--font-display); color: var(--text); }}
    .panel-section {{ border-top: 1px solid var(--border); padding-top: 16px; }}
    .portfolio-toolbar {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 16px; }}
    .portfolio-toolbar label {{ font-size: 12px; color: var(--text-muted); }}
    .portfolio-toolbar select, #portfolio-search {{ max-width: 100%; min-height: 34px; padding: 5px 9px; border: 1px solid var(--border-strong);
      border-radius: 8px; background: var(--bg); color: var(--text); font: inherit; font-size: 12px; }}
    #portfolio-search {{ flex: 1 1 180px; min-width: 0; }}
    #portfolio-search::placeholder {{ color: var(--text-faint); }}
    .portfolio-toolbar select:focus-visible, #portfolio-search:focus-visible, .seg button:focus-visible {{ outline: 2px solid var(--company); outline-offset: 2px; }}
    body.is-angel .portfolio-toolbar select:focus-visible, body.is-angel #portfolio-search:focus-visible,
    body.is-angel .seg button:focus-visible {{ outline-color: var(--angel); }}
    .tool-group {{ display: inline-flex; align-items: center; gap: 6px; }}
    .seg {{ display: inline-flex; border: 1px solid var(--border-strong); border-radius: 8px; overflow: hidden; flex-shrink: 0; }}
    .seg button {{ border: 0; background: var(--bg); color: var(--text-2); font: inherit; font-size: 12px; padding: 0 12px; min-height: 32px; cursor: pointer; }}
    .seg button + button {{ border-left: 1px solid var(--border-strong); }}
    .seg button.on {{ background: var(--company-700); color: var(--surface); }}
    body.is-angel .seg button.on {{ background: var(--angel-700); }}
    #portfolio-filter-empty {{ display: none; color: var(--text-faint); font-size: 13px; }}
    #portfolio-crawl-panel {{ margin: 0 0 16px; padding: 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--bg); }}
    #portfolio-crawl-panel[hidden], #portfolio-crawl-control[hidden], #portfolio-crawl-preview[hidden], #portfolio-crawl-error[hidden] {{ display: none; }}
    #portfolio-crawl-button, #portfolio-crawl-accept, #portfolio-crawl-cancel {{ min-height: 34px; padding: 6px 10px; border: 1px solid var(--border-strong); border-radius: 8px; background: var(--surface-2); color: var(--text); font: inherit; font-size: 12px; cursor: pointer; }}
    #portfolio-crawl-button:hover, #portfolio-crawl-accept:hover, #portfolio-crawl-cancel:hover {{ border-color: var(--company); }}
    #portfolio-crawl-status {{ margin-top: 8px; color: var(--text-muted); font-size: 12px; }}
    #portfolio-crawl-error {{ margin-top: 8px; color: var(--danger, var(--warning-text)); font-size: 12px; }}
    #portfolio-crawl-list {{ display: grid; gap: 6px; margin: 10px 0; }}
    .portfolio-crawl-choice {{ display: flex; align-items: baseline; gap: 8px; font-size: 12px; }}
    .portfolio-crawl-choice small {{ color: var(--text-muted); overflow-wrap: anywhere; }}
    .portfolio-crawl-actions {{ display: flex; flex-wrap: wrap; gap: 8px; }}

    /* LEFT: portfolio -- Grille */
    #portfolio-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(min(170px, 100%), 1fr)); gap: 8px; }}
    .co-card {{ background: var(--surface); border: 1px solid var(--border); border-left: 3px solid var(--company);
      border-radius: 10px; padding: 10px; min-width: 0; display: flex; flex-direction: column; gap: 6px;
      color: var(--text); text-decoration: none; transition: border-color 0.15s; }}
    .co-card:hover {{ border-color: var(--company-300); border-left-color: var(--company); }}
    body.is-angel .co-card {{ border-left-color: var(--angel); }}
    body.is-angel .co-card:hover {{ border-color: color-mix(in srgb, var(--angel) 45%, var(--border)); border-left-color: var(--angel); }}
    .co-head {{ display: flex; align-items: center; gap: 8px; min-width: 0; }}
    .co-logo, .chip-logo {{ flex: none; object-fit: contain; border: 1px solid var(--border); }}
    .co-logo {{ width: 26px; height: 26px; border-radius: 7px; padding: 2px; }}
    .chip-logo {{ width: 20px; height: 20px; border-radius: 50%; padding: 1px; }}
    .logo-initial {{ display: inline-flex; align-items: center; justify-content: center; font-weight: 700; font-size: 11px;
      background: var(--company-100); color: var(--company-700); border-color: rgba(var(--company-rgb), 0.25); padding: 0; }}
    body.is-angel .logo-initial {{ background: var(--angel-100); color: var(--angel-700); }}
    .co-name {{ font-size: 13px; font-weight: 600; color: var(--text); min-width: 0;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .co-sector {{ align-self: flex-start; max-width: 100%; display: inline-flex; align-items: center; font-size: 11px; font-weight: 600;
      padding: 2px 8px 2px 6px; border-radius: 999px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .co-round {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 11px; color: var(--text-muted); min-width: 0; }}
    .co-amount {{ font-weight: 700; color: var(--text); font-variant-numeric: tabular-nums; }}
    #portfolio-more {{ border: 0; background: none; cursor: pointer; font: inherit; font-size: 12px; font-weight: 600;
      color: var(--company-700); padding: 10px 2px 2px; }}
    body.is-angel #portfolio-more {{ color: var(--angel-700); }}
    #portfolio-empty {{ color: var(--text-faint); font-size: 13px; }}

    /* LEFT: portfolio -- Par secteur */
    #portfolio-grid.by-sector {{ grid-template-columns: repeat(auto-fill, minmax(min(260px, 100%), 1fr)); gap: 10px; align-items: start; }}
    .sector-block {{ min-width: 0; background: var(--surface); border: 1px solid var(--border); border-top: 4px solid var(--border-strong);
      border-radius: 12px; padding: 12px; }}
    .sector-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 10px;
      font: 600 13px var(--font-display); }}
    .sector-name {{ display: inline-flex; align-items: center; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .sector-count {{ color: var(--text-faint); font-weight: 400; }}
    .sector-chips {{ display: flex; flex-wrap: wrap; gap: 6px; }}
    .sector-chip {{ display: inline-flex; align-items: center; gap: 6px; max-width: 100%; min-width: 0; font-size: 12px; color: var(--text);
      text-decoration: none; border: 1px solid var(--border); border-radius: 999px; padding: 2px 9px 2px 2px; background: var(--surface); }}
    .sector-chip > span:not(.exit-badge) {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    a.sector-chip:hover {{ border-color: var(--border-strong); }}
    .sector-more {{ border: 1px dashed var(--border-strong); border-radius: 999px; background: none; color: var(--text-muted);
      font: inherit; font-size: 12px; padding: 2px 10px; cursor: pointer; }}

    /* RIGHT: identity, key figures, deals, news */
    .inv-card {{ min-width: 0; }}
    #inv-head {{ display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin-bottom: 10px; }}
    #portfolio-crawl-control {{ margin-left: auto; flex-shrink: 0; }}
    #inv-logo-drop {{ display: flex; align-items: center; gap: 10px; margin-bottom: 10px; padding: 10px;
      border: 1px dashed var(--border); border-radius: 10px; font-size: 12px; color: var(--text-muted); cursor: pointer; }}
    #inv-logo-drop[hidden], #inv-logo-drop img[hidden] {{ display: none; }}
    #inv-logo-drop.over {{ border-color: var(--text); }}
    #inv-logo-drop input {{ position: absolute; width: 1px; height: 1px; opacity: 0; }}
    #inv-logo-drop img {{ height: 28px; max-width: 120px; object-fit: contain; background: var(--text); border-radius: 4px; padding: 2px 4px; }}
    #inv-logo-drop img.on-dark {{ background: var(--bg); }}
    #inv-logo {{ width: 64px; height: 64px; border-radius: 14px; object-fit: contain;
      background: var(--text); border: 1px solid var(--border); padding: 10px; flex-shrink: 0; }}
    #inv-logo-initial {{ width: 64px; height: 64px; border-radius: 14px; display: none; flex-shrink: 0;
      align-items: center; justify-content: center; font-weight: 700; font-size: 28px;
      background: var(--investor-100); color: var(--investor-700); border: 1px solid rgba(var(--investor-rgb), 0.25); }}
    body.is-angel #inv-logo-initial {{ background: var(--angel-100); color: var(--angel-700); border-color: rgba(var(--angel-rgb), 0.25); }}
    #inv-name {{ font: 700 20px var(--font-display); color: var(--text); overflow-wrap: anywhere; }}
    #inv-type {{ display: inline-block; margin-top: 4px; font-size: 11px; font-weight: 600;
      padding: 2px 9px; border-radius: 999px; background: var(--company-100); color: var(--company-700); white-space: nowrap; }}
    body.is-angel #inv-type {{ background: var(--angel-100); color: var(--angel-700); }}
    #inv-links {{ display: flex; gap: 8px; margin-top: 12px; }}
    .inv-link {{ display: inline-flex; align-items: center; justify-content: center; width: 34px; height: 34px;
      background: var(--surface); border: 1px solid var(--border); border-radius: 8px; color: var(--text-muted);
      text-decoration: none; transition: background 0.15s, color 0.15s, border-color 0.15s; }}
    .inv-link:hover {{ background: var(--border); border-color: var(--border-strong); color: var(--text); }}
    #inv-linkedin-link:hover {{ color: var(--info); }}

    .kpis {{ display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }}
    .kpi {{ position: relative; overflow: hidden; min-width: 0; border-radius: 12px; padding: 12px 12px 12px 15px; background: var(--surface);
      border: 1px solid color-mix(in srgb, var(--company) 22%, var(--border)); display: flex; flex-direction: column; gap: 6px; }}
    .kpi::before {{ content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 3px; background: var(--company); }}
    body.is-angel .kpi {{ border-color: color-mix(in srgb, var(--angel) 22%, var(--border)); }}
    body.is-angel .kpi::before {{ background: var(--angel); }}
    .kpi-label {{ font-size: 11px; font-weight: 600; color: var(--company-700); }}
    body.is-angel .kpi-label {{ color: var(--angel-700); }}
    .kpi-value {{ display: flex; flex-wrap: wrap; align-items: baseline; gap: 5px; font: 800 24px/1 var(--font-display);
      color: var(--text); letter-spacing: -0.5px; font-variant-numeric: tabular-nums; }}
    .kpi-value small {{ font: 500 12px var(--font-body); color: var(--text-muted); letter-spacing: 0; }}
    #inv-thesis {{ font-size: 13px; color: var(--text-2); line-height: 1.6; }}

    .deal-round {{ font-size: 11px; font-weight: 600; padding: 1px 7px; border-radius: 5px; white-space: nowrap;
      background: color-mix(in srgb, var(--company) 14%, var(--surface)); color: var(--company-700); }}
    body.is-angel .deal-round {{ background: color-mix(in srgb, var(--angel) 14%, var(--surface)); color: var(--angel-700); }}
    .deal-lead {{ font-size: 11px; font-weight: 700; color: var(--company-600); white-space: nowrap; }}
    body.is-angel .deal-lead {{ color: var(--angel); }}
    .deal-date {{ color: var(--text-muted); font-size: 11px; white-space: nowrap; }}
    /* Stade d'entrée: monochrome ramp of the entity colour (currentColor), « Non précisé » muted. */
    .entry-bar, .entry-sw {{ color: var(--company); }}
    body.is-angel .entry-bar, body.is-angel .entry-sw {{ color: var(--angel); }}
    .entry-bar {{ display: flex; gap: 2px; height: 10px; border-radius: 999px; overflow: hidden; margin-bottom: 8px; }}
    .entry-bar span {{ min-width: 3px; }}
    .entry-row {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 4px 0;
      font-size: 13px; color: var(--text-2); }}
    .entry-row b {{ color: var(--text); font-variant-numeric: tabular-nums; }}
    .entry-row.muted, .entry-row.muted b {{ color: var(--text-faint); font-weight: 400; }}
    .entry-sw {{ display: inline-block; width: 9px; height: 9px; border-radius: 3px; margin-right: 8px; }}
    .entry-follow {{ margin-top: 8px; font-size: 12px; color: var(--text-muted); }}
    .news-row {{ display: block; padding: 7px 0; border-bottom: 1px solid var(--border); font-size: 12.5px; color: var(--text-2); text-decoration: none; }}
    .news-row:last-child {{ border-bottom: none; }}
    a.news-row:hover {{ color: var(--text); }}
    .news-meta {{ display: block; margin-top: 2px; font-size: 11px; color: var(--text-faint); }}

    /* investor_links.py (migration 043): subfund -> parent link, aliases, vehicles, "via" on a round */
    #inv-parent {{ font-size: 12.5px; color: var(--text-muted); margin: -2px 0 10px; }}
    #inv-parent a {{ color: var(--investor-700); font-weight: 600; text-decoration: none; }}
    body.is-angel #inv-parent a {{ color: var(--angel-700); }}
    #inv-parent a:hover {{ text-decoration: underline; }}
    #inv-aka {{ font-size: 12px; color: var(--text-faint); margin: -4px 0 10px; }}
    #inv-parent:empty, #inv-aka:empty, #inv-context:empty {{ display: none; }}
    #inv-context {{ font-size: 12.5px; color: var(--text-muted); margin: -4px 0 10px; display: grid; gap: 6px; }}
    #inv-context a {{ color: var(--investor-700); font-weight: 600; text-decoration: none; }}
    .veh-row {{ display: flex; justify-content: space-between; align-items: center; gap: 10px;
      padding: 7px 0; border-bottom: 1px solid var(--border); font-size: 13px; }}
    .veh-row:last-child {{ border-bottom: none; }}
    .veh-name {{ color: var(--text); font-weight: 600; text-decoration: none; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    a.veh-name:hover {{ color: var(--investor-700); }}
    .exit-badge {{ align-self: flex-start; font-size: 10.5px; font-weight: 700; padding: 2px 8px; border-radius: 999px;
      white-space: nowrap; color: var(--text-muted); background: var(--surface-2); border: 1px solid var(--border); }}
    .exit-badge.confirmed {{ color: var(--success-text); background: var(--success-bg); border-color: rgba(var(--success-rgb), 0.3); }}
    .exit-badge.announced {{ color: var(--warning-text); background: var(--warning-bg); border-color: var(--warning); }}
    .veh-count {{ font-size: 12px; color: var(--text-muted); white-space: nowrap; }}
  </style>
</head>
<body>
  <div id="topbar">{logo_link("back")}{TOPBAR_SEARCH_HTML}
__EDIT_TOGGLE__  </div>
  <div id="inv-main">
    <div id="portfolio-col">
      <div class="col-title">Portefeuille <span id="portfolio-admin-counts" aria-live="polite" style="display:none"></span></div>
      <div class="portfolio-toolbar" id="portfolio-toolbar" style="display:none">
        <span class="seg" role="group" aria-label="Affichage du portefeuille"><button type="button" id="portfolio-view-grid" class="on" aria-pressed="true">Grille</button><button type="button" id="portfolio-view-sector" aria-pressed="false">Par secteur</button></span>
        <input id="portfolio-search" type="search" placeholder="Rechercher dans le portefeuille…" aria-label="Rechercher dans le portefeuille" autocomplete="off">
        <span class="tool-group" id="portfolio-sort-wrap"><label for="portfolio-sort">Trier par</label>
        <select id="portfolio-sort"><option value="recent">Dernière levée</option><option value="amount">Montant du dernier tour</option><option value="name">Nom (A–Z)</option></select></span>
        <span class="tool-group" id="portfolio-status-wrap"><label for="portfolio-status">Statut</label>
        <select id="portfolio-status"><option value="active">Actives</option><option value="exit">Exits</option><option value="all" selected>Toutes</option></select></span>
      </div>
      <section id="portfolio-crawl-panel" hidden aria-labelledby="portfolio-crawl-heading">
        <div class="col-title" id="portfolio-crawl-heading">Nouvelles startups du portefeuille</div>
        <div id="portfolio-crawl-status" role="status" aria-live="polite"></div>
        <div id="portfolio-crawl-error" role="alert" hidden></div>
        <div id="portfolio-crawl-preview" hidden>
          <fieldset>
            <legend>Startups candidates</legend>
            <div id="portfolio-crawl-list"></div>
          </fieldset>
          <div class="portfolio-crawl-actions">
            <button id="portfolio-crawl-accept" type="button">Ajouter les sélectionnées</button>
            <button id="portfolio-crawl-cancel" type="button">Annuler</button>
          </div>
        </div>
      </section>
      <div id="portfolio-grid"></div>
      <button id="portfolio-more" type="button" style="display:none"></button>
      <div id="portfolio-empty" style="display:none">Aucune startup du portefeuille n'est encore dans Kinn.</div>
      <div id="portfolio-filter-empty">Aucune startup pour ce filtre.</div>
    </div>
    <aside id="inv-panel" aria-label="Fiche investisseur">
      <div class="inv-card">
        <div id="inv-head">
          <img id="inv-logo" style="display:none" alt="">
          <div id="inv-logo-initial"></div>
          <div>
            <div id="inv-name"></div>
            <span id="inv-type" style="display:none"></span>
          </div>
          <div id="portfolio-crawl-control" hidden>
            <button id="portfolio-crawl-button" type="button">Crawler le portefeuille</button>
          </div>
        </div>
        <label id="inv-logo-drop" hidden>
          <input type="file" accept=".svg,.png,.jpg,.jpeg,.webp,image/svg+xml,image/png,image/jpeg,image/webp">
          <img alt="" hidden>
          <span>Logo pour les fiches startup (SVG, PNG, JPEG, WebP) : glisser ici ou cliquer</span>
        </label>
        <div id="inv-parent"></div>
        <div id="inv-aka"></div>
        <div id="inv-context"></div>
        <div id="inv-links">
          <a id="inv-website-link" class="inv-link" style="display:none" target="_blank" rel="noopener" aria-label="Site web" title="Site web"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg></a>
          <a id="inv-linkedin-link" class="inv-link" style="display:none" target="_blank" rel="noopener" aria-label="LinkedIn" title="LinkedIn"><svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor"><path d="M20.45 20.45h-3.55v-5.57c0-1.33-.03-3.04-1.85-3.04-1.85 0-2.14 1.45-2.14 2.94v5.67H9.36V9h3.41v1.56h.05c.48-.9 1.64-1.85 3.37-1.85 3.6 0 4.27 2.37 4.27 5.46v6.28zM5.34 7.43a2.06 2.06 0 1 1 0-4.12 2.06 2.06 0 0 1 0 4.12zM7.12 20.45H3.56V9h3.56v11.45zM22.22 0H1.77C.79 0 0 .77 0 1.73v20.54C0 23.23.79 24 1.77 24h20.45c.98 0 1.78-.77 1.78-1.73V1.73C24 .77 23.2 0 22.22 0z"/></svg></a>
        </div>
      </div>
      <div class="kpis" id="inv-kpis" aria-label="Chiffres clés">
        <div class="kpi"><div class="kpi-label">Portefeuille</div><div class="kpi-value"><span id="kpi-portfolio">…</span><small id="kpi-portfolio-unit">startups</small></div></div>
        <div class="kpi"><div class="kpi-label">Tours suivis</div><div class="kpi-value"><span id="kpi-rounds">…</span><small id="kpi-leads"></small></div></div>
        <div class="kpi"><div class="kpi-label">Taille médiane des tours</div><div class="kpi-value"><span id="kpi-median">…</span></div></div>
        <div class="kpi"><div class="kpi-label">12 derniers mois</div><div class="kpi-value"><span id="kpi-last12">…</span><small id="kpi-last12-unit">tours</small></div></div>
      </div>
      <div class="inv-card panel-section" id="thesis-card" style="display:none">
        <div class="col-title">Thèse</div>
        <div id="inv-thesis"></div>
      </div>
      <div class="inv-card panel-section" id="vehicles-card" style="display:none">
        <div class="col-title">Véhicules et programmes</div>
        <div id="vehicles-list"></div>
      </div>
      <div class="inv-card panel-section" id="entry-card" style="display:none">
        <div class="col-title">Stade d'entrée</div>
        <div class="entry-bar" id="entry-bar" aria-hidden="true"></div>
        <div id="entry-legend"></div>
        <div class="entry-follow" id="entry-follow"></div>
      </div>
      <div class="inv-card panel-section" id="news-card" style="display:none">
        <div class="col-title">Dernières news</div>
        <div id="news-list"></div>
      </div>
    </aside>
  </div>

  <script>
{SECTOR_COLORS_JS}
{ESCAPE_HTML_JS}
{SEARCH_MATCH_JS}
{TOPBAR_SEARCH_JS}

const INVESTOR_SLUG = __INVESTOR_SLUG_JSON__;
const collator = new Intl.Collator("fr", {{ sensitivity: "base", numeric: true }});
const TYPE_LABELS = {{ vc: "Fonds de capital-risque", cvc: "Fonds corporate", corporate: "Corporate", bank: "Banque / Public",
  public: "Investisseur public", incubator: "Incubateur", angel: "Business angel" }};
const GRID_LIMIT = 30, SECTOR_CHIP_LIMIT = 12;
function sectorsOf(co) {{ return Array.isArray(co.sectors) ? co.sectors.filter(s => typeof s === "string" && s.trim()) : []; }}
function safeHttpUrl(value) {{
  try {{ const u = new URL(value); return ["https:", "http:"].includes(u.protocol) ? u.href : ""; }}
  catch {{ return ""; }}
}}
// A round's whole size in euros (funding_rounds.amount_eur_approx), or null when unknown.
function amountOf(r) {{
  const raw = r ? r.amount_eur_approx : null;
  const n = Number(raw);
  return raw != null && raw !== "" && Number.isFinite(n) && n > 0 ? n : null;
}}
// "3,7 M€", "850 k€", "1,2 Md€"; "n.c." when unknown.
function formatEur(a) {{
  if (a == null) return "n.c.";
  if (a >= 1e9) return (a / 1e9).toLocaleString("fr-FR", {{ maximumFractionDigits: 1 }}) + " Md€";
  if (a >= 1e6) return (a / 1e6).toLocaleString("fr-FR", {{ maximumFractionDigits: 1 }}) + " M€";
  return Math.round(a / 1e3).toLocaleString("fr-FR") + " k€";
}}
// The panel's key figures from the API's (deduplicated) rounds. `now` in ms, injectable for tests.
function investorStats(rounds, now) {{
  const amounts = rounds.map(amountOf).filter(a => a != null).sort((a, b) => a - b);
  const n = amounts.length;
  const median = n ? (n % 2 ? amounts[(n - 1) / 2] : (amounts[n / 2 - 1] + amounts[n / 2]) / 2) : null;
  const since = new Date(now - 365 * 864e5).toISOString().slice(0, 10);
  // a partial date ("2025-12", "2025") counts as the first day of its month/year
  const iso = r => typeof r.announced_iso === "string" && r.announced_iso ? (r.announced_iso + "-01-01").slice(0, 10) : "";
  return {{ rounds: rounds.length, leads: rounds.filter(r => r.is_lead).length, median,
           last12: rounds.filter(r => iso(r) >= since).length }};
}}
function plural(n, word) {{ return word + (n > 1 ? "s" : ""); }}
function logoHtml(co, cls) {{
  const initial = escapeHtml((co.name || "?")[0].toUpperCase());
  const image = safeHttpUrl(co.flaticon_url);
  return image
    ? `<img class="${{cls}}" src="${{escapeHtml(image)}}" style="background:${{faviconBg(co)}}" alt="" loading="lazy" data-initial="${{initial}}">`
    : `<span class="${{cls}} logo-initial" aria-hidden="true">${{initial}}</span>`;
}}
// A broken logo becomes its initial (the startup page's faviconBg/handleLogoImgError rule, as a listener).
function bindLogoFallbacks(root) {{
  root.querySelectorAll("img[data-initial]").forEach(img => img.addEventListener("error", () => {{
    const initial = document.createElement("span");
    initial.className = img.className + " logo-initial";
    initial.textContent = img.dataset.initial;
    img.replaceWith(initial);
  }}, {{ once: true }}));
}}
function roundMetaHtml(r) {{
  return (r.is_lead ? '<span class="deal-lead">Lead</span>' : "")
    + `<span class="deal-round">${{escapeHtml(r.round_type)}}</span>`
    + (amountOf(r) != null ? `<b class="co-amount">${{formatEur(amountOf(r))}}</b>` : "")
    + (r.announced_date ? `<span class="deal-date">${{escapeHtml(r.announced_date)}}</span>` : "");
}}

function renderPortfolio(portfolio, exits, rounds = []) {{
  const grid = document.getElementById("portfolio-grid");
  const status = document.getElementById("portfolio-status");
  const sort = document.getElementById("portfolio-sort");
  const search = document.getElementById("portfolio-search");
  const more = document.getElementById("portfolio-more");
  const viewGrid = document.getElementById("portfolio-view-grid");
  const viewSector = document.getElementById("portfolio-view-sector");
  const exitIds = new Set((exits || []).map(e => e && e.target && e.target.id).filter(id => id != null).map(String));
  // rounds come newest first: the first one seen per startup is its latest
  const latest = new Map();
  for (const r of rounds) {{
    const id = r && r.startup && r.startup.id;
    if (id != null && !latest.has(String(id))) latest.set(String(id), r);
  }}
  let view = "grid", showAll = false;
  const expanded = new Set();
  if (!portfolio.length) {{
    document.getElementById("portfolio-empty").style.display = "block";
    return;
  }}
  document.getElementById("portfolio-toolbar").style.display = "flex";
  // The status filter only means something once the investor has exits.
  document.getElementById("portfolio-status-wrap").style.display = (exits || []).length ? "" : "none";
  const exitBadge = co => exitIds.has(String(co.id)) ? '<span class="exit-badge" data-exit="true">Exit</span>' : "";
  const linkOf = co => co.domain ? `/startup/${{encodeURIComponent(co.domain)}}` : null;
  function cardHtml(co) {{
    const sector = sectorsOf(co)[0];
    const c = sectorColor([sector]);
    const r = latest.get(String(co.id));
    const body = `<span class="co-head">${{logoHtml(co, "co-logo")}}<span class="co-name" title="${{escapeHtml(co.name)}}">${{escapeHtml(co.name)}}</span></span>`
      + (sector ? `<span class="co-sector" style="background:${{c}}26;color:{SECTOR_TEXT_OPEN}${{c}}{SECTOR_TEXT_CLOSE}">${{sectorIcon([sector], 12)}}${{escapeHtml(sector)}}</span>` : "")
      + (r ? `<span class="co-round">${{roundMetaHtml(r)}}</span>` : "")
      + exitBadge(co);
    const link = linkOf(co);
    return link ? `<a class="co-card" href="${{escapeHtml(link)}}">${{body}}</a>` : `<div class="co-card">${{body}}</div>`;
  }}
  function sectorBlocksHtml(list) {{
    const groups = new Map();
    for (const co of list) {{
      const s = sectorsOf(co)[0] || "Autre";
      if (!groups.has(s)) groups.set(s, []);
      groups.get(s).push(co);
    }}
    return [...groups].sort((a, b) => b[1].length - a[1].length || collator.compare(a[0], b[0])).map(([s, cos]) => {{
      const c = sectorColor([s]);
      const shown = expanded.has(s) ? cos : cos.slice(0, SECTOR_CHIP_LIMIT);
      const chips = shown.map(co => {{
        const r = latest.get(String(co.id));
        const tip = r ? [r.round_type, amountOf(r) != null ? formatEur(amountOf(r)) : "", r.announced_date].filter(Boolean).join(" · ") : "";
        const inner = `${{logoHtml(co, "chip-logo")}}<span>${{escapeHtml(co.name)}}</span>${{exitBadge(co)}}`;
        const link = linkOf(co);
        return link
          ? `<a class="sector-chip" href="${{escapeHtml(link)}}" title="${{escapeHtml(tip)}}">${{inner}}</a>`
          : `<span class="sector-chip" title="${{escapeHtml(tip)}}">${{inner}}</span>`;
      }}).join("");
      const rest = cos.length - shown.length;
      return `<section class="sector-block" style="border-top-color:${{c}}"><h3 class="sector-head">`
        + `<span class="sector-name" style="color:{SECTOR_TEXT_OPEN}${{c}}{SECTOR_TEXT_CLOSE}">${{sectorIcon([s], 14)}}${{escapeHtml(s)}}</span>`
        + `<span class="sector-count">${{cos.length}}</span></h3><div class="sector-chips">${{chips}}`
        + (rest > 0 ? `<button type="button" class="sector-more" data-expand-sector="${{escapeHtml(s)}}" aria-label="Voir les ${{rest}} autres">+ ${{rest}}</button>` : "")
        + `</div></section>`;
    }}).join("");
  }}
  function update() {{
    const q = searchFold(search.value || "").trim();
    const filtered = portfolio.filter(co => {{
      const isExit = exitIds.has(String(co.id));
      return (status.value === "all" || (status.value === "exit" ? isExit : !isExit))
        && (!q || searchFold(co.name).includes(q));
    }});
    const byName = (a, b) => collator.compare(a.name || "", b.name || "");
    const amountKey = co => amountOf(latest.get(String(co.id)));
    filtered.sort((a, b) => {{
      if (view === "grid" && sort.value === "name") return byName(a, b);
      if (view === "grid" && sort.value === "amount") return (amountKey(b) ?? -1) - (amountKey(a) ?? -1) || byName(a, b);
      // ISO dates sort lexically; absent dates always last, irrespective of the name.
      return (b.latest_round_date || "").localeCompare(a.latest_round_date || "") || byName(a, b);
    }});
    document.getElementById("portfolio-filter-empty").style.display = filtered.length ? "none" : "block";
    document.getElementById("portfolio-sort-wrap").style.display = view === "grid" ? "" : "none";
    grid.className = view === "sector" ? "by-sector" : "";
    const rest = view === "grid" && !showAll ? filtered.length - GRID_LIMIT : 0;
    grid.innerHTML = view === "sector"
      ? sectorBlocksHtml(filtered)
      : (rest > 0 ? filtered.slice(0, GRID_LIMIT) : filtered).map(cardHtml).join("");
    more.style.display = rest > 0 ? "" : "none";
    more.textContent = `Voir les ${{rest}} autres`;
    bindLogoFallbacks(grid);
  }}
  function setView(next) {{
    view = next;
    viewGrid.className = view === "grid" ? "on" : "";
    viewSector.className = view === "sector" ? "on" : "";
    viewGrid.setAttribute("aria-pressed", String(view === "grid"));
    viewSector.setAttribute("aria-pressed", String(view === "sector"));
    update();
  }}
  status.addEventListener("change", update);
  sort.addEventListener("change", update);
  search.addEventListener("input", update);
  viewGrid.addEventListener("click", () => setView("grid"));
  viewSector.addEventListener("click", () => setView("sector"));
  more.addEventListener("click", () => {{ showAll = true; update(); }});
  grid.addEventListener("click", e => {{
    const button = e.target.closest && e.target.closest("[data-expand-sector]");
    if (!button) return;
    expanded.add(button.dataset.expandSector);
    update();
  }});
  update();
}}

function renderKpis(data, rounds) {{
  const stats = investorStats(rounds, Date.now());
  const portfolioCount = Number.isInteger(Number(data.portfolio_count))
    ? Number(data.portfolio_count) : (data.portfolio || []).length;
  document.getElementById("kpi-portfolio").textContent = portfolioCount;
  document.getElementById("kpi-portfolio-unit").textContent = plural(portfolioCount, "startup");
  document.getElementById("kpi-rounds").textContent = stats.rounds;
  document.getElementById("kpi-leads").textContent = stats.leads ? `dont ${{stats.leads}} en lead` : "";
  document.getElementById("kpi-median").textContent = formatEur(stats.median);
  document.getElementById("kpi-last12").textContent = stats.last12;
  document.getElementById("kpi-last12-unit").textContent = plural(stats.last12, "tour");
}}

const STAGE_ORDER = ["Pré-seed", "Seed", "Série A", "Série B", "Série C", "Série D", "Série E+"];
function stageOf(t) {{
  t = typeof t === "string" ? t.trim() : "";
  if (!t || t === "?") return "Non précisé";
  return t.length === 7 && t.startsWith("Série ") && t[6] >= "E" ? "Série E+" : t;
}}
// Pré-seed..Série E+, then other labels (Growth, Dette...), « Non précisé » last.
function stageRank(s) {{
  const i = STAGE_ORDER.indexOf(s);
  return i >= 0 ? i : s === "Non précisé" ? STAGE_ORDER.length + 1 : STAGE_ORDER.length;
}}
// The investor's first round in each portfolio startup (earliest date, undated after dated, same date: earlier stage),
// counted by stage; every other round of a portfolio startup is a follow-on. Rounds outside the portfolio are ignored.
function entryStages(rounds, portfolio) {{
  const ids = new Set(portfolio.map(co => String(co && co.id)));
  const first = new Map();
  let n = 0;
  const dateOf = r => r.announced_iso || "~";   // "~" sorts after any digit: undated last
  const earlier = (a, b) => dateOf(a) < dateOf(b)
    || (dateOf(a) === dateOf(b) && stageRank(stageOf(a.round_type)) < stageRank(stageOf(b.round_type)));
  for (const r of rounds) {{
    const id = r && r.startup && r.startup.id;
    if (id == null || !ids.has(String(id))) continue;
    n++;
    const f = first.get(String(id));
    if (!f || earlier(r, f)) first.set(String(id), r);
  }}
  const counts = new Map();
  for (const r of first.values()) counts.set(stageOf(r.round_type), (counts.get(stageOf(r.round_type)) || 0) + 1);
  const stages = [...counts].sort((a, b) => stageRank(a[0]) - stageRank(b[0]) || collator.compare(a[0], b[0]));
  return {{ stages, followOns: n - first.size }};
}}

function renderEntryStages(rounds, portfolio) {{
  const {{ stages, followOns }} = entryStages(rounds, portfolio);
  if (!stages.length) return;
  const fill = s => s === "Non précisé" ? "var(--border-strong)"
    : `color-mix(in srgb, currentColor ${{34 + 11 * Math.min(stageRank(s), 6)}}%, var(--bg))`;
  document.getElementById("entry-bar").innerHTML = stages.map(([s, n]) =>
    `<span style="flex: ${{n}} 1 0; background: ${{fill(s)}}" title="${{escapeHtml(s)}} · ${{n}}"></span>`).join("");
  document.getElementById("entry-legend").innerHTML = stages.map(([s, n]) =>
    `<div class="entry-row${{s === "Non précisé" ? " muted" : ""}}"><span><i class="entry-sw" style="background: ${{fill(s)}}"></i>${{escapeHtml(s)}}</span><b>${{n}}</b></div>`).join("");
  document.getElementById("entry-follow").textContent = followOns ? `+ ${{followOns}} tour${{followOns > 1 ? "s" : ""}} de suivi` : "";
  document.getElementById("entry-card").style.display = "block";
}}

function renderLogoDrop(data) {{
  if (!data.can_edit) return;  // the upload route re-checks edit mode server-side
  const zone = document.getElementById("inv-logo-drop");
  const img = zone.querySelector("img"), msg = zone.querySelector("span");
  const show = (url, bg) => {{
    if (!safeHttpUrl(url)) return;
    img.src = safeHttpUrl(url); img.hidden = false; img.classList.toggle("on-dark", bg === "dark");
  }};
  zone.hidden = false;
  show(data.logo_url, data.logo_bg);
  const send = async file => {{
    if (!file) return;
    msg.textContent = "Envoi…";
    try {{
      const r = await fetch(`/api/investor/${{encodeURIComponent(INVESTOR_SLUG)}}/logo`,
        {{ method: "POST", headers: {{ "Content-Type": file.type || "application/octet-stream" }}, body: file }});
      const payload = await r.json().catch(() => ({{}}));
      if (!r.ok) throw new Error(typeof payload.detail === "string" ? payload.detail : "Envoi impossible.");
      show(payload.logo_url, payload.logo_bg);
      msg.textContent = "Logo enregistré.";
    }} catch (e) {{ msg.textContent = e.message; }}
  }};
  zone.addEventListener("dragover", e => {{ e.preventDefault(); zone.classList.add("over"); }});
  zone.addEventListener("dragleave", () => zone.classList.remove("over"));
  zone.addEventListener("drop", e => {{ e.preventDefault(); zone.classList.remove("over"); send(e.dataTransfer.files[0]); }});
  zone.querySelector("input").addEventListener("change", e => send(e.target.files[0]));
}}

function renderPortfolioCrawl(data) {{
  const panel = document.getElementById("portfolio-crawl-panel");
  const control = document.getElementById("portfolio-crawl-control");
  if (!data.can_crawl_portfolio) return;
  control.hidden = false;
  const button = document.getElementById("portfolio-crawl-button");
  const status = document.getElementById("portfolio-crawl-status");
  const error = document.getElementById("portfolio-crawl-error");
  const preview = document.getElementById("portfolio-crawl-preview");
  const list = document.getElementById("portfolio-crawl-list");
  const accept = document.getElementById("portfolio-crawl-accept");
  const cancel = document.getElementById("portfolio-crawl-cancel");
  let crawlId = "";
  const showError = message => {{ error.textContent = message; error.hidden = !message; }};
  const setBusy = busy => {{ button.disabled = busy; button.setAttribute("aria-busy", String(busy)); }};
  const readResponse = async response => {{
    const payload = await response.json().catch(() => ({{}}));
    if (!response.ok) throw new Error(typeof payload.detail === "string" ? payload.detail : "Action impossible.");
    return payload;
  }};
  button.addEventListener("click", async () => {{
    panel.hidden = false; setBusy(true); showError(""); preview.hidden = true; status.textContent = "Crawl en cours…";
    try {{
      const payload = await fetch(`/api/investor/${{encodeURIComponent(INVESTOR_SLUG)}}/portfolio/crawl`, {{ method: "POST" }}).then(readResponse);
      crawlId = payload.crawl_id;
      const proposals = Array.isArray(payload.proposals) ? payload.proposals : [];
      const partial = payload.partial === true;
      list.innerHTML = proposals.map(proposal => {{
        const name = proposal.name || proposal.domain || proposal.url;
        const detail = proposal.domain || proposal.url;
        return `<label class="portfolio-crawl-choice"><input type="checkbox" data-crawl-url="${{escapeHtml(proposal.url)}}" checked><span>${{escapeHtml(name)}}</span><small>${{escapeHtml(detail)}}</small></label>`;
      }}).join("");
      preview.hidden = false;
      accept.disabled = !proposals.length;
      status.textContent = proposals.length
        ? `${{partial ? "Crawl partiel : " : ""}}${{proposals.length}} startup${{proposals.length > 1 ? "s" : ""}} candidate${{proposals.length > 1 ? "s" : ""}}.`
        : "Aucune nouvelle startup candidate.";
    }} catch (caught) {{
      showError(caught.message || "Crawl impossible."); status.textContent = "";
    }} finally {{ setBusy(false); }}
  }});
  accept.addEventListener("click", async () => {{
    const selected_urls = [...list.querySelectorAll("input[data-crawl-url]:checked")].map(input => input.dataset.crawlUrl);
    if (!selected_urls.length) {{ showError("Sélectionnez au moins une startup."); return; }}
    accept.disabled = true; cancel.disabled = true; showError(""); status.textContent = "Ajout en file…";
    try {{
      const payload = await fetch(`/api/investor/${{encodeURIComponent(INVESTOR_SLUG)}}/portfolio/accept`, {{
        method: "POST", headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ crawl_id: crawlId, selected_urls }})
      }}).then(readResponse);
      preview.hidden = true;
      const rejected = payload.rejected || [];
      status.textContent = `${{(payload.queued || []).length}} startup${{(payload.queued || []).length > 1 ? "s" : ""}} ajoutée${{(payload.queued || []).length > 1 ? "s" : ""}}.`
        + (rejected.length ? ` ${{rejected.length}} refusée${{rejected.length > 1 ? "s" : ""}} (${{rejected.map(r => r.domain || r.url).join(", ")}}).` : "");
    }} catch (caught) {{
      showError(caught.message || "Ajout impossible."); status.textContent = ""; accept.disabled = false;
    }} finally {{ cancel.disabled = false; }}
  }});
  cancel.addEventListener("click", () => {{ panel.hidden = true; preview.hidden = true; showError(""); status.textContent = ""; }});
}}

fetch("/api/investor/" + encodeURIComponent(INVESTOR_SLUG))
  .then(r => {{ if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); }})
  .then(render)
  .catch(() => {{ document.getElementById("inv-name").textContent = "Investisseur introuvable"; }});

function render(data) {{
  // A 'same' alias (investor_links.py): the server already serves the firm's data; move the URL to its page.
  if (data.redirect_slug && data.redirect_slug !== INVESTOR_SLUG) {{
    window.location.replace("/investor/" + encodeURIComponent(data.redirect_slug));
    return;
  }}
  document.getElementById("page-title").textContent = data.name;
  document.getElementById("inv-name").textContent = data.name;
  const thesis = typeof data.thesis === "string" ? data.thesis.trim() : "";
  if (thesis) {{
    document.getElementById("inv-thesis").textContent = stripEmDashes(thesis);
    document.getElementById("thesis-card").style.display = "block";
  }}

  if (data.type === "angel") document.body.classList.add("is-angel");

  if (data.type) {{
    const t = document.getElementById("inv-type");
    t.textContent = TYPE_LABELS[data.type] || data.type;
    t.style.display = "inline-block";
  }}

  const initial = (data.name || "?")[0].toUpperCase();
  if (safeHttpUrl(data.favicon_url)) {{
    const img = document.getElementById("inv-logo");
    img.src = safeHttpUrl(data.favicon_url);
    img.style.background = faviconBg(data);
    img.style.display = "block";
    img.onerror = () => {{ img.style.display = "none"; const d = document.getElementById("inv-logo-initial"); d.style.display = "flex"; d.textContent = initial; }};
  }} else {{
    const d = document.getElementById("inv-logo-initial");
    d.style.display = "flex";
    d.textContent = initial;
  }}

  if (data.parent) {{
    const p = data.parent;
    document.getElementById("inv-parent").innerHTML = "Fait partie de " + (p.slug
      ? `<a href="/investor/${{encodeURIComponent(p.slug)}}">${{escapeHtml(p.name)}}</a>`
      : `<b>${{escapeHtml(p.name)}}</b>`);
  }}
  if ((data.also_known_as || []).length) {{
    document.getElementById("inv-aka").textContent = "Aussi appelé : " + data.also_known_as.join(", ");
  }}
  if ((data.alias_contexts || []).length) {{
    document.getElementById("inv-context").innerHTML = data.alias_contexts.map(c => {{
      const title = c.title_text ? `<span>${{escapeHtml(stripEmDashes(c.title_text))}}</span>` : "";
      const startup = c.startup && c.startup.name
        ? (c.startup.domain ? `<a href="/startup/${{encodeURIComponent(c.startup.domain)}}">${{escapeHtml(c.startup.name)}}</a>` : `<span>${{escapeHtml(c.startup.name)}}</span>`)
        : "";
      return `<div><b>${{escapeHtml(c.alias_key || "Alias")}}</b>${{title ? " · " + title : ""}}${{startup ? " · Startup : " + startup : ""}}</div>`;
    }}).join("");
  }}
  if ((data.vehicles || []).length) {{
    document.getElementById("vehicles-card").style.display = "block";
    document.getElementById("vehicles-list").innerHTML = data.vehicles.map(v => {{
      const name = v.slug
        ? `<a class="veh-name" href="/investor/${{encodeURIComponent(v.slug)}}">${{escapeHtml(v.name)}}</a>`
        : `<span class="veh-name">${{escapeHtml(v.name)}}</span>`;
      return `<div class="veh-row">${{name}}<span class="veh-count">${{v.n_rounds}} levée${{v.n_rounds > 1 ? "s" : ""}}</span></div>`;
    }}).join("");
  }}

  if (safeHttpUrl(data.website)) {{
    const a = document.getElementById("inv-website-link");
    a.href = safeHttpUrl(data.website); a.style.display = "inline-flex";
  }}
  if (safeHttpUrl(data.linkedin_url)) {{
    const a = document.getElementById("inv-linkedin-link");
    a.href = safeHttpUrl(data.linkedin_url); a.style.display = "inline-flex";
  }}

  const rounds = Array.isArray(data.rounds) ? data.rounds : [];
  renderPortfolio(data.portfolio || [], data.exits || [], rounds);
  renderPortfolioCrawl(data);
  renderLogoDrop(data);
  renderKpis(data, rounds);
  const observedCount = Number(data.portfolio_observed_count);
  const linkedCount = Number(data.portfolio_linked_count);
  if (Number.isInteger(observedCount) && observedCount >= 0 && Number.isInteger(linkedCount) && linkedCount >= 0) {{
    const adminCounts = document.getElementById("portfolio-admin-counts");
    adminCounts.textContent = `(observées : ${{observedCount}}, liées : ${{linkedCount}})`;
    adminCounts.style.display = "inline";
  }}
  renderEntryStages(rounds, data.portfolio || []);

  // The API already drops undated site pages (investors.get_investor_page_data); no card when nothing is left.
  const news = Array.isArray(data.news) ? data.news : [];
  if (news.length) {{
    document.getElementById("news-card").style.display = "block";
    document.getElementById("news-list").innerHTML = news.map(n => {{
      const url = safeHttpUrl(n.url);
      const title = `${{escapeHtml(n.startup_name)}} · ${{escapeHtml(stripEmDashes(n.title))}}`;
      const meta = [n.publisher_host, n.published_date].filter(Boolean).map(escapeHtml).join(" · ");
      const inner = `${{title}}${{meta ? `<span class="news-meta">${{meta}}</span>` : ""}}`;
      return url
        ? `<a class="news-row" href="${{escapeHtml(url)}}" target="_blank" rel="noopener" title="${{escapeHtml(stripEmDashes(n.title))}}">${{inner}}</a>`
        : `<div class="news-row">${{inner}}</div>`;
    }}).join("");
  }}
}}
  </script>
</body>
</html>"""
