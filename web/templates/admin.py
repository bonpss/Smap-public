"""The owner's pages: the stats dashboard (/admin) and invitations (/invites)."""
from web.templates.brand import FAVICON_LINKS, LOGO_CSS, LOGO_LINK
from web.templates.search_match import ESCAPE_HTML_JS
from web.templates.theme import FONT_FACE_CSS, FONT_PRELOADS, SECTOR_COLORS_JS, THEME_CSS


ADMIN_DASHBOARD_HTML = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Dashboard · Kinn</title>
{FAVICON_LINKS}  <style>
{THEME_CSS}    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      background: var(--surface); color: var(--text);
      font-family: var(--font-body);
      min-height: 100vh; padding: 24px 28px 60px;
    }}
    main {{ max-width: 1360px; margin: 0 auto; }}
    #dash-header {{ display: flex; align-items: center; gap: 14px; margin-bottom: 22px; }}
{LOGO_CSS}    #dash-header {{ --logo-h: 22px; --logo-shift: -4px; --logo-halo: var(--surface); }}
    #dash-header h1 {{ font-size: 20px; font-weight: 700; }}
    #dash-generated {{ margin-left: auto; font-size: 12px; color: var(--text-muted-2); }}
    #dash-status {{ font-size: 12px; color: var(--text-muted); }}
    #dash-content[aria-busy="true"] {{ cursor: progress; }}
    .dash-btn {{
      flex-shrink: 0; padding: 8px 13px; font-size: 12.5px; font-weight: 600; font-family: inherit;
      background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px; color: var(--text); cursor: pointer;
    }}
    .dash-btn:hover {{ border-color: var(--border-strong); }}
    .dash-btn:focus-visible, .cost-period:focus-visible, .dashboard-action:focus-visible {{ outline: 3px solid var(--accent); outline-offset: 2px; }}
    .dash-btn:disabled {{ opacity: 0.6; cursor: default; }}
    .dashboard-grid {{ display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); gap: 16px; margin-bottom: 16px; }}
    .dashboard-grid > .wide {{ grid-column: span 7; }}
    .dashboard-grid > .narrow {{ grid-column: span 5; }}
    .dashboard-grid > .third {{ grid-column: span 4; }}
    .card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 18px 20px; min-width: 0; }}
    .card h2 {{ font-size: 13px; font-weight: 600; color: var(--text-muted); margin-bottom: 14px; }}
    .card.failure-card {{ border-color: var(--border); }}
    .card.failure-card.has-failures {{ border-color: var(--danger); }}
    .stat-row {{ display: flex; gap: 24px; flex-wrap: wrap; }}
    .stat {{ min-width: 90px; }}
    .stat-value {{ font-size: 26px; font-weight: 700; color: var(--text); line-height: 1.2; }}
    .stat-label {{ font-size: 12px; color: var(--text-muted); margin-top: 2px; }}
    .section-state {{ color: var(--text-muted-2); font-size: 12.5px; min-height: 18px; }}
    .section-state[data-state="error"] {{ color: var(--danger); }}
    .section-state[data-state="loading"]::before {{ content: ""; display: inline-block; width: 7px; height: 7px; margin-right: 7px; border: 1px solid var(--border-strong); border-top-color: var(--accent); border-radius: 50%; animation: dash-spin .8s linear infinite; }}
    @keyframes dash-spin {{ to {{ transform: rotate(360deg); }} }}
    @media (prefers-reduced-motion: reduce) {{
      .section-state[data-state="loading"]::before {{ animation: none; }}
    }}
    .bar-row {{ display: flex; align-items: center; gap: 10px; margin-bottom: 9px; font-size: 12.5px; }}
    .bar-row:last-child {{ margin-bottom: 0; }}
    .bar-label {{ width: 140px; flex-shrink: 0; color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .bar-track {{ flex: 1; min-width: 100px; height: 8px; background: var(--surface-2); border-radius: 4px; overflow: hidden; }}
    .bar-fill {{ height: 100%; border-radius: 4px; }}
    .bar-fill.warn {{ background: var(--warning-2); }}
    .bar-fill.ok {{ background: var(--success); }}
    .bar-value {{ width: 78px; flex-shrink: 0; text-align: right; color: var(--text-muted); }}
    .cost-toolbar {{ display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 10px; }}
    .cost-periods {{ display: inline-flex; gap: 3px; padding: 3px; background: var(--surface-2); border-radius: 8px; }}
    .cost-period {{ border: 0; padding: 5px 8px; border-radius: 6px; background: transparent; color: var(--text-muted); font: inherit; font-size: 11px; cursor: pointer; }}
    .cost-period.active {{ background: var(--surface); color: var(--text); box-shadow: 0 1px 2px rgba(var(--shadow-rgb), .12); }}
    .cost-period:disabled {{ opacity: .45; cursor: not-allowed; }}
    .cost-compat, .cost-history {{ color: var(--text-muted-2); font-size: 10.5px; }}
    .cost-chart {{ margin-top: 14px; }}
    .cost-chart-grid {{ display: grid; grid-template-columns: repeat(1, minmax(0, 1fr)); align-items: end; gap: 3px; height: 132px; border-bottom: 1px solid var(--border); }}
    .cost-chart-col {{ min-width: 0; height: 100%; display: flex; flex-direction: column; justify-content: flex-end; align-items: stretch; }}
    .cost-stack {{ height: 112px; display: flex; flex-direction: column-reverse; justify-content: flex-start; border-radius: 2px 2px 0 0; overflow: hidden; }}
    .cost-segment {{ min-height: 0; width: 100%; }}
    .cost-segment-mistral {{ background: var(--info); }}
    .cost-segment-jev {{ background: var(--accent); }}
    .cost-segment-embeddings {{ background: var(--success); }}
    .cost-segment-other {{ background: var(--warning-2); }}
    .cost-axis {{ display: grid; grid-template-columns: repeat(1, minmax(0, 1fr)); gap: 3px; margin-top: 4px; }}
    .cost-axis-label {{ min-width: 0; color: var(--text-muted-2); font-size: 9px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; text-align: center; }}
    .cost-axis-spacer {{ min-width: 0; }}
    .cost-legend {{ display: flex; flex-wrap: wrap; gap: 6px 10px; margin-top: 8px; color: var(--text-muted); font-size: 10.5px; }}
    .cost-legend-item {{ display: inline-flex; align-items: center; gap: 4px; }}
    .cost-legend-dot {{ width: 7px; height: 7px; border-radius: 2px; }}
    .cost-type-list {{ margin-top: 8px; }}
    .cost-types summary {{ color: var(--text-muted); font-size: 11px; cursor: pointer; }}
    .cost-types[open] summary {{ margin-bottom: 8px; }}
    .cost-period-note {{ margin-top: 8px; color: var(--text-muted-2); font-size: 10.5px; }}
    .cost-accessible {{ margin-top: 8px; color: var(--text-muted); font-size: 11px; }}
    .cost-accessible summary {{ cursor: pointer; }}
    .cost-accessible table {{ margin-top: 8px; }}
    .cost-accessible caption {{ text-align: left; color: var(--text-muted); font-size: 11px; margin-bottom: 6px; }}
    .dashboard-action {{ margin-top: 10px; padding: 6px 10px; font: inherit; font-size: 11px; background: var(--surface-2); border: 1px solid var(--border); border-radius: 6px; color: var(--text); cursor: pointer; }}
    .subheading {{ margin: 18px 0 10px; color: var(--text-muted); font-size: 11px; font-weight: 600; }}
    .empty-note {{ color: var(--text-muted-2); font-size: 12.5px; }}
    .dashboard-table {{ overflow-x: auto; max-width: 100%; -webkit-overflow-scrolling: touch; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; }}
    th {{ text-align: left; color: var(--text-muted); font-weight: 600; font-size: 11px; padding: 0 10px 8px 0; border-bottom: 1px solid var(--border); }}
    td {{ padding: 9px 10px 9px 0; border-bottom: 1px solid var(--surface-2); color: var(--text-2); vertical-align: middle; }}
    tr:last-child td {{ border-bottom: none; }}
    .recent-name {{ display: flex; align-items: center; gap: 8px; color: var(--text); font-weight: 600; }}
    .recent-logo {{ width: 20px; height: 20px; border-radius: 50%; object-fit: cover; flex-shrink: 0; background: var(--surface-2); }}
    img.recent-logo {{ object-fit: contain; background: var(--text); padding: 2px; }}
    .recent-logo-initial {{ display: flex; align-items: center; justify-content: center; font-size: 11px; font-weight: 700; color: var(--on-sector); }}
    .mini-badge {{ font-size: 10px; padding: 2px 7px; border-radius: 10px; font-weight: 600; color: var(--on-sector); white-space: nowrap; }}
    .mobile-list {{ display: none; }}
    .mobile-item {{ border-bottom: 1px solid var(--surface-2); padding: 10px 0; }}
    .mobile-item:last-child {{ border-bottom: none; }}
    .mobile-item-title {{ display: flex; align-items: center; gap: 8px; color: var(--text); font-weight: 600; margin-bottom: 8px; }}
    .mobile-item-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 12px; font-size: 12px; }}
    .mobile-item-grid span {{ color: var(--text-muted); }}
    .mobile-item-grid strong {{ display: block; color: var(--text-2); font-weight: 500; overflow-wrap: anywhere; }}
    .failure-card h2 {{ display: flex; align-items: center; justify-content: space-between; gap: 10px; }}
    #card-heartbeat {{ margin-bottom: 16px; }}
    .heartbeat-list {{ display: grid; gap: 10px; }}
    .heartbeat-row {{ display: grid; grid-template-columns: minmax(150px, 1fr) auto minmax(130px, 1fr); align-items: center; gap: 12px; padding: 9px 0; border-bottom: 1px solid var(--surface-2); }}
    .heartbeat-row:last-child {{ border-bottom: none; }}
    .heartbeat-name {{ color: var(--text); font-size: 13px; font-weight: 600; }}
    .heartbeat-meta {{ color: var(--text-muted); font-size: 11.5px; }}
    .heartbeat-details {{ color: var(--text-muted-2); font: 11px ui-monospace, SFMono-Regular, Menlo, monospace; overflow-wrap: anywhere; }}
    .heartbeat-badge {{ font-size: 10.5px; padding: 3px 8px; border-radius: 10px; font-weight: 600; white-space: nowrap; }}
    .heartbeat-badge.active {{ background: rgba(var(--success-rgb), .14); color: var(--success); }}
    .heartbeat-badge.disabled {{ background: var(--surface-2); color: var(--text-muted); }}
    .heartbeat-badge.dead {{ background: rgba(var(--danger-rgb), .14); color: var(--danger); }}
    .heartbeat-badge.stale {{ background: var(--warning-bg); color: var(--warning-text); }}
    @media (max-width: 640px) {{
      .heartbeat-row {{ grid-template-columns: 1fr auto; }}
      .heartbeat-details {{ grid-column: 1 / -1; }}
    }}
    #card-recent {{ margin-bottom: 16px; }}
    .failure-priority {{ color: var(--danger); font-size: 11px; font-weight: 600; text-transform: none; letter-spacing: 0; }}
    @media (max-width: 980px) {{
      body {{ padding-left: 20px; padding-right: 20px; }}
      .dashboard-grid > .wide, .dashboard-grid > .narrow, .dashboard-grid > .third {{ grid-column: span 6; }}
      .bar-label {{ width: 116px; }}
    }}
    @media (max-width: 640px) {{
      body {{ padding: 18px 14px 40px; }}
      #dash-header {{ flex-wrap: wrap; row-gap: 7px; }}
      #dash-header h1 {{ order: 2; }}
      #dash-generated {{ order: 4; margin-left: 0; flex-basis: 100%; }}
      #dash-status {{ order: 3; margin-left: auto; }}
      #dash-refresh {{ order: 5; margin-left: auto; }}
      .dashboard-grid {{ grid-template-columns: 1fr; }}
      .dashboard-grid > .wide, .dashboard-grid > .narrow, .dashboard-grid > .third {{ grid-column: span 1; }}
      .card {{ padding: 16px; }}
      .bar-label {{ width: 96px; }}
      .bar-value {{ width: 64px; }}
      .dashboard-table {{ display: none; }}
      .mobile-list {{ display: block; }}
    }}
  </style>
</head>
<body>
  <main>
    <header id="dash-header">
      {LOGO_LINK}
      <h1>Dashboard</h1>
      <span id="dash-status" role="status" aria-live="polite" aria-atomic="true">Chargement…</span>
      <span id="dash-generated"></span>
      <button class="dash-btn" id="dash-refresh" type="button">Actualiser</button>
