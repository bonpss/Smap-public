"""The investor page (/investor/{slug}, Julien, 2026-10-10): one investor's portfolio, thesis and latest
deals. Static markup + one JS fetch to /api/investor/{slug}, the same pattern the startup page
(web/templates/graph.py) uses for /api/graph/{domain} -- the slug goes into the placeholder AFTER the
template's own placeholders are resolved (web/routes/pages.py), so it can never inject one.

Layout: portfolio at left; investor details at right in a 30% side panel matching the startup fiche.
"""
from web.templates.brand import FAVICON_LINKS, LOGO_CSS, logo_link
from web.templates.search_match import ESCAPE_HTML_JS
from web.templates.theme import SECTOR_COLORS_JS, THEME_CSS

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
      height: 48px; background: var(--bg); border-bottom: 1px solid var(--border);
      display: flex; align-items: center; padding: 0 16px; gap: 14px; flex-shrink: 0;
    }}
{LOGO_CSS}    #topbar {{ --logo-h: 22px; --logo-shift: -1px; }}

    #inv-main {{ flex: 1; display: flex; overflow: hidden; min-height: 0; }}
    #portfolio-col {{ flex: 1 1 70%; min-width: 0; overflow-y: auto; padding: 24px 20px; }}
    #inv-panel {{ flex: 0 0 30%; min-width: 0; background: var(--bg); border-left: 1px solid var(--border);
      padding: 24px 20px; overflow-y: auto; display: flex; flex-direction: column; gap: 16px; }}
    @media (max-width: 768px) {{
      body {{ height: auto; min-height: 100vh; overflow: auto; }}
      #inv-main {{ display: flex; flex-direction: column; overflow: visible; }}
      #portfolio-col {{ order: 2; flex: none; overflow: visible; padding: 20px 16px; }}
      #inv-panel {{ order: 1; flex: none; width: 100%; overflow: visible; border-left: 0;
        border-bottom: 1px solid var(--border); padding: 20px 16px; }}
      /* An investor can have hundreds of rounds. Keep the portfolio reachable
         without hiding any investment: the timeline scrolls inside its section. */
      #rounds-list {{ max-height: 280px; overflow-y: auto; }}
      #news-list {{ max-height: 240px; overflow-y: auto; }}
    }}

    .col-title {{ font-size: 12px; font-weight: 700;
      color: var(--text-muted); margin-bottom: 12px; }}
    #portfolio-count {{ font-weight: 500; text-transform: none; letter-spacing: normal; }}
    .panel-section {{ border-top: 1px solid var(--border); padding-top: 16px; }}
    .portfolio-toolbar {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 16px; }}
    .portfolio-toolbar label {{ font-size: 12px; color: var(--text-muted); }}
    .portfolio-toolbar select {{ max-width: 100%; min-height: 34px; padding: 5px 9px; border: 1px solid var(--border-strong);
      border-radius: 8px; background: var(--bg); color: var(--text); font: inherit; font-size: 12px; }}
    .portfolio-toolbar select:focus-visible {{ outline: 2px solid var(--company); outline-offset: 2px; }}
    body.is-angel .portfolio-toolbar select:focus-visible {{ outline-color: var(--angel); }}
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
    /* LEFT: portfolio */
    #portfolio-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); gap: 10px; }}
    .co-card {{ background: var(--surface); border: 1px solid var(--border); border-left: 3px solid var(--company);
      border-radius: 12px; padding: 12px; display: block; transition: border-color 0.15s; }}
    .co-card:hover {{ border-color: var(--company-300); }}
    body.is-angel .co-card {{ border-left-color: var(--angel); }}
    body.is-angel .co-card:hover {{ border-color: rgba(var(--angel-rgb), 0.4); }}
    .co-logo {{ width: 32px; height: 32px; border-radius: 8px; object-fit: contain; margin-bottom: 8px;
      background: var(--text); border: 1px solid var(--border); padding: 4px; }}
    .co-logo-initial {{ width: 32px; height: 32px; border-radius: 8px; margin-bottom: 8px;
      display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: 13px;
      background: var(--company-100); color: var(--company-700); border: 1px solid rgba(var(--company-rgb), 0.25); }}
    body.is-angel .co-logo-initial {{ background: var(--angel-100); color: var(--angel-700); border-color: rgba(var(--angel-rgb), 0.25); }}
    .co-name {{ font-size: 13px; font-weight: 600; color: var(--text); margin-bottom: 4px;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .co-sector {{ font-size: 10.5px; font-weight: 600; color: var(--company-600);
      background: rgba(var(--company-rgb), 0.14); display: inline-block; padding: 2px 8px; border-radius: 999px; }}
    body.is-angel .co-sector {{ color: var(--angel-700); background: rgba(var(--angel-rgb), 0.14); }}
    #portfolio-empty {{ color: var(--text-faint); font-size: 13px; }}

    /* RIGHT: identity, thesis, deals, news */
    .inv-card {{ min-width: 0; }}
    #inv-head {{ display: flex; align-items: center; gap: 12px; margin-bottom: 10px; }}
    #portfolio-crawl-control {{ margin-left: auto; flex-shrink: 0; }}
    #inv-logo {{ width: 80px; height: 80px; border-radius: 12px; object-fit: contain;
      background: var(--text); border: 1px solid var(--border); padding: 14px; flex-shrink: 0; }}
    #inv-logo-initial {{ width: 80px; height: 80px; border-radius: 12px; display: none; flex-shrink: 0;
      align-items: center; justify-content: center; font-weight: 700; font-size: 32px;
      background: var(--investor-100); color: var(--investor-700); border: 1px solid rgba(var(--investor-rgb), 0.25); }}
    body.is-angel #inv-logo-initial {{ background: var(--angel-100); color: var(--angel-700); border-color: rgba(var(--angel-rgb), 0.25); }}
    #inv-name {{ font-size: 20px; font-weight: 700; color: var(--text); overflow-wrap: anywhere; }}
    #inv-type {{ display: inline-block; margin-top: 3px; font-size: 11px; font-weight: 600;
      padding: 2px 9px; border-radius: 999px; background: rgba(var(--investor-rgb), 0.14); color: var(--investor-700); }}
    body.is-angel #inv-type {{ background: rgba(var(--angel-rgb), 0.14); color: var(--angel-700); }}
    #inv-links {{ display: flex; gap: 8px; margin-top: 12px; }}
    .inv-link {{ display: inline-flex; align-items: center; justify-content: center; width: 34px; height: 34px;
      background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px; color: var(--text-muted);
      text-decoration: none; transition: background 0.15s, color 0.15s, border-color 0.15s; }}
    .inv-link:hover {{ background: var(--border); border-color: var(--border-strong); color: var(--text); }}
    #inv-linkedin-link:hover {{ color: var(--info); }}
    #inv-thesis {{ font-size: 13px; color: var(--text-muted); line-height: 1.6; }}
    #inv-thesis:empty::before {{ content: "Pas encore de thèse d'investissement renseignée."; color: var(--text-faint); }}
    #inv-sectors {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 12px; }}
    .inv-sector {{ font-size: 12px; color: var(--company-700); background: var(--company-100);
      border-radius: 20px; padding: 4px 10px; }}
    body.is-angel .inv-sector {{ color: var(--angel-700); background: var(--angel-100); }}

    .deal-row {{ display: flex; justify-content: space-between; align-items: center; gap: 10px;
      padding: 8px 0; border-bottom: 1px solid var(--border); font-size: 13px; }}
    .deal-row:last-child {{ border-bottom: none; }}
    .deal-name {{ color: var(--text); font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .deal-meta {{ display: flex; align-items: center; gap: 6px; flex-shrink: 0; }}
    @media (max-width: 1100px) {{ .deal-row {{ align-items: flex-start; flex-direction: column; }}
      .deal-meta {{ flex-wrap: wrap; }} }}
    .deal-round {{ font-size: 10.5px; font-weight: 700; color: var(--investor-700);
      background: rgba(var(--investor-rgb), 0.14); padding: 2px 8px; border-radius: 999px; white-space: nowrap; }}
    body.is-angel .deal-round {{ color: var(--angel-700); background: rgba(var(--angel-rgb), 0.14); }}
    .deal-lead {{ font-size: 10.5px; font-weight: 700; color: var(--investor); white-space: nowrap; }}
    body.is-angel .deal-lead {{ color: var(--angel); }}
    .deal-date {{ color: var(--text-muted); font-size: 12px; white-space: nowrap; }}
    #rounds-empty, #news-empty {{ color: var(--text-faint); font-size: 13px; }}

    /* investor_links.py (migration 043): subfund -> parent link, aliases, vehicles, "via" on a round */
    #inv-parent {{ font-size: 12.5px; color: var(--text-muted); margin: -2px 0 10px; }}
    #inv-parent a {{ color: var(--investor-700); font-weight: 600; text-decoration: none; }}
    body.is-angel #inv-parent a {{ color: var(--angel-700); }}
    #inv-parent a:hover {{ text-decoration: underline; }}
    #inv-aka {{ font-size: 12px; color: var(--text-faint); margin: -4px 0 10px; }}
    #inv-parent:empty, #inv-aka:empty, #inv-context:empty {{ display: none; }}
    #inv-context {{ font-size: 12.5px; color: var(--text-muted); margin: -4px 0 10px; display: grid; gap: 6px; }}
    #inv-context a {{ color: var(--investor-700); font-weight: 600; text-decoration: none; }}
    .deal-via {{ font-size: 10.5px; font-weight: 600; color: var(--text-muted); white-space: nowrap;
      background: var(--surface-2); border: 1px solid var(--border); padding: 1px 7px; border-radius: 999px; }}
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
  <div id="topbar">{logo_link("back")}</div>
  <div id="inv-main">
    <div id="portfolio-col">
      <div class="col-title">Portefeuille <span id="portfolio-count" aria-live="polite"></span> <span id="portfolio-admin-counts" aria-live="polite" style="display:none"></span></div>
      <div class="portfolio-toolbar" id="portfolio-toolbar" style="display:none">
        <label for="portfolio-status">Statut</label>
        <select id="portfolio-status"><option value="active">Actives</option><option value="exit">Exits</option><option value="all" selected>Toutes</option></select>
        <label for="portfolio-sort">Trier par</label>
        <select id="portfolio-sort"><option value="recent">Dernière levée</option><option value="name">Nom (A–Z)</option><option value="sector">Secteur (A–Z)</option></select>
        <label for="portfolio-sector">Secteur</label>
        <select id="portfolio-sector"><option value="">Tous les secteurs</option></select>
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
      <div id="portfolio-empty" style="display:none">Aucune startup du portefeuille n'est encore dans Kinn.</div>
      <div id="portfolio-filter-empty">Aucune startup dans ce secteur.</div>
    </div>
    <aside id="inv-panel" aria-label="Fiche investisseur">
      <div class="inv-card panel-section">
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
        <div id="inv-parent"></div>
        <div id="inv-aka"></div>
        <div id="inv-context"></div>
        <div id="inv-links">
          <a id="inv-website-link" class="inv-link" style="display:none" target="_blank" rel="noopener" aria-label="Site web" title="Site web"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg></a>
          <a id="inv-linkedin-link" class="inv-link" style="display:none" target="_blank" rel="noopener" aria-label="LinkedIn" title="LinkedIn"><svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor"><path d="M20.45 20.45h-3.55v-5.57c0-1.33-.03-3.04-1.85-3.04-1.85 0-2.14 1.45-2.14 2.94v5.67H9.36V9h3.41v1.56h.05c.48-.9 1.64-1.85 3.37-1.85 3.6 0 4.27 2.37 4.27 5.46v6.28zM5.34 7.43a2.06 2.06 0 1 1 0-4.12 2.06 2.06 0 0 1 0 4.12zM7.12 20.45H3.56V9h3.56v11.45zM22.22 0H1.77C.79 0 0 .77 0 1.73v20.54C0 23.23.79 24 1.77 24h20.45c.98 0 1.78-.77 1.78-1.73V1.73C24 .77 23.2 0 22.22 0z"/></svg></a>
        </div>
      </div>
      <div class="inv-card panel-section">
        <div class="col-title">Thèse du fonds</div>
        <div id="inv-thesis"></div>
        <div id="inv-sectors" aria-label="Secteurs du portefeuille"></div>
      </div>
      <div class="inv-card panel-section" id="vehicles-card" style="display:none">
        <div class="col-title">Véhicules et programmes</div>
        <div id="vehicles-list"></div>
      </div>
      <div class="inv-card panel-section">
        <div class="col-title">Derniers investissements</div>
        <div id="rounds-list"></div>
        <div id="rounds-empty" style="display:none">Aucun investissement confirmé pour l'instant.</div>
      </div>
      <div class="inv-card panel-section">
        <div class="col-title">Dernières news</div>
        <div id="news-list"></div>
        <div id="news-empty" style="display:none">Pas encore de news liées à cet investisseur.</div>
      </div>
    </aside>
  </div>

  <script>
{SECTOR_COLORS_JS}
{ESCAPE_HTML_JS}

const INVESTOR_SLUG = __INVESTOR_SLUG_JSON__;
const collator = new Intl.Collator("fr", {{ sensitivity: "base", numeric: true }});
function sectorsOf(co) {{ return Array.isArray(co.sectors) ? co.sectors.filter(s => typeof s === "string" && s.trim()) : []; }}
function safeHttpUrl(value) {{
  try {{ const u = new URL(value); return ["https:", "http:"].includes(u.protocol) ? u.href : ""; }}
  catch {{ return ""; }}
}}

function renderPortfolio(portfolio, exits) {{
  const grid = document.getElementById("portfolio-grid");
  const status = document.getElementById("portfolio-status");
  const sort = document.getElementById("portfolio-sort");
  const filter = document.getElementById("portfolio-sector");
  const exitIds = new Set((exits || []).map(e => e && e.target && e.target.id).filter(id => id != null).map(String));
  const sectors = [...new Set(portfolio.flatMap(sectorsOf))].sort(collator.compare);
  document.getElementById("inv-sectors").innerHTML = sectors.map(s => `<span class="inv-sector">${{escapeHtml(s)}}</span>`).join("");
  filter.replaceChildren(new Option("Tous les secteurs", ""), ...sectors.map(s => new Option(s, s)));
  if (!portfolio.length) {{
    document.getElementById("portfolio-empty").style.display = "block";
    return;
  }}
  document.getElementById("portfolio-toolbar").style.display = "flex";
  function update() {{
    const filtered = portfolio.filter(co => {{
      const isExit = exitIds.has(String(co.id));
      return (status.value === "all" || (status.value === "exit" ? isExit : !isExit))
        && (!filter.value || sectorsOf(co).includes(filter.value));
    }});
    const byName = (a, b) => collator.compare(a.name || "", b.name || "");
    filtered.sort((a, b) => {{
      if (sort.value === "name") return byName(a, b);
      if (sort.value === "sector") return collator.compare(sectorsOf(a)[0] || "", sectorsOf(b)[0] || "") || byName(a, b);
      // ISO dates sort lexically; absent dates always last, irrespective of the name.
      return (b.latest_round_date || "").localeCompare(a.latest_round_date || "") || byName(a, b);
    }});
    document.getElementById("portfolio-filter-empty").style.display = filtered.length ? "none" : "block";
    grid.innerHTML = filtered.map(co => {{
      const sector = sectorsOf(co)[0];
      const initial = escapeHtml((co.name || "?")[0].toUpperCase());
      const image = safeHttpUrl(co.flaticon_url);
      const logo = image
        ? `<img class="co-logo" src="${{escapeHtml(image)}}" style="background:${{faviconBg(co)}}" alt="">`
        : `<div class="co-logo-initial">${{initial}}</div>`;
      const link = co.domain ? `/startup/${{encodeURIComponent(co.domain)}}` : null;
      const body = `${{logo}}<div class="co-name" title="${{escapeHtml(co.name)}}">${{escapeHtml(co.name)}}</div>`
        + (sector ? `<span class="co-sector">${{escapeHtml(sector)}}</span>` : "")
        + (exitIds.has(String(co.id)) ? '<span class="exit-badge" data-exit="true">Exit</span>' : "");
      return link ? `<a class="co-card" href="${{escapeHtml(link)}}" style="text-decoration:none">${{body}}</a>` : `<div class="co-card">${{body}}</div>`;
    }}).join("");
    grid.querySelectorAll(".co-logo").forEach(img => img.addEventListener("error", () => {{
      const initial = document.createElement("div");
      initial.className = "co-logo-initial";
      initial.textContent = (img.closest(".co-card").querySelector(".co-name").textContent || "?")[0].toUpperCase();
      img.replaceWith(initial);
    }}, {{ once: true }}));
  }}
  status.addEventListener("change", update);
  sort.addEventListener("change", update);
  filter.addEventListener("change", update);
  update();
}}

function renderPortfolioCrawl(data) {{
  const panel = document.getElementById("portfolio-crawl-panel");
  const control = document.getElementById("portfolio-crawl-control");
  if (!data.can_crawl_portfolio) return;
  panel.hidden = false;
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
    setBusy(true); showError(""); preview.hidden = true; status.textContent = "Crawl en cours…";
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
  cancel.addEventListener("click", () => {{ preview.hidden = true; showError(""); status.textContent = ""; }});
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
  document.getElementById("inv-thesis").textContent = data.thesis || "";

  if (data.type === "angel") document.body.classList.add("is-angel");

  if (data.type) {{
    const t = document.getElementById("inv-type");
    t.textContent = data.type;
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
      const title = c.title_text ? `<span>${{escapeHtml(c.title_text)}}</span>` : "";
      const startup = c.startup && c.startup.name
        ? (c.startup.domain ? `<a href="/startup/${{encodeURIComponent(c.startup.domain)}}">${{escapeHtml(c.startup.name)}}</a>` : `<span>${{escapeHtml(c.startup.name)}}</span>`)
        : "";
      return `<div><b>${{escapeHtml(c.alias_key || "Alias")}}</b>${{title ? " — " + title : ""}}${{startup ? " · Startup : " + startup : ""}}</div>`;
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

  renderPortfolio(data.portfolio || [], data.exits || []);
  renderPortfolioCrawl(data);
  const portfolioCount = Number.isInteger(Number(data.portfolio_count))
    ? Number(data.portfolio_count) : (data.portfolio || []).length;
  document.getElementById("portfolio-count").textContent = `(${{portfolioCount}} startup${{portfolioCount > 1 ? "s" : ""}})`;
  const observedCount = Number(data.portfolio_observed_count);
  const linkedCount = Number(data.portfolio_linked_count);
  if (Number.isInteger(observedCount) && observedCount >= 0 && Number.isInteger(linkedCount) && linkedCount >= 0) {{
    const adminCounts = document.getElementById("portfolio-admin-counts");
    adminCounts.textContent = `(observées : ${{observedCount}}, liées : ${{linkedCount}})`;
    adminCounts.style.display = "inline";
  }}

  const roundsList = document.getElementById("rounds-list");
  if (!data.rounds.length) {{
    document.getElementById("rounds-empty").style.display = "block";
  }} else {{
    roundsList.innerHTML = data.rounds.map(r => `<div class="deal-row">
        <span class="deal-name">${{escapeHtml(r.startup.name)}}</span>
        <span class="deal-meta">
          ${{r.via ? `<span class="deal-via">via ${{escapeHtml(r.via)}}</span>` : ''}}
          ${{r.is_lead ? '<span class="deal-lead">Lead</span>' : ''}}
          <span class="deal-round">${{escapeHtml(r.round_type)}}</span>
          <span class="deal-date">${{escapeHtml(r.announced_date || "")}}</span>
        </span>
      </div>`).join("");
  }}


  const newsList = document.getElementById("news-list");
  if (!data.news.length) {{
    document.getElementById("news-empty").style.display = "block";
  }} else {{
    newsList.innerHTML = data.news.map(n => {{
      const url = safeHttpUrl(n.url);
      const title = `${{escapeHtml(n.startup_name)}} \\u2014 ${{escapeHtml(n.title)}}`;
      return `<div class="deal-row">${{url
        ? `<a class="deal-name" href="${{escapeHtml(url)}}" target="_blank" rel="noopener" title="${{escapeHtml(n.title)}}">${{title}}</a>`
        : `<span class="deal-name">${{title}}</span>`}}
        <span class="deal-meta">
          <span class="deal-date">${{escapeHtml(n.published_date || "")}}</span>
        </span>
      </div>`;
    }}).join("");
  }}
}}
  </script>
</body>
</html>"""