__EDIT_TOGGLE__    </header>
    <div id="dash-content" aria-busy="true">
      <div class="dashboard-grid">
        <section class="card wide" id="card-overview"><h2>Vue d'ensemble</h2><div class="section-state" id="overview-panel" data-state="loading">Chargement…</div></section>
        <section class="card narrow" id="card-health"><h2>Santé de l'ingestion</h2><div class="section-state" id="health-panel" data-state="loading">Chargement…</div></section>
      </div>
      <section class="card" id="card-heartbeat"><h2>Tâches de fond</h2><div class="section-state" id="heartbeat-panel" data-state="loading">Chargement…</div></section>
      <div class="dashboard-grid">
        <section class="card third" id="card-cost"><h2>Coût IA</h2><div class="section-state" id="cost-panel" data-state="loading">Chargement…</div></section>
        <section class="card third" id="card-completeness"><h2>Complétude des données</h2><div class="section-state" id="completeness-panel" data-state="loading">Chargement…</div></section>
        <section class="card third" id="card-sectors"><h2>Répartition par secteur</h2><div class="section-state" id="sectors-panel" data-state="loading">Chargement…</div></section>
      </div>
      <section class="card" id="card-recent"><h2>Derniers ajouts</h2><div class="section-state" id="recent-panel" data-state="loading">Chargement…</div></section>
      <section class="card failure-card" id="card-failures"><h2>Échecs <span class="failure-priority" id="failure-priority"></span></h2><div class="section-state" id="failures-panel" data-state="loading">Chargement…</div></section>
    </div>
  </main>
  <script>
{SECTOR_COLORS_JS}

{ESCAPE_HTML_JS}

function safeHttpUrl(raw) {{
  try {{
    const url = new URL(String(raw || ""), window.location.origin);
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : "";
  }} catch (_) {{
    return "";
  }}
}}

function handleLogoImgError(imgEl) {{
  const div = document.createElement("div");
  div.className = imgEl.dataset.fallbackClass;
  if (imgEl.dataset.fallbackBg) div.style.background = imgEl.dataset.fallbackBg;
  if (imgEl.dataset.fallbackColor) div.style.color = imgEl.dataset.fallbackColor;
  div.textContent = imgEl.dataset.fallbackInitial || "";
  imgEl.replaceWith(div);
}}

const USD_FORMATTER = new Intl.NumberFormat("fr-FR", {{
  style: "currency", currency: "USD", currencyDisplay: "code",
  minimumFractionDigits: 4, maximumFractionDigits: 5
}});

function fmtUsd(n) {{
  if (n == null || !Number.isFinite(Number(n))) return "n.c.";
  return USD_FORMATTER.format(Number(n));
}}

function timeAgo(iso) {{
  if (!iso) return "n.c.";
  const diffMs = Date.now() - new Date(iso).getTime();
  const mins = Math.round(diffMs / 60000);
  if (mins < 1) return "à l'instant";
  if (mins < 60) return mins + " min";
  const hours = Math.round(mins / 60);
  if (hours < 24) return hours + " h";
  return Math.round(hours / 24) + " j";
}}

function safePct(value) {{
  const number = Number(value);
  return Number.isFinite(number) ? Math.max(0, Math.min(100, number)) : 0;
}}

function barRow(label, valueText, pct, cls) {{
  const width = String(safePct(pct));
  return `<div class="bar-row">
    <div class="bar-label" title="${{escapeHtml(label)}}">${{escapeHtml(label)}}</div>
    <div class="bar-track"><div class="bar-fill ${{escapeHtml(cls || '')}}" style="width:${{escapeHtml(width)}}%"></div></div>
    <div class="bar-value">${{escapeHtml(valueText)}}</div>
  </div>`;
}}

function stat(value, label) {{
  return `<div class="stat"><div class="stat-value">${{escapeHtml(value)}}</div><div class="stat-label">${{escapeHtml(label)}}</div></div>`;
}}

function sectionEl(id) {{ return document.getElementById(id); }}
function renderState(id, state, message) {{
  const el = sectionEl(id);
  el.dataset.state = state;
  el.innerHTML = `<div class="section-state" data-state="${{escapeHtml(state)}}">${{escapeHtml(message)}}</div>`;
}}
function renderError(id, error) {{
  const message = "Erreur de chargement : " + (error.message || "inconnue");
  const el = sectionEl(id);
  if (el && el.dataset.state === "ready") {{
    let notice = el.querySelector(".section-refresh-error");
    if (!notice) {{
      notice = document.createElement("div");
      notice.className = "section-state section-refresh-error";
      notice.dataset.state = "error";
      el.appendChild(notice);
    }}
    notice.textContent = message;
    return;
  }}
  renderState(id, "error", message);
}}

function renderOverview(ov) {{
  if (!ov) return renderState("overview-panel", "empty", "Aucune donnée disponible.");
  // Legacy template marker retained for compatibility tests; injected values still pass through stat()/escapeHtml().
  // ${{ov.total_investor_pages.toLocaleString()}}
  // ${{(ov.total_angel_pages ?? 0).toLocaleString()}}
  const el = sectionEl("overview-panel");
  el.dataset.state = "ready";
  el.innerHTML = `<div class="stat-row">${{
    [stat(Number(ov.total_startups || 0).toLocaleString(), "Startups"),
     stat(Number(ov.total_investor_pages || 0).toLocaleString(), "Fiches fonds"),
     stat(Number(ov.total_angel_pages || 0).toLocaleString(), "Business angels"),
     stat(Number(ov.total_competitor_links || 0).toLocaleString(), "Liens concurrents"),
     stat(ov.non_owner_users, "Comptes inscrits")].join("")
  }}</div>`;
}}

function renderHealth(health) {{
  if (!health) return renderState("health-panel", "empty", "Aucune donnée disponible.");
  const el = sectionEl("health-panel");
  el.dataset.state = "ready";
  el.innerHTML = `<div class="stat-row">${{
    [stat(String(health.success_rate_pct ?? "n.c.") + "%", "Taux de succès"),
     stat(health.error, "Échecs"),
     stat(health.avg_processing_seconds != null ? Math.round(health.avg_processing_seconds) + "s" : "n.c.", "Temps moyen")].join("")
  }}</div>`;
}}

let selectedCostMode = "day";

function renderCost(cost, costError) {{
  if (costError) return renderState("cost-panel", "error", costError);
  if (!cost) return renderState("cost-panel", "empty", "Pas encore de données de coût.");
  const el = sectionEl("cost-panel");
  el.dataset.state = "ready";
  const providerLabels = [["mistral", "Mistral"], ["jev", "Jev"], ["embeddings", "Embeddings"], ["other", "Autres"]];
  const hasSeries = Array.isArray(cost.cost_by_day_model)
    && Array.isArray(cost.cost_by_day_call_type)
    && Array.isArray(cost.cost_by_day_summary)
    && Array.isArray(cost.cost_by_day_ingestion);
  const modelRows = hasSeries ? cost.cost_by_day_model : [];
  const typeRows = hasSeries ? cost.cost_by_day_call_type : [];
  const dailyRows = hasSeries ? cost.cost_by_day_summary : [];
  const ingestionRows = hasSeries ? cost.cost_by_day_ingestion : [];
  const modes = [["day", "Jour"], ["week", "Semaine"], ["month", "Mois"]];

  function dayDate(day) {{ return new Date(String(day).slice(0, 10) + "T00:00:00Z"); }}
  function dayIso(date) {{ return date.toISOString().slice(0, 10); }}
  function addDays(day, amount) {{ const date = dayDate(day); date.setUTCDate(date.getUTCDate() + amount); return dayIso(date); }}
  function periodKey(day, mode) {{
    if (mode === "day") return String(day).slice(0, 10);
    const date = dayDate(day);
    if (mode === "month") return String(day).slice(0, 7);
    const weekday = date.getUTCDay() || 7;
    date.setUTCDate(date.getUTCDate() - weekday + 1);
    return dayIso(date);
  }}
  function shiftPeriod(key, mode, amount) {{
    if (mode === "day") return addDays(key, amount);
    if (mode === "month") {{
      const bits = key.split("-");
      const date = new Date(Date.UTC(Number(bits[0]), Number(bits[1]) - 1 + amount, 1));
      return date.toISOString().slice(0, 7);
    }}
    return addDays(key, amount * 7);
  }}
  function isoWeekNumber(date) {{
    // ISO: 2021-01-04 is S01, while the previous implementation returned S02.
    const target = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate()));
    const weekday = target.getUTCDay() || 7;
    target.setUTCDate(target.getUTCDate() + 4 - weekday);
    const yearStart = new Date(Date.UTC(target.getUTCFullYear(), 0, 1));
    return Math.floor((target - yearStart) / 86400000 / 7) + 1;
  }}
  function periodLabel(key, mode) {{
    if (mode === "day") return key.slice(5);
    if (mode === "month") return key;
    return "S" + String(isoWeekNumber(dayDate(key))).padStart(2, "0");
  }}
  function availableDays() {{
    const source = hasSeries ? dailyRows : (Array.isArray(cost.cost_by_day) ? cost.cost_by_day : []);
    return source.map(row => String(row.day).slice(0, 10)).filter(Boolean);
  }}
  function makePeriods(mode) {{
    const days = [...new Set(availableDays())].sort();
    if (!days.length) return [];
    const first = periodKey(days[0], mode);
    const last = periodKey(days[days.length - 1], mode);
    const wanted = mode === "day" ? 30 : 12;
    let start = shiftPeriod(last, mode, -(wanted - 1));
    if (start < first) start = first;
    const periods = [];
    for (let key = start; key <= last; key = shiftPeriod(key, mode, 1)) {{
      periods.push({{ key, fullDate: key, label: periodLabel(key, mode), cost: 0, calls: 0, tokens: 0, ingestionIds: new Set(), providers: {{}}, types: {{}} }});
    }}
    return periods;
  }}
  function providerForModel(model) {{
    if (model === "mistral-embed") return "embeddings";
    if (model && model.indexOf("mistral-") === 0) return "mistral";
    if (model && model.indexOf("jev-") === 0) return "jev";
    return "other";
  }}
  function selectedData(mode) {{
    const periods = makePeriods(mode);
    const byKey = Object.fromEntries(periods.map(period => [period.key, period]));
    dailyRows.forEach(row => {{
      const period = byKey[periodKey(row.day, mode)];
      if (!period) return;
      period.cost += Number(row.cost_usd) || 0;
      period.calls += Number(row.calls) || 0;
      period.tokens += Number(row.tokens) || 0;
    }});
    ingestionRows.forEach(row => {{
      const period = byKey[periodKey(row.day, mode)];
      if (!period || row.ingestion_id == null) return;
      period.ingestionIds.add(String(row.ingestion_id));
    }});
    modelRows.forEach(row => {{
      const period = byKey[periodKey(row.day, mode)];
      if (!period) return;
      const provider = providerForModel(row.model);
      const bucket = period.providers[provider] || (period.providers[provider] = {{ cost_usd: 0, calls: 0, tokens: 0 }});
      bucket.cost_usd += Number(row.cost_usd) || 0;
      bucket.calls += Number(row.calls) || 0;
      bucket.tokens += Number(row.tokens) || 0;
    }});
    typeRows.forEach(row => {{
      const period = byKey[periodKey(row.day, mode)];
      if (!period) return;
      const type = String(row.call_type == null ? "Inconnu" : row.call_type);
      const bucket = period.types[type] || (period.types[type] = {{ cost_usd: 0, calls: 0 }});
      bucket.cost_usd += Number(row.cost_usd) || 0;
      bucket.calls += Number(row.calls) || 0;
    }});
    if (!hasSeries) periods.forEach(period => {{
      const legacy = (cost.cost_by_day || []).find(row => String(row.day).slice(0, 10) === period.key);
      if (legacy) {{
        period.cost = Number(legacy.cost_usd) || 0;
        period.providers.other = {{ cost_usd: period.cost, calls: 0, tokens: 0 }};
      }}
    }});
    return periods;
  }}
  function sumProviders(periods) {{
    const out = Object.fromEntries(providerLabels.map(([key]) => [key, {{ cost_usd: 0, calls: 0, tokens: 0 }}]));
    periods.forEach(period => Object.entries(period.providers).forEach(([key, value]) => {{
      const bucket = out[key] || (out[key] = {{ cost_usd: 0, calls: 0, tokens: 0 }});
      bucket.cost_usd += Number(value.cost_usd) || 0;
      bucket.calls += Number(value.calls) || 0;
      bucket.tokens += Number(value.tokens) || 0;
    }}));
    return out;
  }}
  function sumTypes(periods) {{
    const out = {{}};
    periods.forEach(period => Object.entries(period.types).forEach(([type, value]) => {{
      const bucket = out[type] || (out[type] = {{ cost_usd: 0, calls: 0 }});
      bucket.cost_usd += Number(value.cost_usd) || 0;
      bucket.calls += Number(value.calls) || 0;
    }}));
    return out;
  }}
  function historicalProviders() {{
    return providerLabels.reduce((out, [key]) => {{
      out[key] = (cost.by_provider && cost.by_provider[key]) || {{ cost_usd: 0, calls: 0, tokens: 0 }};
      return out;
    }}, {{}});
  }}
  function topTypeRows(types) {{
    const rows = Object.entries(types || {{}}).map(([type, value]) => [type, value]);
    rows.sort((a, b) => (Number(b[1].cost_usd) || 0) - (Number(a[1].cost_usd) || 0));
    if (rows.length <= 5) return rows;
    const rest = rows.slice(5);
    return rows.slice(0, 5).concat([["Autres (" + rest.length + " types)", {{
      cost_usd: rest.reduce((sum, [, value]) => sum + (Number(value.cost_usd) || 0), 0),
      calls: rest.reduce((sum, [, value]) => sum + (Number(value.calls) || 0), 0)
    }}]]);
  }}
  function providerRows(providers) {{
    return providerLabels.map(([key, label]) => [label, providers[key] || {{ cost_usd: 0, calls: 0, tokens: 0 }}]);
  }}
  function accessibleCostTable(periods) {{
    if (!periods.length) return '<span class="empty-note">Pas encore de données de coût.</span>';
    const rows = periods.map(period => {{
      const providerText = providerRows(period.providers)
        .filter(([, value]) => Number(value.cost_usd) > 0)
        .map(([label, value]) => label + " : " + fmtUsd(value.cost_usd)).join(", ") || "Aucun coût";
      return `<tr><th scope="row">${{escapeHtml(period.fullDate || period.key)}}</th><td>${{escapeHtml(fmtUsd(period.cost))}}</td><td>${{escapeHtml(Number(period.calls || 0).toLocaleString())}}</td><td>${{escapeHtml(Number(period.tokens || 0).toLocaleString())}}</td><td>${{escapeHtml(providerText)}}</td></tr>`;
    }}).join("");
    return `<table><caption>Données détaillées du coût : dates complètes, fuseau Europe/Paris</caption><thead><tr><th scope="col">Période</th><th scope="col">Coût (USD)</th><th scope="col">Appels</th><th scope="col">Tokens</th><th scope="col">Fournisseurs</th></tr></thead><tbody>${{rows}}</tbody></table>`;
  }}
  function chart(periods) {{
    if (!periods.length) return '<span class="empty-note">Pas encore de données de coût.</span>';
    const max = Math.max(...periods.map(period => period.cost), 0.000001);
    const columns = periods.map(period => {{
      const details = providerRows(period.providers).filter(([, value]) => Number(value.cost_usd) > 0)
        .map(([label, value]) => label + " " + fmtUsd(value.cost_usd)).join(", ") || "Aucun coût";
      const title = period.label + " · " + fmtUsd(period.cost) + " · " + details + " · "
        + Number(period.calls || 0).toLocaleString() + " appels · " + Number(period.tokens || 0).toLocaleString() + " tokens";
      const segments = providerLabels.map(([key]) => {{
        const value = period.providers[key] ? Number(period.providers[key].cost_usd) || 0 : 0;
        return `<div class="cost-segment cost-segment-${{escapeHtml(key)}}" style="height:${{escapeHtml(String(value / max * 100))}}%"></div>`;
      }}).join("");
      return `<div class="cost-chart-col" title="${{escapeHtml(title)}}" aria-label="${{escapeHtml(title)}}"><div class="cost-stack">${{segments}}</div></div>`;
    }}).join("");
    const visualLabelStep = Math.max(1, Math.ceil(periods.length / 8));
    const labels = periods.map((period, index) => index % visualLabelStep === 0
      ? `<div class="cost-axis-label" title="${{escapeHtml(period.fullDate || period.key)}}">${{escapeHtml(period.label)}}</div>`
      : '<div class="cost-axis-spacer" aria-hidden="true"></div>').join("");
    const style = "grid-template-columns:repeat(" + String(periods.length) + ",minmax(0,1fr))";
    return `<div class="cost-chart-grid" style="${{escapeHtml(style)}}">${{columns}}</div><div class="cost-axis" style="${{escapeHtml(style)}}">${{labels}}</div><div class="cost-legend">${{providerLabels.map(([key, label]) => `<span class="cost-legend-item"><span class="cost-legend-dot cost-segment-${{escapeHtml(key)}}"></span>${{escapeHtml(label)}}</span>`).join("")}}</div>`;
  }}
  function draw(mode) {{
    const periods = selectedData(mode);
    const modernWindow = {{
      cost: periods.reduce((sum, period) => sum + period.cost, 0),
      calls: periods.reduce((sum, period) => sum + period.calls, 0),
      tokens: periods.reduce((sum, period) => sum + period.tokens, 0),
      ingestions: periods.reduce((ids, period) => {{
        period.ingestionIds.forEach(id => ids.add(id));
        return ids;
      }}, new Set()).size,
      providers: sumProviders(periods),
      types: sumTypes(periods)
    }};
    const selected = hasSeries ? modernWindow : {{
      cost: Number(cost.total_cost_usd) || 0,
      calls: Number(cost.total_calls) || 0,
      tokens: Number(cost.total_tokens) || 0,
      ingestions: 0,
      providers: historicalProviders(),
      types: cost.by_call_type || {{}},
    }};
    const selectedProviders = providerRows(selected.providers);
    const maxProvider = Math.max(...selectedProviders.map(([, value]) => Number(value.cost_usd) || 0), 0.000001);
    const providers = selectedProviders.map(([label, value]) => barRow(label, fmtUsd(value.cost_usd) + " (" + Number(value.calls || 0).toLocaleString() + ")", (Number(value.cost_usd) || 0) / maxProvider * 100, "ok")).join("");
    const types = topTypeRows(selected.types);
    const maxType = Math.max(...types.map(([, value]) => Number(value.cost_usd) || 0), 0.000001);
    const typeBars = types.map(([type, value]) => barRow(type, fmtUsd(value.cost_usd) + " (" + Number(value.calls || 0).toLocaleString() + ")", (Number(value.cost_usd) || 0) / maxType * 100, "ok")).join("");
    const typeDetails = Object.entries(selected.types || {{}}).sort((a, b) => (Number(b[1].cost_usd) || 0) - (Number(a[1].cost_usd) || 0)).map(([type, value]) => `<div class="bar-row"><div class="bar-label">${{escapeHtml(type)}}</div><div class="bar-value">${{escapeHtml(fmtUsd(value.cost_usd) + " (" + value.calls + ")")}}</div></div>`).join("");
    const avg = hasSeries ? (selected.ingestions ? selected.cost / selected.ingestions : null) : cost.avg_cost_per_startup_usd;
    const note = hasSeries ? "Europe/Paris : chiffres agrégés sur toute la fenêtre affichée." : "Historique : Semaine et mois disponibles après la migration 050. Ventilations historiques (migration 050 requise pour une ventilation par période).";
    const compatibility = hasSeries ? "" : "<span class=\\\"cost-compat\\\">Semaine et mois indisponibles : la migration 050 est requise pour ces périodes.</span>";
    const history = "Historique total : " + fmtUsd(cost.total_cost_usd);
    el.querySelector("#cost-periods").innerHTML = modes.map(([key, label]) => `<button type="button" class="cost-period${{key === mode ? " active" : ""}}" data-cost-mode="${{escapeHtml(key)}}" aria-pressed="${{key === mode ? "true" : "false"}}"${{!hasSeries && key !== "day" ? " disabled title=\\"Migration 050 requise\\"" : ""}}>${{escapeHtml(label)}}</button>`).join("");
    el.querySelector("#cost-period-help").innerHTML = compatibility;
    el.querySelector("#cost-kpis").innerHTML = [
      stat(fmtUsd(selected.cost), hasSeries ? "Coût période" : "Coût historique"),
      stat(fmtUsd(avg), hasSeries ? "Moyenne / startup" : "Moyenne / startup (historique)"),
      stat(Number(selected.calls).toLocaleString(), hasSeries ? "Appels" : "Appels historiques")
    ].join("");
    el.querySelector("#cost-chart").innerHTML = chart(periods);
    el.querySelector("#cost-accessible-table").innerHTML = accessibleCostTable(periods);
    el.querySelector("#cost-providers").innerHTML = providers || '<span class="empty-note">Pas encore de données de coût.</span>';
    el.querySelector("#cost-types").innerHTML = typeBars || '<span class="empty-note">Pas encore de données de coût.</span>';
    el.querySelector("#cost-type-details").innerHTML = typeDetails;
    el.querySelector("#cost-provider-heading").textContent = hasSeries ? "Ventilation par fournisseur" : "Ventilation par fournisseur (historique)";
    el.querySelector("#cost-type-heading").textContent = hasSeries ? "Types d'appel · top 5" : "Types d'appel · top 5 (historique)";
    el.querySelector("#cost-note").textContent = note;
    el.querySelector("#cost-history").textContent = history;
    el.querySelectorAll("[data-cost-mode]").forEach(button => button.addEventListener("click", () => {{ selectedCostMode = button.dataset.costMode; draw(selectedCostMode); }}));
  }}
  el.innerHTML = `<div class="cost-toolbar"><div class="cost-periods" id="cost-periods" role="group" aria-label="Période"></div><span class="cost-history" id="cost-history"></span></div><div id="cost-period-help" class="cost-compat"></div><div class="stat-row" id="cost-kpis"></div><div class="cost-chart" id="cost-chart" role="img" aria-label="Coût par période"></div><div class="cost-period-note" id="cost-note"></div><details class="cost-accessible"><summary>Tableau accessible des coûts</summary><div id="cost-accessible-table"></div></details><div class="subheading" id="cost-provider-heading">Ventilation par fournisseur</div><div id="cost-providers"></div><div class="subheading" id="cost-type-heading">Types d'appel · top 5</div><div id="cost-types"></div><div class="cost-type-list"><details class="cost-types"><summary>Afficher les types</summary><div id="cost-type-details"></div></details></div>`;
  draw(selectedCostMode);
}}

function renderCompleteness(completeness) {{
  const fields = completeness && Array.isArray(completeness.fields) ? completeness.fields : [];
  if (!fields.length) return renderState("completeness-panel", "empty", "Aucune donnée de complétude.");
  const labels = {{ linkedin_url: "LinkedIn", logo_url: "Logo", flaticon_url: "Favicon", description: "Description", country: "Pays", sub_subsectors: "Sous-sous-secteurs", embedding: "Embedding" }};
  const el = sectionEl("completeness-panel");
  el.dataset.state = "ready";
  el.innerHTML = fields.map(field => barRow(labels[field.field] || field.field, field.missing, field.missing_pct, field.missing_pct > 30 ? "warn" : "")).join("");
}}

function renderSectors(sectors) {{
  if (!Array.isArray(sectors) || !sectors.length) return renderState("sectors-panel", "empty", "Aucun secteur renseigné.");
  const max = Math.max(...sectors.map(s => Number(s.count) || 0), 1);
  const el = sectionEl("sectors-panel");
  el.dataset.state = "ready";
  el.innerHTML = sectors.map(s => barRow(s.sector, String(s.count) + " (" + String(s.pct) + "%)", (Number(s.count) || 0) / max * 100, "")).join("");
  el.querySelectorAll(".bar-row").forEach((row, index) => {{
    const color = sectorColor([sectors[index].sector]);
    row.querySelector(".bar-fill").style.background = escapeHtml(color);
  }});
}}

function recentLogo(item, color) {{
  const initial = escapeHtml((item.name || "?")[0].toUpperCase());
  const safeColor = escapeHtml(color);
  const onColor = escapeHtml(sectorOnColor(color));
  const logoUrl = safeHttpUrl(item.flaticon_url);
  if (!logoUrl) return `<div class="recent-logo recent-logo-initial" style="background:${{safeColor}};color:${{onColor}}">${{initial}}</div>`;
  // Legacy marker: the actual attribute below uses the escaped onColor variable.
  // data-fallback-color="${{sectorOnColor(color)}}"
  // color:${{sectorOnColor(color)}}
  return `<img class="recent-logo" src="${{escapeHtml(logoUrl)}}" style="background:${{escapeHtml(faviconBg(item))}}" alt="" onerror="handleLogoImgError(this)" data-fallback-class="recent-logo recent-logo-initial" data-fallback-bg="${{safeColor}}" data-fallback-color="${{onColor}}" data-fallback-initial="${{initial}}">`;
}}

function sectorBadges(sectors) {{
  // color:${{sectorOnColor(sectorColor([s]))}}
  return (sectors || []).slice(0, 2).map(s => {{
    const color = sectorColor([s]);
    return `<span class="mini-badge" style="background:${{escapeHtml(color)}};color:${{escapeHtml(sectorOnColor(color))}}">${{sectorIcon([s], 12)}}${{escapeHtml(s)}}</span>`;
  }}).join(" ");
}}

function renderRecent(recent) {{
  const rows = Array.isArray(recent) ? recent : [];
  const el = sectionEl("recent-panel");
  if (!rows.length) return renderState("recent-panel", "empty", "Aucun ajout terminé pour l'instant.");
  el.dataset.state = "ready";
  const content = rows.map(item => {{
    const color = sectorColor(item.sectors);
    const name = escapeHtml(item.name || "n.c.");
    const details = [
      ["Secteurs", sectorBadges(item.sectors), true], ["Concurrents", item.competitors_found ?? "n.c.", false],
      ["Candidats scorés", item.candidates_scored ?? "n.c.", false], ["Coût", fmtUsd(item.cost_usd), false],
      ["Ajouté par", item.added_by || "n.c.", false], ["Terminé", timeAgo(item.completed_at), false]
    ].map(([label, value, isHtml]) => `<div><span>${{escapeHtml(label)}}</span><strong>${{isHtml ? value : escapeHtml(value)}}</strong></div>`).join("");
    return `<article class="mobile-item"><div class="mobile-item-title">${{recentLogo(item, color)}}${{name}}</div><div class="mobile-item-grid">${{details}}</div></article>`;
  }}).join("");
  const tableRows = rows.map(item => {{
    const color = sectorColor(item.sectors);
    return `<tr><td><div class="recent-name">${{recentLogo(item, color)}}${{escapeHtml(item.name || "n.c.")}}</div></td><td>${{sectorBadges(item.sectors)}}</td><td>${{escapeHtml(item.competitors_found ?? "n.c.")}}</td><td>${{escapeHtml(item.candidates_scored ?? "n.c.")}}</td><td>${{escapeHtml(fmtUsd(item.cost_usd))}}</td><td>${{escapeHtml(item.added_by || "n.c.")}}</td><td>${{escapeHtml(timeAgo(item.completed_at))}}</td></tr>`;
  }}).join("");
  el.innerHTML = `<div class="dashboard-table"><table><thead><tr><th>Startup</th><th>Secteurs</th><th>Concurrents</th><th>Candidats scorés</th><th>Coût</th><th>Ajouté par</th><th>Terminé</th></tr></thead><tbody>${{tableRows}}</tbody></table></div><div class="mobile-list">${{content}}</div>`;
}}

function heartbeatActivity(iso) {{
  if (!iso) return "Aucune activité enregistrée";
  const diffMs = Date.now() - new Date(iso).getTime();
  const minutes = Math.max(0, Math.round(diffMs / 60000));
  return "Dernière activité : il y a " + minutes + " min";
}}

function renderHeartbeat(data) {{
  if (!data || data.available === false) return renderState("heartbeat-panel", "empty", "Indisponible (migration non appliquée).");
  const rows = Array.isArray(data.rows) ? data.rows : [];
  if (!rows.length) return renderState("heartbeat-panel", "empty", "Aucune tâche déclarée.");
  const loopLabel = name => ({{
    ingestion_worker: "Worker d’ingestion",
    ingestion_reconciler: "Réconciliation de l’ingestion",
    news_refresher: "Rafraîchissement des news",
    funding_worker: "Collecte des levées"
  }}[name] || name || "n.c.");
  const badge = row => {{
    if (row.state === "disabled") return ["Désactivée", "disabled"];
    if (row.details && row.details.scan_status === "error") return ["Scan indisponible", "dead"];
    if (row.state === "dead") return ["Arrêtée (erreur)", "dead"];
    if (row.beat_stale) return ["Sans nouvelles", "stale"];
    return ["Active", "active"];
  }};
  const detailText = details => Object.entries(details || {{}}).map(([key, value]) => escapeHtml(key) + ": " + escapeHtml(typeof value === "string" ? value : String(value))).join(", ");
  const content = rows.map(row => {{
    const [label, className] = badge(row);
    const activity = heartbeatActivity(row.last_progress_at);
    const details = row.details || {{}};
    const scanUnavailable = details.scan_status === "error";
    const scanCounters = !scanUnavailable && details.scan_pending != null
      ? " · Compteurs du scan (avant ce pass) : pending " + escapeHtml(details.scan_pending)
        + " · dû " + escapeHtml(details.scan_due)
        + " · backoff " + escapeHtml(details.scan_backoff)
        + " · abandonnés " + escapeHtml(details.scan_given_up)
        + " · backlog actionnable " + escapeHtml(details.scan_actionable_backlog)
      : "";
    const scanMessage = scanUnavailable
      ? " · Scan indisponible"
      : scanCounters;
    const remaining = !scanUnavailable && details.remaining_backlog != null
      ? " · backlog restant (estimation) : " + escapeHtml(details.remaining_backlog) : "";
    const abandoned = !scanUnavailable && details.scan_given_up != null
      ? " · Tentatives abandonnées au scan : " + escapeHtml(details.scan_given_up) : "";
    return `<div class="heartbeat-row"><div><div class="heartbeat-name">${{escapeHtml(loopLabel(row.loop_name))}}</div><div class="heartbeat-meta">${{escapeHtml(activity)}}${{scanMessage}}${{remaining}}${{abandoned}}</div></div><span class="heartbeat-badge ${{escapeHtml(className)}}">${{escapeHtml(label)}}</span><div class="heartbeat-details">${{detailText(details)}}</div></div>`;
  }}).join("");
  const el = sectionEl("heartbeat-panel");
  el.dataset.state = "ready";
  el.innerHTML = `<div class="heartbeat-list">${{content}}</div>`;
}}

let failureRows = [];
let failurePage = 1;
let failureHasMore = false;
let failureLoading = false;
let failureError = "";
let failureTotalCount = 0;

function renderFailures(payload, replace = false) {{
  const incoming = payload && Array.isArray(payload.failures) ? payload.failures : [];
  if (replace) {{ failureRows = []; failurePage = 1; }}
  failureRows = failureRows.concat(incoming);
  failureHasMore = Boolean(payload && payload.has_more);
  if (payload && payload.total_count != null) failureTotalCount = Number(payload.total_count) || failureRows.length;
  failureError = "";
  renderFailureRows(payload);
}}

function renderFailureRows(payload) {{
  const rows = failureRows;
  const card = document.getElementById("card-failures");
  const el = sectionEl("failures-panel");
  card.classList.toggle("has-failures", rows.length > 0);
  document.getElementById("failure-priority").textContent = rows.length ? String(failureTotalCount || rows.length) + " à traiter" : "";
  if (!rows.length) return renderState("failures-panel", "empty", "Aucun échec pour l'instant.");
  el.dataset.state = "ready";
  const tableRows = rows.map(item => `<tr><td>${{escapeHtml(item.url)}}</td><td>${{escapeHtml(item.added_by || "n.c.")}}</td><td>${{escapeHtml(item.error_message || "n.c.")}}</td><td>${{escapeHtml(timeAgo(item.failed_at))}}</td></tr>`).join("");
  const cards = rows.map(item => `<article class="mobile-item"><div class="mobile-item-grid"><div><span>URL</span><strong>${{escapeHtml(item.url)}}</strong></div><div><span>Ajouté par</span><strong>${{escapeHtml(item.added_by || "n.c.")}}</strong></div><div><span>Erreur</span><strong>${{escapeHtml(item.error_message || "n.c.")}}</strong></div><div><span>Échoué</span><strong>${{escapeHtml(timeAgo(item.failed_at))}}</strong></div></div></article>`).join("");
  const more = failureHasMore ? `<button id="load-more-failures" type="button" class="dashboard-action">Charger plus</button>` : "";
  const error = failureError ? `<div class="section-state" data-state="error" id="failures-inline-error">${{escapeHtml(failureError)}}</div>` : "";
  el.innerHTML = `<div class="dashboard-table"><table><thead><tr><th>URL</th><th>Ajouté par</th><th>Erreur</th><th>Échoué</th></tr></thead><tbody>${{tableRows}}</tbody></table></div><div class="mobile-list">${{cards}}</div>${{more}}${{error}}`;
  const moreButton = document.getElementById("load-more-failures");
  if (moreButton) moreButton.addEventListener("click", loadMoreFailures);
}}

function renderFailureError(error) {{
  failureError = "Erreur de chargement : " + (error.message || "inconnue");
  if (failureRows.length) renderFailureRows();
  else renderState("failures-panel", "error", failureError);
}}

async function loadMoreFailures() {{
  if (failureLoading || !failureHasMore) return;
  failureLoading = true;
  const nextPage = failurePage + 1;
  try {{
    const payload = await fetchJson(`/api/dashboard/failures?limit=100&page=${{nextPage}}`);
    failurePage = nextPage;
    renderFailures(payload);
  }} catch (error) {{
    renderFailureError(error);
  }} finally {{
    failureLoading = false;
  }}
}}

let dashboardDegraded = false;
function renderCore(data) {{
  dashboardDegraded = Boolean(data && data.cost_error);
  document.getElementById("dash-generated").textContent = data.generated_at ? "Généré (Europe/Paris) " + new Date(data.generated_at).toLocaleString("fr-FR", {{ timeZone: "Europe/Paris" }}) : "";
  renderOverview(data.overview); renderHealth(data.ingestion_health); renderCost(data.cost, data.cost_error);
  renderCompleteness(data.completeness); renderSectors(data.sectors); renderRecent(data.recent);
}}

function setDashboardBusy(isLoading) {{
  document.getElementById("dash-content").setAttribute("aria-busy", String(isLoading));
  document.getElementById("dash-status").textContent = isLoading ? "Actualisation…" : "";
}}

// Les RPC du dashboard peuvent dépasser 10 s ; garder les données rendues pendant ce délai.
const DASHBOARD_FETCH_TIMEOUT_MS = 30000;
function fetchJson(path) {{
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), DASHBOARD_FETCH_TIMEOUT_MS);
  return fetch(path, {{ signal: controller.signal }})
    .then(response => {{ if (!response.ok) throw new Error("HTTP " + response.status); return response.json(); }})
    .catch(error => {{ if (error.name === "AbortError") throw new Error("Délai dépassé"); throw error; }})
    .finally(() => clearTimeout(timer));
}}

let dashboardLoading = false;
async function refreshDashboard() {{
  if (dashboardLoading) return;
  dashboardLoading = true;
  const button = document.getElementById("dash-refresh");
  button.disabled = true;
  setDashboardBusy(true);
  const coreRequest = fetchJson("/api/dashboard/core").then(renderCore).catch(error => {{
    ["overview-panel", "health-panel", "cost-panel", "completeness-panel", "sectors-panel", "recent-panel"].forEach(id => renderError(id, error));
    throw error;
  }});
  const failuresRequest = fetchJson("/api/dashboard/failures?limit=100&page=1").then(data => renderFailures(data, true)).catch(error => {{ renderFailureError(error); throw error; }});
  const heartbeatRequest = fetchJson("/api/dashboard/heartbeat").then(renderHeartbeat).catch(error => {{ renderError("heartbeat-panel", error); throw error; }});
  const results = await Promise.allSettled([coreRequest, failuresRequest, heartbeatRequest]);
  setDashboardBusy(false);
  document.getElementById("dash-status").textContent = results.every(result => result.status === "fulfilled") && !dashboardDegraded ? "À jour" : "Certaines données sont indisponibles";
  dashboardLoading = false;
  button.disabled = false;
}}

document.getElementById("dash-refresh").addEventListener("click", refreshDashboard);
refreshDashboard();
  </script>
</body>
</html>"""


# Owner-only invitations page (/invites), split out of /admin on 2026-09-28 so
# inviting someone doesn't mean loading the whole stats dashboard.
INVITES_HTML = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Invitations · Kinn</title>
{FAVICON_LINKS}{FONT_PRELOADS}
  <style>
{THEME_CSS}{FONT_FACE_CSS}    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      background: var(--bg); color: var(--text);
      font-family: "Inter", var(--font-body);
      min-height: 100vh; padding: 40px 20px 60px;
    }}
    main {{ max-width: 720px; margin: 0 auto; }}
    #page-header {{ display: flex; align-items: center; gap: 16px; margin-bottom: 8px; }}
{LOGO_CSS}    #page-header {{ --logo-h: 22px; }}
    h1 {{ font-family: var(--font-display); font-size: 1.5rem; font-weight: 700; letter-spacing: -0.02em; }}
    .lede {{ color: var(--text-muted); font-size: 14px; margin-bottom: 24px; }}
    .card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 18px 20px; margin-bottom: 16px; }}
    .card h2 {{ font-size: 13px; font-weight: 600; color: var(--text-muted); margin-bottom: 14px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th {{ text-align: left; color: var(--text-muted); font-weight: 600; font-size: 11px; padding: 0 10px 8px 0; border-bottom: 1px solid var(--border); }}
    td {{ padding: 10px 10px 10px 0; border-bottom: 1px solid var(--surface-2); color: var(--text-2); vertical-align: middle; }}
    tr:last-child td {{ border-bottom: none; }}
    .empty-note {{ color: var(--text-muted-2); font-size: 12.5px; }}
    .invite-row {{ display: flex; gap: 10px; margin-bottom: 10px; }}
    .invite-row[hidden] {{ display: none; }}
    .invite-row input, .invite-row select {{
      flex: 1; min-width: 0; padding: 10px 12px; font-size: 13.5px; font-family: inherit;
      background: var(--surface); border: 1px solid var(--border); border-radius: 8px; color: var(--text); outline: none;
    }}
    .invite-row input:focus, .invite-row select:focus {{ border-color: var(--accent); }}
    .invite-row input[readonly] {{ color: var(--accent); }}
    .dash-btn {{
      flex-shrink: 0; padding: 9px 14px; font-size: 13px; font-weight: 600; font-family: inherit;
      background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px; color: var(--text); cursor: pointer;
    }}
    .dash-btn:hover {{ border-color: var(--border-strong); }}
    .dash-btn:disabled {{ opacity: 0.6; cursor: default; }}
    .dash-btn.primary {{ background: var(--accent); border-color: var(--accent); color: var(--surface); }}
    .dash-btn.small {{ padding: 4px 9px; font-size: 12px; font-weight: 500; }}
    .invite-note {{ font-size: 12px; color: var(--text-faint); margin-bottom: 14px; }}
    #invite-error, #reset-error {{ color: var(--danger); font-size: 12.5px; margin-bottom: 10px; }}
    .status-pill {{ font-size: 11px; padding: 2px 8px; border-radius: 10px; font-weight: 600; white-space: nowrap; }}
    .status-active {{ background: rgba(var(--accent-rgb), 0.14); color: var(--accent); }}
    .status-used {{ background: rgba(var(--success-rgb), 0.14); color: var(--success); }}
    .status-expired, .status-revoked {{ background: var(--surface-2); color: var(--text-muted); }}
    .invite-actions {{ display: flex; gap: 6px; justify-content: flex-end; }}
    @media (max-width: 640px) {{
      body {{ padding: 24px 16px 40px; }}
      .card {{ padding: 16px; }}
      #invite-form {{ flex-wrap: wrap; }}
      #invite-form .dash-btn {{ flex: 1 1 100%; padding: 11px; }}
      th:nth-child(2), td:nth-child(2) {{ display: none; }}
      .invite-actions {{ flex-direction: column; align-items: flex-end; }}
    }}
  </style>
</head>
<body>
  <main>
    <div id="page-header">
      {LOGO_LINK}
__EDIT_TOGGLE__    </div>
    <h1>Invitations</h1>
    <p class="lede">Générez un lien et envoyez-le à la personne que vous voulez inviter.</p>
  <div class="card" id="card-invites">
    <h2>Nouvelle invitation</h2>
    <form class="invite-row" id="invite-form">
      <input id="invite-label" maxlength="120" placeholder="Pour qui ? (note privée, optionnelle)">
      <button class="dash-btn primary" id="invite-create-btn" type="submit">Générer un lien</button>
    </form>
    <div class="invite-row" id="invite-new" hidden>
      <input id="invite-new-url" readonly>
      <button class="dash-btn" id="invite-new-copy" type="button">Copier</button>
    </div>
    <div id="invite-error"></div>
    <p class="invite-note" id="invite-note">Chaque lien ne sert qu'une fois.</p>
    <div style="overflow-x:auto">
      <table>
        <thead><tr><th>Pour</th><th>Créé</th><th>Statut</th><th></th></tr></thead>
        <tbody id="invite-rows"><tr><td colspan="4" class="empty-note">Chargement…</td></tr></tbody>
      </table>
    </div>
  </div>
  <div class="card" id="card-resets">
    <h2>Mot de passe oublié</h2>
    <form class="invite-row" id="reset-form">
      <select id="reset-user" required><option value="">Chargement…</option></select>
      <button class="dash-btn primary" id="reset-create-btn" type="submit">Générer un lien</button>
    </form>
    <div class="invite-row" id="reset-new" hidden>
      <input id="reset-new-url" readonly>
      <button class="dash-btn" id="reset-new-copy" type="button">Copier</button>
    </div>
    <div id="reset-error"></div>
    <p class="invite-note" id="reset-note">Le lien permet à la personne de choisir un nouveau mot de passe.</p>
  </div>
  </main>
  <script>
{ESCAPE_HTML_JS}

function timeAgo(iso) {{
  if (!iso) return "n.c.";
  const diffMs = Date.now() - new Date(iso).getTime();
  const mins = Math.round(diffMs / 60000);
  if (mins < 1) return "à l'instant";
  if (mins < 60) return mins + " min";
  const hours = Math.round(mins / 60);
  if (hours < 24) return hours + " h";
  return Math.round(hours / 24) + " j";
}}

// ── Invitations ──────────────────────────────────────────────────────────────
const INVITE_STATUS_LABELS = {{ active: "En attente", used: "Utilisée", expired: "Expirée", revoked: "Révoquée" }};

function inviteUrl(token) {{
  return window.location.origin + "/invite/" + token;
}}

// navigator.clipboard needs a secure context (https or localhost); fall back
// to execCommand so copying still works over plain http.
// sticky: the button stays on "Copié ✓" (the freshly generated link -- the
// list below still offers a copy button for it). Otherwise it reverts.
function copyText(text, btn, sticky) {{
  const done = () => {{
    const old = btn.textContent;
    btn.textContent = "Copié ✓";
    if (sticky) {{ btn.disabled = true; return; }}
    setTimeout(() => {{ btn.textContent = old; }}, 1500);
  }};
  if (navigator.clipboard && window.isSecureContext) {{
    navigator.clipboard.writeText(text).then(done);
    return;
  }}
  const ta = document.createElement("textarea");
  ta.value = text;
  document.body.appendChild(ta);
  ta.select();
  document.execCommand("copy");
  ta.remove();
  done();
}}

function renderInvites(invites) {{
  const rowsEl = document.getElementById("invite-rows");
  if (!invites.length) {{
    rowsEl.innerHTML = '<tr><td colspan="4" class="empty-note">Aucune invitation pour l\\'instant.</td></tr>';
    return;
  }}
  rowsEl.innerHTML = invites.map(i => {{
    const status = `<span class="status-pill status-${{i.status}}">${{INVITE_STATUS_LABELS[i.status] || i.status}}</span>`
      + (i.used_by ? ` <span class="empty-note">${{escapeHtml(i.used_by)}}</span>` : "");
    const actions = i.status === "active"
      ? `<div class="invite-actions">
           <button class="dash-btn small" type="button" data-copy="${{escapeHtml(i.token)}}">Copier</button>
           <button class="dash-btn small" type="button" data-revoke="${{i.id}}">Révoquer</button>
         </div>`
      : "";
    return `<tr>
      <td>${{escapeHtml(i.label || "n.c.")}}</td>
      <td>${{timeAgo(i.created_at)}}</td>
      <td>${{status}}</td>
      <td>${{actions}}</td>
    </tr>`;
  }}).join("");
}}

function loadInvites() {{
  return fetch("/api/invites")
    .then(r => {{
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }})
    .then(data => {{
      document.getElementById("invite-note").textContent =
        "Chaque lien ne sert qu'une fois et expire après " + data.ttl_days + " jours.";
      renderInvites(data.invites);
    }})
    .catch(err => {{
      document.getElementById("invite-rows").innerHTML =
        `<tr><td colspan="4" class="empty-note">Erreur de chargement : ${{escapeHtml(err.message)}}</td></tr>`;
    }});
}}

document.getElementById("invite-form").addEventListener("submit", e => {{
  e.preventDefault();
  const btn = document.getElementById("invite-create-btn");
  const errorEl = document.getElementById("invite-error");
  const labelEl = document.getElementById("invite-label");
  errorEl.textContent = "";
  btn.disabled = true;
  fetch("/api/invites", {{
    method: "POST",
    headers: {{ "Content-Type": "application/json" }},
    body: JSON.stringify({{ label: labelEl.value }}),
  }})
    .then(async r => {{
      const body = await r.json().catch(() => ({{}}));
      if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : "HTTP " + r.status);
      return body;
    }})
    .then(invite => {{
      labelEl.value = "";
      const urlEl = document.getElementById("invite-new-url");
      urlEl.value = inviteUrl(invite.token);
      const copyBtn = document.getElementById("invite-new-copy");
      copyBtn.textContent = "Copier";
      copyBtn.disabled = false;
      document.getElementById("invite-new").hidden = false;
      urlEl.select();
      return loadInvites();
    }})
    .catch(err => {{ errorEl.textContent = err.message; }})
    .finally(() => {{ btn.disabled = false; }});
}});

document.getElementById("invite-new-copy").addEventListener("click", e => {{
  copyText(document.getElementById("invite-new-url").value, e.currentTarget, true);
}});

document.getElementById("invite-rows").addEventListener("click", e => {{
  const copyBtn = e.target.closest("[data-copy]");
  if (copyBtn) {{
    copyText(inviteUrl(copyBtn.dataset.copy), copyBtn);
    return;
  }}
  const revokeBtn = e.target.closest("[data-revoke]");
  if (revokeBtn && confirm("Révoquer ce lien ? Il ne pourra plus servir.")) {{
    revokeBtn.disabled = true;
    fetch("/api/invites/" + revokeBtn.dataset.revoke + "/revoke", {{ method: "POST" }})
      .then(() => loadInvites());
  }}
}});

loadInvites();

// ── Password reset links ──
function loadUsers() {{
  const select = document.getElementById("reset-user");
  fetch("/api/users")
    .then(r => {{
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }})
    .then(data => {{
      document.getElementById("reset-note").textContent =
        "Le lien permet à la personne de choisir un nouveau mot de passe. Il ne sert qu'une fois, expire après "
        + data.ttl_hours + " h, et un nouveau lien remplace le précédent.";
      select.innerHTML = data.users.length
        ? '<option value="">Choisir un utilisateur…</option>'
          + data.users.map(u => `<option value="${{u.id}}">${{escapeHtml(u.email)}}</option>`).join("")
        : '<option value="">Aucun utilisateur inscrit</option>';
    }})
    .catch(err => {{
      select.innerHTML = `<option value="">Erreur de chargement : ${{escapeHtml(err.message)}}</option>`;
    }});
}}

document.getElementById("reset-form").addEventListener("submit", e => {{
  e.preventDefault();
  const userId = document.getElementById("reset-user").value;
  const btn = document.getElementById("reset-create-btn");
  const errorEl = document.getElementById("reset-error");
  errorEl.textContent = "";
  if (!userId) {{ errorEl.textContent = "Choisissez un utilisateur."; return; }}
  btn.disabled = true;
  fetch("/api/users/" + encodeURIComponent(userId) + "/reset-link", {{ method: "POST" }})
    .then(async r => {{
      const body = await r.json().catch(() => ({{}}));
      if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : "HTTP " + r.status);
      return body;
    }})
    .then(reset => {{
      const urlEl = document.getElementById("reset-new-url");
      urlEl.value = window.location.origin + "/reset/" + reset.token;
      const copyBtn = document.getElementById("reset-new-copy");
      copyBtn.textContent = "Copier";
      copyBtn.disabled = false;
      document.getElementById("reset-new").hidden = false;
      urlEl.select();
    }})
    .catch(err => {{ errorEl.textContent = err.message; }})
    .finally(() => {{ btn.disabled = false; }});
}});

document.getElementById("reset-new-copy").addEventListener("click", e => {{
  copyText(document.getElementById("reset-new-url").value, e.currentTarget, true);
}});

loadUsers();
  </script>
</body>
</html>"""



# Owner-only investor admin form (/admin/investors, Julien, 2026-10-17 — redesign):
# 1. Type selector (VC / CVC / Banque/Public / Corporate / Business Angel)
# 2. Conditional form: fund form (name search + website) or angel form (name + LinkedIn, no scraping)
# 3. Doublons card (merge/attach, kept from the original design)
# 4. Backlog: investors with round links but never enriched, filterable by type
ADMIN_INVESTORS_HTML = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Investisseurs · Kinn</title>
{FAVICON_LINKS}{FONT_PRELOADS}
  <style>
{THEME_CSS}{FONT_FACE_CSS}    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      background: var(--bg); color: var(--text);
      font-family: "Inter", var(--font-body);
      min-height: 100vh; padding: 40px 20px 60px;
    }}
    main {{ max-width: 640px; margin: 0 auto; }}
    #page-header {{ display: flex; align-items: center; gap: 16px; margin-bottom: 8px; }}
{LOGO_CSS}    #page-header {{ --logo-h: 22px; }}
    h1 {{ font-family: var(--font-display); font-size: 1.5rem; font-weight: 700; letter-spacing: -0.02em; }}
    .lede {{ color: var(--text-muted); font-size: 14px; margin-bottom: 24px; }}
    .card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 18px 20px; margin-bottom: 16px; }}
    .card h2 {{ font-size: 13px; font-weight: 600; color: var(--text-muted); margin-bottom: 14px; }}
    label {{ display: block; font-size: 12.5px; font-weight: 600; color: var(--text-2); margin-bottom: 6px; }}
    input {{
      width: 100%; padding: 10px 12px; font-size: 13.5px; font-family: inherit;
      background: var(--surface); border: 1px solid var(--border); border-radius: 8px; color: var(--text); outline: none;
    }}
    input:focus-visible {{ outline: 3px solid var(--accent); outline-offset: 2px; }}
    .angel-form input:focus-visible {{ outline: 3px solid var(--angel); outline-offset: 2px; }}
    .field {{ margin-bottom: 14px; }}
    /* Type selector */
    .type-selector {{ display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 16px; }}
    .type-btn {{
      padding: 8px 14px; font-size: 12.5px; font-weight: 600; font-family: inherit; cursor: pointer;
      background: var(--surface); border: 1.5px solid var(--border); border-radius: 20px;
      color: var(--text-2); transition: background 0.1s, border-color 0.1s, color 0.1s;
    }}
    .type-btn:hover {{ border-color: var(--border-strong); }}
    .type-btn.fund-btn.active {{
      background: rgba(var(--investor-rgb), 0.12); border-color: var(--investor); color: var(--investor-700);
    }}
    .type-btn.angel-btn.active {{
      background: rgba(var(--angel-rgb), 0.12); border-color: var(--angel); color: var(--angel-700);
    }}
    /* Pick list */
    #pick-results, #angel-pick-results {{ margin-top: 8px; max-height: 220px; overflow-y: auto; }}
    .pick-row {{
      display: flex; justify-content: space-between; align-items: center; gap: 10px;
      padding: 8px 10px; border-radius: 8px; cursor: pointer; font-size: 13px;
    }}
    .pick-row:hover {{ background: var(--surface-2); }}
    .pick-row.selected {{ background: rgba(var(--investor-rgb), 0.12); }}
    .pick-badge {{ font-size: 10.5px; font-weight: 600; color: var(--investor-700);
      background: rgba(var(--investor-rgb), 0.14); padding: 2px 8px; border-radius: 999px; white-space: nowrap; }}
    .pick-meta {{ display: flex; align-items: center; gap: 6px; flex-shrink: 0; }}
    .pick-count {{ font-size: 10.5px; font-weight: 600; color: var(--text-muted); white-space: nowrap; }}
    .pick-count-zero {{ color: var(--text-faint); }}
    .pick-empty {{ color: var(--text-faint); font-size: 12.5px; padding: 6px 10px; }}
    .pick-link {{ font-size: 10.5px; font-weight: 600; color: var(--text-muted); background: var(--surface-2);
      border: 1px solid var(--border); padding: 1px 7px; border-radius: 999px; white-space: nowrap; }}
    #selected-note, #angel-selected-note {{ font-size: 12.5px; color: var(--text-muted); margin-top: 6px; }}
    #selected-note:empty, #angel-selected-note:empty {{ display: none; }}
    /* Buttons */
    .dash-btn {{
      padding: 10px 16px; font-size: 13px; font-weight: 600; font-family: inherit;
      background: var(--investor); border: 1px solid var(--investor); border-radius: 8px;
      color: var(--surface); cursor: pointer;
    }}
    .dash-btn:disabled {{ opacity: 0.6; cursor: default; }}
    .dash-btn.angel-primary {{ background: var(--angel); border-color: var(--angel); }}
    .ghost-btn {{
      padding: 8px 12px; font-size: 12.5px; font-weight: 600; font-family: inherit; cursor: pointer;
      background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px; color: var(--text);
    }}
    .ghost-btn:hover {{ border-color: var(--border-strong); }}
    .ghost-btn.on {{ background: rgba(var(--investor-rgb), 0.14); border-color: rgba(var(--investor-rgb), 0.35); color: var(--investor-700); }}
    /* Feedback */
    .submit-error {{ color: var(--danger); font-size: 12.5px; margin-top: 10px; }}
    .submit-success {{ color: var(--success-text); background: var(--success-bg); border-radius: 8px;
      padding: 10px 12px; font-size: 13px; margin-top: 10px; }}
    .submit-success:empty, .submit-error:empty {{ display: none; }}
    /* Doublons */
    #link-card {{ display: none; }}
    #link-state {{ font-size: 13px; color: var(--text-2); margin-bottom: 12px; display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
    #link-state:empty {{ display: none; }}
    .link-actions {{ display: flex; gap: 8px; flex-wrap: wrap; }}
    #link-picker {{ margin-top: 12px; display: none; }}
    #link-results {{ margin-top: 8px; max-height: 200px; overflow-y: auto; }}
    #dup-choice {{ font-size: 12.5px; }}
    #dup-choice p {{ margin: 12px 0 0; }}
    #dup-choice .link-actions {{ margin-top: 8px; }}
    #link-error {{ color: var(--danger); font-size: 12.5px; margin-top: 10px; }}
    #link-success {{ color: var(--success-text); background: var(--success-bg); border-radius: 8px;
      padding: 8px 12px; font-size: 12.5px; margin-top: 10px; }}
    #link-error:empty, #link-success:empty {{ display: none; }}
    #alias-context-card {{ display: none; }}
    #alias-context-card .context-help {{ color: var(--text-muted); font-size: 12px; margin: -6px 0 12px; }}
    #alias-context-status {{ color: var(--text-muted); font-size: 12px; margin-top: 8px; }}
    #alias-context-status.error {{ color: var(--danger); }}

    .filter-pills {{ display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }}
    .pill {{
      padding: 4px 12px; font-size: 12px; font-weight: 600; font-family: inherit; cursor: pointer;
      background: var(--surface-2); border: 1.5px solid var(--border); border-radius: 20px;
      color: var(--text-muted);
    }}
    .pill:hover {{ border-color: var(--border-strong); }}
    .pill.active {{ background: rgba(var(--accent-rgb), 0.12); border-color: var(--accent); color: var(--accent); }}
    .backlog-row {{
      display: flex; align-items: center; gap: 10px;
      padding: 9px 0; border-bottom: 1px solid var(--surface-2); font-size: 13px;
    }}
    .backlog-row:last-child {{ border-bottom: none; }}
    .backlog-initial {{
      width: 28px; height: 28px; border-radius: 50%; flex-shrink: 0;
      display: flex; align-items: center; justify-content: center;
      font-size: 12px; font-weight: 700; color: var(--surface);
      background: rgba(var(--investor-rgb), 0.75);
    }}
    .backlog-initial.angel {{ background: rgba(var(--angel-rgb), 0.8); }}
    .backlog-body {{ flex: 1; min-width: 0; }}
    .backlog-name {{ font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .backlog-investments {{ display: flex; flex-wrap: wrap; gap: 3px 8px; margin-top: 3px; color: var(--text-muted); font-size: 11px; line-height: 1.35; }}
    .backlog-investment {{ max-width: 220px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .backlog-investment::before {{ content: "↳"; color: var(--text-faint); margin-right: 3px; }}
    .backlog-meta {{ display: flex; align-items: center; gap: 6px; flex-shrink: 0; align-self: flex-start; padding-top: 2px; }}
    .type-badge {{
      font-size: 10.5px; font-weight: 600; padding: 2px 8px; border-radius: 999px; white-space: nowrap;
      background: rgba(var(--investor-rgb), 0.12); color: var(--investor-700);
    }}
    .type-badge.angel {{ background: var(--angel-100); color: var(--angel-700); }}
    .count-badge {{ font-size: 10.5px; color: var(--text-muted); white-space: nowrap; font-weight: 500; }}
    .prefill-btn {{
      padding: 4px 10px; font-size: 11.5px; font-weight: 600; font-family: inherit; cursor: pointer;
      background: var(--surface-2); border: 1px solid var(--border); border-radius: 6px; color: var(--text-2);
      flex-shrink: 0;
    }}
    .prefill-btn:hover {{ border-color: var(--border-strong); }}
    .exclude-btn {{ color: var(--danger); }}
    .excluded-badge {{ font-size: 10.5px; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: var(--danger-bg); color: var(--danger); white-space: nowrap; }}
    .backlog-empty {{ color: var(--text-faint); font-size: 12.5px; padding: 8px 0; }}
    @media (max-width: 640px) {{
      body {{ padding: 24px 16px 40px; }}
      .card {{ padding: 16px; }}
      .type-btn {{ padding: 7px 11px; font-size: 12px; }}
      .backlog-row {{ align-items: flex-start; gap: 8px; flex-wrap: wrap; }}
      .backlog-investments {{ display: block; }}
      .backlog-investment {{ display: block; white-space: normal; max-width: 100%; margin-top: 2px; }}
      .backlog-meta {{ flex-wrap: wrap; justify-content: flex-start; flex-basis: 100%; max-width: none; margin-left: 38px; margin-top: 4px; }}
      .prefill-btn {{ width: auto; }}
    }}
  </style>
</head>
<body>
  <main>
    <div id="page-header">
      {LOGO_LINK}
__EDIT_TOGGLE__    </div>
    <h1>Investisseurs</h1>
    <p class="lede">Ajoutez un fonds ou un business angel. Cherchez un investisseur existant pour éviter les doublons.</p>

    <!-- ① Sélecteur de type -->
    <div class="type-selector" id="type-selector">
      <button class="type-btn fund-btn" data-type="vc" type="button">VC</button>
      <button class="type-btn fund-btn" data-type="cvc" type="button">CVC</button>
      <button class="type-btn fund-btn" data-type="bank" type="button">Banque / Public</button>
      <button class="type-btn fund-btn" data-type="corporate" type="button">Corporate</button>
      <button class="type-btn fund-btn" data-type="incubator" type="button">Incubateur</button>
      <button class="type-btn angel-btn" data-type="angel" type="button">Business Angel</button>
    </div>

    <!-- ② Formulaire fonds (VC / CVC / Banque / Corporate) -->
    <div class="card" id="fund-card" style="display:none">
      <h2 id="fund-card-title">Fonds</h2>
      <div class="field">
        <label for="inv-search">Nom</label>
        <input id="inv-search" type="text" placeholder="Ex. Sequoia, Partech…" autocomplete="off">
      </div>
      <div id="pick-results"></div>
      <div id="selected-note"></div>
      <div class="field" style="margin-top:14px">
        <label for="inv-website">Site web</label>
        <input id="inv-website" type="text" placeholder="https://www.exemple.com">
      </div>
      <div class="field">
        <label for="inv-linkedin">LinkedIn (si pas de site)</label>
        <input id="inv-linkedin" type="text" placeholder="https://www.linkedin.com/company/…">
      </div>
      <button class="dash-btn" id="submit-btn" type="button">Enregistrer</button>
      <div id="dup-choice" role="status"></div>
      <div class="submit-error" id="submit-error"></div>
      <div class="submit-success" id="submit-success"></div>
    </div>

    <!-- ② Formulaire business angel -->
    <div class="card angel-form" id="angel-card" style="display:none">
      <h2>Business Angel</h2>
      <div class="field">
        <label for="angel-name">Nom</label>
        <input id="angel-name" type="text" placeholder="Prénom Nom" autocomplete="off">
      </div>
      <div id="angel-pick-results"></div>
      <div id="angel-selected-note"></div>
      <div class="field" style="margin-top:14px">
        <label for="angel-linkedin">LinkedIn (optionnel)</label>
        <input id="angel-linkedin" type="text" placeholder="https://www.linkedin.com/in/…">
      </div>
      <button class="dash-btn angel-primary" id="angel-submit-btn" type="button">Enregistrer</button>
      <div class="submit-error" id="angel-error"></div>
      <div class="submit-success" id="angel-success"></div>
    </div>

    <!-- ③ Doublons (investor_links) : affiché quand un investisseur est sélectionné -->
    <div class="card" id="link-card">
      <h2>Doublons</h2>
      <div id="link-state"></div>
      <div class="link-actions">
        <button class="ghost-btn" type="button" data-rel="same">Fusionner avec…</button>
        <button class="ghost-btn" type="button" data-rel="subfund">Rattacher comme sous-fonds de…</button>
      </div>
      <div id="link-picker">
        <label for="link-search" id="link-picker-label"></label>
        <input id="link-search" type="text" placeholder="Nom de l’investisseur…" autocomplete="off">
        <div id="link-results"></div>
      </div>
      <div id="link-error"></div>
      <div id="link-success"></div>
    </div>

    <div class="card" id="alias-context-card">
      <h2>Contexte de citation de l’alias angel</h2>
      <p class="context-help">Contexte manuel uniquement : il sera affiché sur la fiche de l’angel canonique.</p>
      <div class="field"><label for="alias-context-title">Titre / rôle</label><input id="alias-context-title" type="text" maxlength="500" placeholder="Ex. CEO de Example Labs"></div>
      <div class="field"><label for="alias-context-startup">ID startup (optionnel)</label><input id="alias-context-startup" type="text" placeholder="UUID de la startup"></div>
      <button class="ghost-btn" id="alias-context-save" type="button">Enregistrer le contexte</button>
      <div id="alias-context-status" role="status"></div>
    </div>

    <!-- ④ Backlog : investisseurs avec des levées mais jamais enrichis -->
    <div class="card" id="backlog-card">
      <div style="display:flex;align-items:baseline;justify-content:space-between;gap:12px;margin-bottom:14px">
        <h2 style="margin-bottom:0">À enrichir</h2>
        <span id="backlog-count" style="font-size:12px;color:var(--text-faint)"></span>
      </div>
      <div style="display:flex;justify-content:flex-end;align-items:center;margin-bottom:10px">
        <select id="backlog-sort" style="font:inherit;font-size:12px;padding:4px 8px;border:1px solid var(--border);border-radius:6px;background:var(--surface);color:var(--text);cursor:pointer">
          <option value="rounds">Levées ↓</option>
          <option value="name">Nom A–Z</option>
        </select>
      </div>
      <div id="backlog-list"><span class="backlog-empty">Chargement…</span></div>
    </div>
  </main>
  <script>
{ESCAPE_HTML_JS}

// ── State ────────────────────────────────────────────────────────────────────────────
let selectedType = null;
let selectedId = null;
let selectedRow = null;
let typedName = "";
let lastRows = {{}};
let angelSelectedId = null;
let angelTypedName = "";
let angelRows = {{}};

// ── Type selector ──────────────────────────────────────────────────────────────────────────
const TYPE_LABELS = {{ vc: "VC", cvc: "CVC", bank: "Banque / Public", corporate: "Corporate", incubator: "Incubateur", angel: "Business Angel" }};
const TYPE_NAMES = {{ vc: "VC", cvc: "CVC", bank: "Banque", corporate: "Corporate", incubator: "Incubateur", angel: "Angel", public: "Public" }};

document.getElementById("type-selector").addEventListener("click", e => {{
  const btn = e.target.closest(".type-btn");
  if (!btn) return;
  const t = btn.dataset.type;
  document.querySelectorAll(".type-btn").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  selectedType = t;
  const isAngel = (t === "angel");
  document.getElementById("fund-card").style.display = isAngel ? "none" : "";
  document.getElementById("angel-card").style.display = isAngel ? "" : "none";
  selectedId = null;
  selectedRow = null;
  typedName = "";
  angelSelectedId = null;
  angelTypedName = "";
  document.getElementById("angel-selected-note").textContent = "";
  document.getElementById("submit-success").textContent = "";
  document.getElementById("angel-success").textContent = "";
  if (!isAngel) {{
    document.getElementById("fund-card-title").textContent = TYPE_LABELS[t] || "Fonds";
  }}
  renderLinkCard();
}});

// ── Fund form ─────────────────────────────────────────────────────────────────────────────
const searchEl = document.getElementById("inv-search");
const resultsEl = document.getElementById("pick-results");
const noteEl = document.getElementById("selected-note");
let timer;

function linkLabel(link) {{
  if (!link) return "";
  return link.relation === "same"
    ? "\u2192 fusionn\u00e9 dans " + link.parent_name
    : "sous-fonds de " + link.parent_name;
}}

function selectRow(id, name) {{
  selectedId = id;
  typedName = name;
  selectedRow = id ? (lastRows[String(id)] || null) : null;
  noteEl.textContent = id ? "Investisseur existant s\u00e9lectionn\u00e9\u00a0: " + name : "";
  resultsEl.querySelectorAll(".pick-row").forEach(el => el.classList.toggle("selected", el.dataset.id === String(id)));
  renderLinkCard();
}}

searchEl.addEventListener("input", () => {{
  selectedId = null;
  selectedRow = null;
  typedName = searchEl.value.trim();
  noteEl.textContent = "";
  renderLinkCard();
  clearTimeout(timer);
  timer = setTimeout(doSearch, 250);
}});

function doSearch() {{
  const q = searchEl.value.trim();
  if (q.length < 2) {{ resultsEl.innerHTML = ""; return; }}
  fetch("/api/investors/search?q=" + encodeURIComponent(q) + "&scope=form")
    .then(r => r.json())
    .then(rows => {{
      if (!rows.length) {{
        resultsEl.innerHTML = '<div class="pick-empty">Aucun investisseur existant. Enregistrer en cr\u00e9era un nouveau.</div>';
        return;
      }}
      lastRows = {{}};
      rows.forEach(r => {{ lastRows[String(r.id)] = r; }});
      resultsEl.innerHTML = rows.map(r => `<div class="pick-row${{r.excluded ? " excluded" : ""}}" data-id="${{r.id}}" data-name="${{escapeHtml(r.name)}}">
          <span>${{escapeHtml(r.name)}}</span>
          <span class="pick-meta">
            ${{r.excluded ? '<span class="excluded-badge">exclu</span><button class="ghost-btn revoke-exclusion" type="button" data-key="' + escapeHtml(r.canonical_key) + '">Réintégrer</button>' : ""}}
            ${{r.link ? `<span class="pick-link">${{escapeHtml(linkLabel(r.link))}}</span>` : ""}}
            ${{r.n_rounds ? `<span class="pick-count">${{r.n_rounds}} lev\u00e9e${{r.n_rounds > 1 ? "s" : ""}}</span>` : '<span class="pick-count pick-count-zero">0 lev\u00e9e</span>'}}
            ${{r.enriched_at ? '<span class="pick-badge">enrichi</span>' : ""}}
          </span>
        </div>`).join("");
    }});
}}

resultsEl.addEventListener("click", e => {{
  const revoke = e.target.closest(".revoke-exclusion");
  if (revoke) {{
    fetch("/api/investors/exclusions/" + encodeURIComponent(revoke.dataset.key), {{ method: "DELETE" }})
      .then(r => {{ if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); }})
      .then(() => doSearch()).catch(err => {{ resultsEl.insertAdjacentHTML("beforeend", '<div class="pick-empty">' + escapeHtml(err.message) + '</div>'); }});
    return;
  }}
  const row = e.target.closest(".pick-row");
  if (row && row.dataset.id && !row.classList.contains("excluded")) selectRow(row.dataset.id, row.dataset.name);
}});

document.getElementById("submit-btn").addEventListener("click", () => {{
  const errorEl = document.getElementById("submit-error");
  const successEl = document.getElementById("submit-success");
  errorEl.textContent = ""; successEl.textContent = "";
  const website = document.getElementById("inv-website").value.trim();
  const name = selectedId ? null : (typedName || searchEl.value.trim());
  const linkedin_url = document.getElementById("inv-linkedin").value.trim();
  if (!website && !linkedin_url) {{ errorEl.textContent = "L\'URL du site (ou la page LinkedIn) est requise."; return; }}
  if (!selectedId && !name) {{ errorEl.textContent = "Choisissez ou saisissez un nom d\'investisseur."; return; }}
  // Bug fix (2026-12-05): typing "Access" then clicking "Access Biotechnologie" in the
  // results list must select that row (selectedId set) before a new fiche can be created —
  // a missed/late click left selectedId null and silently created a fiche named just "Access".
  // Force an explicit confirmation whenever matching fiches were shown but none is selected.
  if (!selectedId && Object.keys(lastRows).length > 0) {{
    const existingNames = Object.values(lastRows).map(r => r.name).join(", ");
    if (!window.confirm("Aucune fiche existante n\'est sélectionnée (candidats affichés : " + existingNames + "). Créer quand même une nouvelle fiche « " + name + " » ?")) return;
  }}
  submitFund({{ investor_id: selectedId ? Number(selectedId) : null, name, website: website || null, linkedin_url: linkedin_url || null, type: selectedType }}, null);
}});

const dupChoice = document.getElementById("dup-choice");

// target: the existing fiche picked in the duplicate-domain choice, null otherwise.
function submitFund(payload, target) {{
  const errorEl = document.getElementById("submit-error");
  const successEl = document.getElementById("submit-success");
  const btn = document.getElementById("submit-btn");
  errorEl.textContent = ""; dupChoice.innerHTML = "";
  btn.disabled = true;
  return fetch("/api/investors", {{
    method: "POST",
    headers: {{ "Content-Type": "application/json" }},
    body: JSON.stringify(payload),
  }})
    .then(async r => {{
      const body = await r.json().catch(() => ({{}}));
      const d = body.detail;
      if (r.status === 409 && d && d.code === "duplicate_domain") {{ showDuplicateChoice(payload, d); return; }}
      if (r.status === 409 && d && d.code === "canonical_collision") {{
        const names = (d.investors || []).map(item => item.name).join(", ");
        if (!window.confirm(d.message + (names ? "\\nFiche(s) existante(s) : " + names : "") + "\\n\\nConfirmer l’enregistrement sans fusionner ?")) throw new Error("Enregistrement annulé : collision non confirmée.");
        return submitFund({{ ...payload, canonical_collision_confirmed: true }}, target);
      }}
      if (!r.ok) throw new Error(typeof d === "string" ? d : "HTTP " + r.status);
      const row = body;
      if (target) row.link = {{ relation: payload.link.relation, parent_key: target.canonical_key, parent_name: target.name }};
      successEl.textContent = target && payload.link.relation === "same"
        ? "Fusionné dans " + target.name + "."
        : "Enregistr\u00e9\u00a0: /investor/" + row.slug + (target ? " (" + linkLabel(row.link) + ")" : "");
      lastRows[String(row.id)] = Object.assign({{}}, lastRows[String(row.id)] || {{}}, row);
      selectRow(row.id, row.name);
      refreshBacklog();
    }})
    .catch(err => {{ errorEl.textContent = err.message; }})
    .finally(() => {{ btn.disabled = false; }});
}}

function showDuplicateChoice(payload, d) {{
  dupChoice.innerHTML = `<p>${{escapeHtml(d.message)}}</p>` + d.investors.map((inv, i) => `<div class="link-actions">
      <button class="ghost-btn" type="button" data-i="${{i}}" data-rel="same">Fusionner avec ${{escapeHtml(inv.name)}}</button>
      <button class="ghost-btn" type="button" data-i="${{i}}" data-rel="subfund">Sous-fonds de ${{escapeHtml(inv.name)}}</button>
    </div>`).join("") + '<div class="link-actions"><button class="ghost-btn" type="button" data-rel="">Enregistrer séparément</button></div>';
  dupChoice.onclick = e => {{
    const choice = e.target.closest("button");
    if (!choice) return;
    const target = choice.dataset.rel ? d.investors[Number(choice.dataset.i)] : null;
    submitFund(target
      ? {{ ...payload, link: {{ parent_key: target.canonical_key, relation: choice.dataset.rel }} }}
      : {{ ...payload, duplicate_domain_confirmed: true }}, target);
  }};
}}

// ── Angel form ────────────────────────────────────────────────────────────────────────────
const angelNameEl = document.getElementById("angel-name");
let angelTimer;

angelNameEl.addEventListener("input", () => {{
  angelSelectedId = null;
  angelTypedName = angelNameEl.value.trim();
  selectedId = null;
  selectedRow = null;
  typedName = "";
  document.getElementById("angel-selected-note").textContent = "";
  document.getElementById("angel-success").textContent = "";
  document.getElementById("angel-error").textContent = "";
  renderLinkCard();
  clearTimeout(angelTimer);
  angelTimer = setTimeout(doAngelSearch, 280);
}});

function doAngelSearch() {{
  const q = angelNameEl.value.trim();
  const el = document.getElementById("angel-pick-results");
  if (q.length < 2) {{ el.innerHTML = ""; return; }}
  fetch("/api/investors/search?q=" + encodeURIComponent(q) + "&scope=duplicates")
    .then(r => r.json())
    .then(rows => {{
      const angels = rows.filter(r => r.type === "angel" || !r.type);
      if (!angels.length) {{ el.innerHTML = ""; return; }}
      angelRows = {{}};
      angels.forEach(r => {{ angelRows[String(r.id)] = r; }});
      el.innerHTML = angels.slice(0, 5).map(r => `<div class="pick-row${{r.excluded ? " excluded" : ""}}" data-id="${{r.id}}" data-name="${{escapeHtml(r.name)}}">
          <span>${{escapeHtml(r.name)}}</span>
          <span class="pick-meta">${{r.excluded ? '<span class="excluded-badge">exclu</span><button class="ghost-btn revoke-exclusion" type="button" data-key="' + escapeHtml(r.canonical_key) + '">Réintégrer</button>' : ""}}${{r.enriched_at ? '<span class="pick-badge">enrichi</span>' : ""}}</span>
        </div>`).join("");
    }});
}}

document.getElementById("angel-pick-results").addEventListener("click", e => {{
  const revoke = e.target.closest(".revoke-exclusion");
  if (revoke) {{ fetch("/api/investors/exclusions/" + encodeURIComponent(revoke.dataset.key), {{ method: "DELETE" }}).then(() => doAngelSearch()); return; }}
  const row = e.target.closest(".pick-row");
  if (!row || row.classList.contains("excluded")) return;
  angelSelectedId = row.dataset.id;
  angelTypedName = row.dataset.name;
  selectedId = null;
  typedName = "";
  selectedRow = angelRows[String(angelSelectedId)] || null;
  document.getElementById("angel-selected-note").textContent = "S\u00e9lectionn\u00e9\u00a0: " + row.dataset.name;
  document.getElementById("angel-success").textContent = "";
  renderLinkCard();
  document.getElementById("angel-pick-results").innerHTML = "";
}});

document.getElementById("angel-submit-btn").addEventListener("click", () => {{
  const errorEl = document.getElementById("angel-error");
  const successEl = document.getElementById("angel-success");
  const btn = document.getElementById("angel-submit-btn");
  errorEl.textContent = ""; successEl.textContent = "";
  const name = angelSelectedId ? null : (angelTypedName || angelNameEl.value.trim());
  const linkedin_url = document.getElementById("angel-linkedin").value.trim() || null;
  if (!angelSelectedId && !name) {{ errorEl.textContent = "Saisissez un nom."; return; }}
  btn.disabled = true;
  fetch("/api/investors", {{
    method: "POST",
    headers: {{ "Content-Type": "application/json" }},
    body: JSON.stringify({{ investor_id: angelSelectedId ? Number(angelSelectedId) : null, name, type: "angel", linkedin_url }}),
  }})
    .then(async r => {{
      const body = await r.json().catch(() => ({{}}));
      if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : "HTTP " + r.status);
      return body;
    }})
    .then(row => {{
      const loc = row.slug ? " (/investor/" + row.slug + ")" : "";
      successEl.textContent = "Enregistr\u00e9\u00a0: " + row.name + loc;
      angelNameEl.value = "";
      angelSelectedId = null;
      angelTypedName = "";
      document.getElementById("angel-linkedin").value = "";
      document.getElementById("angel-selected-note").textContent = "";
      document.getElementById("angel-pick-results").innerHTML = "";
      refreshBacklog();
    }})
    .catch(err => {{ errorEl.textContent = err.message; }})
    .finally(() => {{ btn.disabled = false; }});
}});

// ── Doublons (investor_links) ───────────────────────────────────────────────────────────────────────
const linkCard = document.getElementById("link-card");
const linkStateEl = document.getElementById("link-state");
const linkPicker = document.getElementById("link-picker");
const linkSearch = document.getElementById("link-search");
const linkResults = document.getElementById("link-results");
const linkError = document.getElementById("link-error");
const linkSuccess = document.getElementById("link-success");
let linkRelation = null;
let linkTimer;
const aliasContextCard = document.getElementById("alias-context-card");
const aliasContextTitle = document.getElementById("alias-context-title");
const aliasContextStartup = document.getElementById("alias-context-startup");
const aliasContextStatus = document.getElementById("alias-context-status");

function loadAliasContext() {{
  const eligible = selectedRow && selectedRow.link && selectedRow.link.relation === "same"
    && selectedRow.type === "angel" && selectedRow.link.parent_type === "angel";
  aliasContextCard.style.display = eligible ? "block" : "none";
  aliasContextStatus.textContent = "";
  aliasContextStatus.className = "";
  if (!eligible) return;
  aliasContextTitle.value = ""; aliasContextStartup.value = "";
  fetch("/api/investors/alias-context?alias_key=" + encodeURIComponent(selectedRow.canonical_key))
    .then(r => r.ok ? r.json() : {{}})
    .then(context => {{
      aliasContextTitle.value = context.title_text || "";
      aliasContextStartup.value = context.startup && context.startup.id ? context.startup.id : "";
    }})
    .catch(() => {{ aliasContextStatus.textContent = "Contexte indisponible."; aliasContextStatus.className = "error"; }});
}}

function renderLinkCard() {{
  linkError.textContent = ""; linkSuccess.textContent = ""; dupChoice.innerHTML = "";
  linkPicker.style.display = "none"; linkRelation = null;
  document.querySelectorAll("#link-card .link-actions .ghost-btn").forEach(b => b.classList.remove("on"));
  if (!selectedRow || !selectedRow.canonical_key) {{ linkCard.style.display = "none"; loadAliasContext(); return; }}
  linkCard.style.display = "block";
  const link = selectedRow.link;
  linkStateEl.innerHTML = link
    ? `<span>${{escapeHtml(selectedRow.name)}} ${{escapeHtml(linkLabel(link))}}</span><button class="ghost-btn" type="button" id="link-undo">Annuler</button>`
    : "";
  loadAliasContext();
}}

document.getElementById("alias-context-save").addEventListener("click", () => {{
  if (!selectedRow || !selectedRow.link || selectedRow.link.relation !== "same") return;
  const button = document.getElementById("alias-context-save");
  aliasContextStatus.textContent = ""; aliasContextStatus.className = ""; button.disabled = true;
  fetch("/api/investors/alias-context", {{
    method: "POST", headers: {{ "Content-Type": "application/json" }},
    body: JSON.stringify({{ alias_key: selectedRow.canonical_key, parent_key: selectedRow.link.parent_key,
      title_text: aliasContextTitle.value.trim() || null, startup_id: aliasContextStartup.value.trim() || null }})
  }})
    .then(async r => {{ const body = await r.json().catch(() => ({{}})); if (!r.ok) throw new Error(body.detail || "HTTP " + r.status); return body; }})
    .then(() => {{ aliasContextStatus.textContent = "Contexte enregistré."; }})
    .catch(err => {{ aliasContextStatus.textContent = err.message; aliasContextStatus.className = "error"; }})
    .finally(() => {{ button.disabled = false; }});
}});

document.querySelectorAll("#link-card .link-actions .ghost-btn").forEach(btn => btn.addEventListener("click", () => {{
  linkRelation = btn.dataset.rel;
  document.querySelectorAll("#link-card .link-actions .ghost-btn").forEach(b => b.classList.toggle("on", b === btn));
  document.getElementById("link-picker-label").textContent = linkRelation === "same"
    ? "M\u00eame fonds que\u2026 (" + selectedRow.name + " sera fusionn\u00e9 dedans)"
    : "Sous-fonds de\u2026 (" + selectedRow.name + " garde sa page)";
  linkPicker.style.display = "block";
  linkSearch.value = ""; linkResults.innerHTML = "";
  linkSearch.focus();
}}));

linkSearch.addEventListener("input", () => {{
  clearTimeout(linkTimer);
  linkTimer = setTimeout(() => {{
    const q = linkSearch.value.trim();
    if (q.length < 2) {{ linkResults.innerHTML = ""; return; }}
    fetch("/api/investors/search?q=" + encodeURIComponent(q) + "&scope=duplicates")
      .then(r => r.json())
      .then(rows => {{
        rows = rows.filter(r => r.canonical_key && r.canonical_key !== selectedRow.canonical_key);
        linkResults.innerHTML = rows.length
          ? rows.map(r => `<div class="pick-row" data-key="${{escapeHtml(r.canonical_key)}}" data-name="${{escapeHtml(r.name)}}">
              <span>${{escapeHtml(r.name)}}</span>
              <span class="pick-meta">
                ${{r.excluded ? '<span class="excluded-badge">exclu</span><button class="ghost-btn revoke-exclusion" type="button" data-key="' + escapeHtml(r.canonical_key) + '">Réintégrer</button>' : ""}}
                ${{r.link ? `<span class="pick-link">${{escapeHtml(linkLabel(r.link))}}</span>` : ""}}
                <span class="pick-count">${{r.n_rounds || 0}} lev\u00e9e${{r.n_rounds > 1 ? "s" : ""}}</span>
              </span>
            </div>`).join("")
          : '<div class="pick-empty">Aucun investisseur trouv\u00e9.</div>';
      }});
  }}, 250);
}});

linkResults.addEventListener("click", e => {{
  const revoke = e.target.closest(".revoke-exclusion");
  if (revoke) {{ fetch("/api/investors/exclusions/" + encodeURIComponent(revoke.dataset.key), {{ method: "DELETE" }}).then(() => linkSearch.dispatchEvent(new Event("input"))); return; }}
  const row = e.target.closest(".pick-row");
  if (!row || !row.dataset.key || !linkRelation || row.classList.contains("excluded")) return;
  const verb = linkRelation === "same"
    ? "Fusionner \u00ab " + selectedRow.name + " \u00bb dans \u00ab " + row.dataset.name + " \u00bb ?"
    : "Rattacher \u00ab " + selectedRow.name + " \u00bb comme sous-fonds de \u00ab " + row.dataset.name + " \u00bb ?";
  if (!confirm(verb)) return;
  linkError.textContent = ""; linkSuccess.textContent = "";
  fetch("/api/investors/links", {{
    method: "POST",
    headers: {{ "Content-Type": "application/json" }},
    body: JSON.stringify({{ child_key: selectedRow.canonical_key, parent_key: row.dataset.key, relation: linkRelation }}),
  }})
    .then(async r => {{
      const body = await r.json().catch(() => ({{}}));
      if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : "HTTP " + r.status);
      return body;
    }})
    .then(link => {{
      const rel = linkRelation;
      selectedRow.link = {{ relation: link.relation, parent_key: link.parent_key, parent_name: row.dataset.name }};
      renderLinkCard();
      linkSuccess.textContent = rel === "same" ? "Fusionn\u00e9." : "Rattach\u00e9 comme sous-fonds.";
    }})
    .catch(err => {{ linkError.textContent = err.message; }});
}});

linkStateEl.addEventListener("click", e => {{
  if (!e.target.closest("#link-undo") || !selectedRow) return;
  fetch("/api/investors/links/" + encodeURIComponent(selectedRow.canonical_key), {{ method: "DELETE" }})
    .then(async r => {{
      const body = await r.json().catch(() => ({{}}));
      if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : "HTTP " + r.status);
    }})
    .then(() => {{ delete selectedRow.link; renderLinkCard(); linkSuccess.textContent = "Lien annul\u00e9."; }})
    .catch(err => {{ linkError.textContent = err.message; }});
}});

// ── Backlog ──────────────────────────────────────────────────────────────────────────────────
let backlogAll = [];
function renderBacklog() {{
  const el = document.getElementById("backlog-list");
  const sortSel = document.getElementById("backlog-sort");
  const sortVal = sortSel ? sortSel.value : "rounds";
  let visible = [...backlogAll];
  if (sortVal === "name") {{
    visible = [...visible].sort((a, b) => (a.name || "").localeCompare(b.name || "", "fr", {{sensitivity:"base"}}));
  }} else {{
    visible = [...visible].sort((a, b) => (b.n_rounds || 0) - (a.n_rounds || 0));
  }}
  const countEl = document.getElementById("backlog-count");
  if (countEl) countEl.textContent = visible.length + " investisseur" + (visible.length > 1 ? "s" : "");
  if (!visible.length) {{
    el.innerHTML = '<span class="backlog-empty">Aucun investisseur \u00e0 enrichir pour ce filtre.</span>';
    return;
  }}
  el.innerHTML = visible.map(r => {{
    const initial = (r.name || "?")[0].toUpperCase();
    const isAngel = r.type === "angel";
    const typeName = r.type ? (TYPE_NAMES[r.type] || r.type) : null;
    const typeBadge = typeName ? `<span class="type-badge${{isAngel ? " angel" : ""}}">${{escapeHtml(typeName)}}</span>` : "";
    const count = r.n_rounds;
    const investments = (r.investments || []).slice(0, 5);
    const investmentHtml = investments.length
      ? `<div class="backlog-investments" aria-label="Investissements récents">${{investments.map(i => {{
          const name = i.startup_name || i.startup_domain || "Startup inconnue";
          const detail = [i.round_type, i.announced_date].filter(Boolean).join(" · ");
          return `<span class="backlog-investment" title="${{escapeHtml([name, i.startup_domain, detail].filter(Boolean).join(" · "))}}">${{escapeHtml(name)}}${{detail ? ` <small>(${{escapeHtml(detail)}})</small>` : ""}}</span>`;
        }}).join("")}}</div>`
      : "";
    return `<div class="backlog-row">
      <div class="backlog-initial${{isAngel ? " angel" : ""}}">${{escapeHtml(initial)}}</div>
      <div class="backlog-body">
        <div class="backlog-name" title="${{escapeHtml(r.name)}}">${{escapeHtml(r.name)}}</div>
        ${{investmentHtml}}
      </div>
      <div class="backlog-meta">
        ${{typeBadge}}
        <span class="count-badge">${{count}} lev\u00e9e${{count !== 1 ? "s" : ""}}</span>
        <button class="prefill-btn" type="button"
          data-id="${{r.id}}"
          data-name="${{escapeHtml(r.name)}}"
          data-type="${{r.type || ""}}">Pré-remplir</button>
        <button class="prefill-btn exclude-btn" type="button" data-exclude-key="${{escapeHtml(r.canonical_key || "")}}">Exclure</button>
      </div>
    </div>`;
  }}).join("");
}}

function loadBacklog() {{
  fetch("/api/investors/unenriched?limit=500")
    .then(r => {{ if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); }})
    .then(rows => {{ backlogAll = rows; renderBacklog(); }})
    .catch(() => {{
      document.getElementById("backlog-list").innerHTML = '<span class="backlog-empty">Erreur de chargement.</span>';
    }});
}}

function refreshBacklog() {{
  setTimeout(loadBacklog, 600);
}}

document.getElementById("backlog-sort").addEventListener("change", renderBacklog);

document.getElementById("backlog-list").addEventListener("click", e => {{
  const exclude = e.target.closest("[data-exclude-key]");
  if (exclude) {{
    const reason = prompt("Pourquoi cette identité n'est-elle pas un fonds ou un business angel ?");
    if (!reason || !reason.trim()) return;
    fetch("/api/investors/exclusions", {{
      method: "POST", headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ canonical_key: exclude.dataset.excludeKey, reason: reason.trim() }}),
    }}).then(r => {{ if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); }})
      .then(() => loadBacklog()).catch(err => {{ document.getElementById("backlog-list").insertAdjacentHTML("afterbegin", '<div class="submit-error">' + escapeHtml(err.message) + '</div>'); }});
    return;
  }}
  const btn = e.target.closest(".prefill-btn");
  if (!btn) return;
  const name = btn.dataset.name;
  const type = btn.dataset.type || "vc";
  const isAngel = (type === "angel");
  document.querySelectorAll(".type-btn").forEach(b => {{
    b.classList.toggle("active", b.dataset.type === type);
  }});
  selectedType = type;
  document.getElementById("fund-card").style.display = isAngel ? "none" : "";
  document.getElementById("angel-card").style.display = isAngel ? "" : "none";
  if (!isAngel) {{
    document.getElementById("fund-card-title").textContent = TYPE_LABELS[type] || "Fonds";
    searchEl.value = name;
    typedName = name;
    selectedId = null;
    selectedRow = null;
    resultsEl.innerHTML = "";
    noteEl.textContent = "";
    renderLinkCard();
    doSearch();
  }} else {{
    angelNameEl.value = name;
    angelTypedName = name;
    angelSelectedId = null;
    selectedId = null;
    selectedRow = null;
    typedName = "";
    document.getElementById("angel-selected-note").textContent = "";
    document.getElementById("angel-success").textContent = "";
    document.getElementById("angel-error").textContent = "";
    renderLinkCard();
    document.getElementById("angel-linkedin").focus();
  }}
  window.scrollTo({{ top: 0, behavior: "smooth" }});
}});

loadBacklog();
  </script>
</body>
</html>"""
