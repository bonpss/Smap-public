"""The startup page (one startup's neighbourhood) and the owner's full graph. Both carry the funding panel, which
is empty unless FUNDING_PROTO=1 (funding/panel.py), so they are built after funding.panel is imported."""
from funding import panel as funding_panel
from web.templates.brand import FAVICON_LINKS, LOGO_CSS, logo_link
from web.templates.theme import (JS_GRAPH_LINK, JS_NODE_INITIAL_FILL, JS_SURFACE, JS_TEXT, SECTOR_COLORS_JS,
                                 SECTOR_TEXT_CLOSE_JS, SECTOR_TEXT_OPEN_JS, THEME_CSS)
from web.templates.search_match import ESCAPE_HTML_JS, SEARCH_MATCH_JS
from web.templates.topbar_search import TOPBAR_SEARCH_CSS, TOPBAR_SEARCH_HTML, TOPBAR_SEARCH_JS
from web.templates.tour import STARTUP_TOUR_JS, TOUR_CSS, TOUR_JS


# Logo download button in the startup panel (startup page and full graph).
# Off for now (2026-09-28): logos are still scraped and shown, only the
# download button is hidden. Flip to True to bring it back.
LOGO_DOWNLOAD_ENABLED = False

# Identity metadata is separate from the coloured sector badges on both fiches.
IDENTITY_CSS = """    #panel-identity { display: flex; flex-wrap: wrap; gap: 4px 16px; font-size: 12.5px; line-height: 1.5; color: var(--text-2); }
    #panel-identity:empty { display: none; }
    .identity-label { color: var(--text-muted); }
"""
IDENTITY_HTML = '<div id="panel-identity" aria-label="Identité de la startup"></div>'
IDENTITY_JS = """function renderIdentity(node) {
  const container = document.getElementById("panel-identity");
  container.replaceChildren();
  const fields = [
    ["Siège", typeof node.country === "string" ? node.country.trim() : ""],
    ["Fondée en", Number.isInteger(node.founding_year) ? String(node.founding_year) : ""]
  ];
  for (const [label, value] of fields) {
    if (!value) continue;
    const item = document.createElement("span");
    const caption = document.createElement("span");
    caption.className = "identity-label";
    caption.textContent = label + " · ";
    item.append(caption, document.createTextNode(value));
    container.append(item);
  }
}
"""

# Full graph layout cache (2026-10-25). Laying out ~4,400 nodes / ~10,000 links from scratch blocks the page for
# seconds; the final positions are kept in localStorage, keyed by domain, so a later load seeds every known node
# where it was and only settles the newcomers (each placed next to a linked neighbour). Bump the version in the key
# to discard every saved layout after a change to the forces. Any storage failure (quota, private mode, corrupt JSON,
# oversized entry) just means the full layout runs, as before.
GRAPH_POS_CACHE_JS = r"""const GRAPH_POS_KEY = "smap.graph.positions.v1";
const GRAPH_POS_MAX_CHARS = 1500000;   // ~1.5 MB of JSON, about 15,000 nodes; above that nothing is cached
function graphPosLoad() {
  try {
    const raw = window.localStorage.getItem(GRAPH_POS_KEY);
    if (!raw || raw.length > GRAPH_POS_MAX_CHARS) return null;
    const data = JSON.parse(raw);
    return data && data.v === 1 && data.pos && typeof data.pos === "object" ? data.pos : null;
  } catch (e) { return null; }
}
function graphPosSave(nodes) {
  try {
    const pos = {};
    for (const n of nodes) {
      if (Number.isFinite(n.x) && Number.isFinite(n.y)) pos[n.domain] = [Math.round(n.x), Math.round(n.y)];
    }
    const raw = JSON.stringify({ v: 1, pos: pos });
    if (raw.length > GRAPH_POS_MAX_CHARS) { window.localStorage.removeItem(GRAPH_POS_KEY); return; }
    window.localStorage.setItem(GRAPH_POS_KEY, raw);
  } catch (e) { /* quota or storage disabled: the next load runs the full layout */ }
}
// Seeds n.x / n.y from the saved layout, before d3.forceSimulation() sees the nodes (it only places nodes whose x/y
// are unset). Returns -1 when there is no usable cache (none, or under half of today's nodes known): the caller then
// runs the full layout. Otherwise returns how many nodes were new.
function graphPosSeed(nodes, links, W, H) {
  const pos = graphPosLoad();
  if (!pos) return -1;
  const saved = n => {
    const p = pos[n.domain];
    return Array.isArray(p) && Number.isFinite(p[0]) && Number.isFinite(p[1]) ? p : null;
  };
  const known = nodes.filter(saved);
  if (!known.length || known.length < nodes.length / 2) return -1;
  // Re-centre on today's viewport, which is what forceCenter would do on its first tick.
  let mx = 0, my = 0;
  for (const n of known) { const p = saved(n); mx += p[0]; my += p[1]; }
  const dx = W / 2 - mx / known.length, dy = H / 2 - my / known.length;
  for (const n of known) { const p = saved(n); n.x = p[0] + dx; n.y = p[1] + dy; }
  const byDomain = new Map(nodes.map(n => [n.domain, n]));
  const neighbours = new Map();
  const addNeighbour = (a, b) => { if (!neighbours.has(a)) neighbours.set(a, []); neighbours.get(a).push(b); };
  for (const l of links) { addNeighbour(l.source, l.target); addNeighbour(l.target, l.source); }
  let pending = nodes.filter(n => !Number.isFinite(n.x));
  const fresh = pending.length;
  // A few passes, so a newcomer linked only to another newcomer still lands next to its cluster.
  for (let pass = 0; pass < 3 && pending.length; ++pass) {
    pending = pending.filter(n => {
      const anchor = (neighbours.get(n.domain) || []).map(d => byDomain.get(d)).find(m => m && Number.isFinite(m.x));
      if (!anchor) return true;
      const a = Math.random() * 2 * Math.PI;
      n.x = anchor.x + 40 * Math.cos(a); n.y = anchor.y + 40 * Math.sin(a);
      return false;
    });
  }
  for (const n of pending) { n.x = W / 2 + (Math.random() - 0.5) * 200; n.y = H / 2 + (Math.random() - 0.5) * 200; }
  return fresh;
}
"""

# Mobile bottom sheet (Julien, 2026-10-10): on a phone the panel covers most of the graph, and its ✕ closed it for
# good. The ✕ gives way to a ⌄ that slides the sheet down out of the way and leaves a "⌃ <name>" pill at the bottom
# to bring it back; selecting another node brings it back too. Desktop keeps the side panel and its ✕ unchanged.
_ICON_CHEVRON_DOWN = ('<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" '
                      'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>')
_ICON_CHEVRON_UP = ('<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" '
                    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 15l6-6 6 6"/></svg>')
SHEET_CSS = """    #panel-collapse, #sheet-reopen { display: none; }
    @media (max-width: 768px) {
      #panel { transition: transform 0.25s ease; }
      #panel.sheet-collapsed { transform: translateY(110%); box-shadow: none; }
      #panel-close { display: none !important; }
      /* sticky, not absolute: #panel scrolls, and the way down must stay in reach wherever the reader is in it.
         First flex item of the column; its negative bottom margin (height + the panel's 16px gap) keeps it out of
         the flow, so the logo row stays where it was. */
      #panel-collapse {
        display: flex; position: sticky; top: 0; align-self: flex-end; flex-shrink: 0;
        margin: -12px -8px -52px 0; width: 36px; height: 36px;
        align-items: center; justify-content: center; background: var(--surface);
        border: 1px solid var(--border); border-radius: 50%; color: var(--text-muted); cursor: pointer; z-index: 1;
      }
      #panel-title { padding-right: 40px; }
      #sheet-reopen {
        position: fixed; left: 50%; bottom: calc(16px + env(safe-area-inset-bottom, 0px));
        transform: translateX(-50%); z-index: 16; max-width: calc(100% - 32px);
        align-items: center; gap: 8px; padding: 10px 16px 10px 12px;
        background: var(--bg); color: var(--text); border: 1px solid var(--border); border-radius: 999px;
        box-shadow: 0 4px 16px rgba(var(--text-rgb), 0.15); font: inherit; font-size: 14px; font-weight: 600; cursor: pointer;
      }
      #sheet-reopen.show { display: flex; }
      #sheet-reopen-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    }
"""
SHEET_BUTTON = ('<button id="panel-collapse" type="button" aria-label="Descendre la fiche" title="Descendre la fiche">'
                + _ICON_CHEVRON_DOWN + '</button>')
SHEET_REOPEN = ('<button id="sheet-reopen" type="button" aria-label="Remonter la fiche">' + _ICON_CHEVRON_UP
                + '<span id="sheet-reopen-name"></span></button>')
SHEET_JS = """function sheetCollapse(collapsed) {
  const panel = document.getElementById("panel");
  panel.classList.toggle("sheet-collapsed", collapsed);
  document.getElementById("sheet-reopen-name").textContent = document.getElementById("panel-name").textContent;
  document.getElementById("sheet-reopen").classList.toggle("show", collapsed);
}
document.getElementById("panel-collapse").addEventListener("click", () => sheetCollapse(true));
document.getElementById("sheet-reopen").addEventListener("click", () => sheetCollapse(false));
"""

# The startup page is a reading page (Julien, 2026-12-09, mockup « C v2 »): the fiche on the left, the competitor
# graph shrunk to a card on the right with the list of competitors under it. It used to be the full-screen graph with
# a side panel, which is what /graph (GLOBAL_GRAPH_HTML) still is -- the two pages no longer share their layout CSS.
# Keep the prototype's optional funding surface absent when the feature flag is off; this is also what lets the
# existing flag-off contract prove that no funding markup leaked into either page.
PF_ID = "panel-funding" if funding_panel.ENABLED else ""
GRAPH_HTML_TEMPLATE = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title id="page-title">Loading…</title>
{FAVICON_LINKS}  <style>
{THEME_CSS}    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ background: var(--bg); color: var(--text); font-family: var(--font-body); }}

    #topbar {{
      position: sticky; top: 0; z-index: 10;
      height: 48px; background: var(--bg); border-bottom: 1px solid var(--border);
      display: flex; align-items: center; padding: 0 16px; gap: 14px;
    }}
    /* the optional top banner owns its own offset */
{LOGO_CSS}    /* The Kinn logo is the way back home (2026-10-10; it replaced a ← arrow, id kept for the tour). */
    #back {{ --logo-h: 22px; --logo-shift: -1px; }}
    /* The startup's name is no longer shown next to the logo (Julien, 2026-10-10); the element stays because the
       page script and the tour read its text. */
    #page-name {{ display: none; font-size: 14px; font-weight: 600; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
{TOPBAR_SEARCH_CSS}
    #main {{
      display: grid; grid-template-columns: minmax(0, 680px) 400px; justify-content: center; align-items: start;
      gap: 28px 48px; padding: 28px 32px 48px;
    }}
    /* #panel is the fiche's main column (the id is the one the funding panel, the editors and the tour know) */
    #panel {{ display: flex; flex-direction: column; gap: 22px; min-width: 0; }}
    /* The startup fiche is a normal reading page; the bottom-sheet controls belong only to /graph. */
    #panel-collapse, #sheet-reopen {{ display: none; }}
    #panel-head {{ display: flex; align-items: center; gap: 16px; }}
    #panel-logo-row {{ display: flex; align-items: center; gap: 10px; flex-shrink: 0; }}
    #panel-logo {{
      width: 64px; height: 64px; border-radius: 12px; object-fit: contain;
      background: var(--text); border: 1px solid var(--border); padding: 10px;
    }}
    #panel-logo-initial {{
      width: 64px; height: 64px; border-radius: 12px;
      display: none; align-items: center; justify-content: center;
      font-size: 28px; font-weight: 700;
    }}
    #panel-logo-download {{
      display: none; width: 28px; height: 28px; align-items: center; justify-content: center;
      background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px;
      color: var(--text-faint); text-decoration: none; font-size: 15px; flex-shrink: 0;
      transition: background 0.15s, color 0.15s;
    }}
    #panel-logo-download:hover {{ background: var(--border); color: var(--text); }}
    #panel-headtext {{ min-width: 0; }}
    /* name + "(racheté par …)" share one row and wrap flush left (2026-10-09) */
    #panel-title {{ display: flex; flex-wrap: wrap; align-items: baseline; column-gap: 8px; row-gap: 2px; }}
    #panel-name {{ font-family: var(--font-display); font-size: 28px; font-weight: 700; color: var(--text); line-height: 1.2; }}
    /* the original non-Latin brand (compspro.name_native) beside the Latin name, discreet */
    #panel-name-native {{ font-size: 15px; font-weight: 500; color: var(--text-muted); line-height: 1.3; }}
    #panel-name-native:empty {{ display: none; }}
    /* former names (startup_name_aliases) under the title, discreet like the native name */
    #panel-former-names {{ font-size: 13px; color: var(--text-muted); line-height: 1.3; }}
    #panel-former-names:empty {{ display: none; }}
    /* subsectors read as one line under the name; the coloured sector chips sit below */
    #panel-subsectors {{ font-size: 13.5px; color: var(--text-muted); line-height: 1.4; margin-top: 3px; }}
    #panel-subsectors:empty {{ display: none; }}
    .subsector-tag + .subsector-tag::before {{ content: " · "; }}
    #panel-chips {{ display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }}
    .badges {{ display: flex; flex-wrap: wrap; gap: 6px; margin-right: auto; }}
    .badge {{ font-size: 12.5px; padding: 4px 11px; border-radius: 20px; font-weight: 600; color: var(--on-sector); white-space: nowrap; }}
    #panel-headtext {{ min-width: 0; }}
    #panel-links {{ display: flex; gap: 8px; }}
    .panel-icon-link {{
      display: inline-flex; align-items: center; justify-content: center; width: 34px; height: 34px;
      background: var(--surface); border: 1px solid var(--border); border-radius: 8px; color: var(--text-muted);
      text-decoration: none; transition: background-color 0.15s, color 0.15s, border-color 0.15s, scale 0.12s;
    }}
    .panel-icon-link:hover {{ background: var(--surface-2); border-color: var(--border-strong); color: var(--text); }}
    #panel-linkedin:hover {{ color: var(--info); }}
    #fiche-facts {{
      display: grid; grid-template-columns: 1fr 1fr; gap: 1px; background: var(--border);
      border: 1px solid var(--border); border-radius: 10px; overflow: hidden;
    }}
    #fiche-facts[hidden] {{ display: none; }}
    #fiche-facts > div {{ background: var(--surface); padding: 10px 12px; min-width: 0; }}
    /* an odd last cell spans the row instead of leaving an empty one */
    #fiche-facts > div:last-child:nth-child(odd) {{ grid-column: 1 / -1; }}
    #fiche-facts dt {{ font-size: 11.5px; color: var(--text-faint); margin-bottom: 3px; }}
    #fiche-facts dd {{ font-size: 14px; font-weight: 600; line-height: 1.35; overflow-wrap: anywhere; }}
    #fiche-facts dd span {{ display: block; font-weight: 400; font-size: 12px; color: var(--text-muted); }}
    #panel-desc:empty {{ display: none; }}
{IDENTITY_CSS}    #panel-desc {{ font-size: 14px; color: var(--text-muted); line-height: 1.65; }}
{funding_panel.PANEL_CSS}
    /* the funding panel's rules were written for the side panel of /graph; on the reading page it loses its top
       rule and its section titles read as titles */
    #{PF_ID} {{ margin-top: 0; border-top: 0; padding-top: 0; }}
    #{PF_ID}:empty {{ display: none; }}
    #{PF_ID} h4 {{ margin: 28px 0 10px; font-size: 13px; letter-spacing: 0; text-transform: none; color: var(--text); }}
    #{PF_ID} h4:first-child {{ margin-top: 0; }}
    #{PF_ID} h4 small {{ margin-left: 6px; font-size: 11.5px; font-weight: 400; color: var(--text-faint); }}
    #{PF_ID} .pf-note {{ margin: 24px 0 0; }}
    #{PF_ID} .pf-round-investors {{ padding-left: 104px; }}
    #{PF_ID} .pf-chev {{ display: inline-block; flex: 0 0 auto; font-size: 10px; color: var(--text-faint); }}
    #{PF_ID} .pf-item.open .pf-chev {{ transform: rotate(90deg); }}
    .pf-frise {{ display: flex; overflow-x: auto; margin: 4px 0 16px; padding-bottom: 4px; }}
    .pf-frise-pt {{
      flex: 1 0 76px; display: flex; flex-direction: column; align-items: center; text-align: center;
      font-size: 11.5px; line-height: 1.35; color: var(--text-2);
    }}
    .pf-frise-pt b {{ font-size: 13px; color: var(--text); font-variant-numeric: tabular-nums; }}
    .pf-frise-pt span {{ flex: 1; }}  /* a 2-line stage label grows here, so every dot stays on the same line */
    .pf-frise-pt i {{ position: relative; align-self: stretch; height: 22px; margin: 2px 0; }}
    .pf-frise-pt i::before {{ content: ""; position: absolute; left: 0; right: 0; top: 10px; height: 2px; background: var(--border-strong); }}
    .pf-frise-pt i::after {{
      content: ""; position: absolute; left: 50%; top: 5px; width: 12px; height: 12px; margin-left: -6px;
      border-radius: 50%; background: var(--accent); border: 2px solid var(--bg);
    }}
    .pf-frise-pt small {{ font-size: 11.5px; color: var(--text-faint); white-space: nowrap; }}

    #fiche-side {{ position: sticky; top: 72px; max-height: calc(100vh - 96px); overflow-y: auto; }}
    #fiche-card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; }}
    #graph-col {{ position: relative; height: 300px; }}
    svg#graph {{ width: 100%; height: 100%; display: block; }}
    #empty-msg {{
      position: absolute; top: 50%; left: 50%; transform: translate(-50%,-50%);
      color: var(--text-faint); font-size: 14px; text-align: center;
    }}
    #comp-list {{ padding: 12px 12px 10px; border-top: 1px solid var(--border); }}
    #comp-list[hidden] {{ display: none; }}
    #comp-list h4 {{ margin: 0 4px 6px; font-size: 13px; font-weight: 600; color: var(--text); }}
    #comp-list h4 small {{ margin-left: 6px; font-size: 11.5px; font-weight: 400; color: var(--text-faint); }}
    .comp {{
      display: flex; align-items: center; gap: 10px; padding: 6px 4px; border-radius: 6px;
      color: var(--text); text-decoration: none; font-size: 13px; transition: background-color 0.15s;
    }}
    .comp[hidden] {{ display: none; }}
    .comp:hover, .comp.on {{ background: var(--surface-2); }}
    .comp:focus-visible {{ outline: 2px solid var(--accent); outline-offset: -2px; }}
    .comp-logo {{
      position: relative; flex: 0 0 24px; height: 24px; border-radius: 6px; overflow: hidden;
      display: flex; align-items: center; justify-content: center; font-size: 11px; font-weight: 700;
    }}
    .comp-logo img {{ position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; padding: 2px; }}
    .comp-text {{ min-width: 0; display: flex; flex-direction: column; }}
    .comp-name small {{ font-size: 11.5px; color: var(--text-faint); }}
    .comp-sub {{ font-size: 11.5px; color: var(--text-faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
    #comp-more {{ background: none; border: 0; padding: 6px 4px; color: var(--accent-700); font: inherit; font-size: 12.5px; cursor: pointer; }}
    #comp-more:hover {{ text-decoration: underline; }}

    .node circle {{ cursor: pointer; stroke-width: 2px; transition: stroke 0.15s; }}
    .node.center circle {{ cursor: default; }}
    .node.on circle {{ stroke: var(--accent); stroke-width: 3px; }}
    .node text {{ font-size: 11px; fill: var(--text); pointer-events: none; }}
    .link {{ stroke: var(--text-muted); stroke-opacity: 0.3; stroke-width: 1.5px; fill: none; transition: stroke 0.15s, stroke-opacity 0.15s; }}
    .link.on {{ stroke: var(--accent); stroke-opacity: 1; stroke-width: 2.5px; }}

    /* One column under 900px: identity and key facts, then the graph card, then the text (Julien's mobile order). */
    @media (max-width: 900px) {{
      #main {{ grid-template-columns: minmax(0, 1fr); gap: 18px; padding: 18px 16px 40px; }}
      #panel {{ display: contents; }}
      #panel-head, #panel-chips, #fiche-facts {{ order: 1; }}
      #fiche-side {{ order: 2; position: static; max-height: none; overflow: visible; }}
      #panel-desc, #{PF_ID} {{ order: 3; }}
      #panel-name {{ font-size: 24px; }}
      #{PF_ID} .pf-round-investors {{ padding-left: 8px; }}
    }}

    /* Arrival (2026-12-09): sections fade and rise in a short stagger once the startup's data is there; what the
       funding request fills later rises in when it lands. Opacity and transform only, nothing waits on it. */
    @media (prefers-reduced-motion: no-preference) {{
      .fiche-ready #panel-head, .fiche-ready #panel-chips, .fiche-ready #panel-desc, .fiche-ready #fiche-side,
      #fiche-facts > div, #{PF_ID}:not(:empty) {{ animation: fiche-rise 0.3s ease-out backwards; }}
      .fiche-ready #panel-chips, #fiche-facts > div:nth-child(2) {{ animation-delay: 50ms; }}
      #fiche-facts > div:nth-child(3) {{ animation-delay: 90ms; }}
      .fiche-ready #fiche-side, #fiche-facts > div:nth-child(4) {{ animation-delay: 120ms; }}
      .fiche-ready #panel-desc {{ animation-delay: 160ms; }}
      #graph .node {{ animation: fiche-node-in 0.35s ease-out backwards; }}
      #graph .link {{ animation: fiche-fade 0.35s ease-out backwards; }}
      #{PF_ID} .pf-last .pf-chev {{ animation: fiche-chev-close 0.15s ease-out; }}
      #{PF_ID} .pf-last.open .pf-chev {{ animation-name: fiche-chev-open; }}
    }}
    @keyframes fiche-rise {{ from {{ opacity: 0; transform: translateY(8px); }} }}
    @keyframes fiche-fade {{ from {{ opacity: 0; }} }}
    /* the SVG's origin is the centre node, so a node scales out of the centre */
    @keyframes fiche-node-in {{ from {{ opacity: 0; transform: translate(0, 0) scale(0.3); }} }}
    @keyframes fiche-chev-open {{ from {{ transform: none; }} }}
    @keyframes fiche-chev-close {{ from {{ transform: rotate(90deg); }} }}
{TOUR_CSS}  </style>
</head>
<body>
  <div id="topbar">
    {logo_link("back")}
    <span id="page-name">Loading…</span>
    {TOPBAR_SEARCH_HTML}
__EDIT_TOGGLE__  </div>
  <div id="main">
    <div id="panel">
      <button id="panel-close" aria-label="Fermer" title="Fermer" style="display:none">&#10005;</button>
      {SHEET_BUTTON}
      <div id="panel-head">
        <div id="panel-logo-row">
          <img id="panel-logo" src="" alt="" style="display:none">
          <div id="panel-logo-initial"></div>
          <a id="panel-logo-download" href="#" download title="Télécharger le logo">&#8681;</a>
        </div>
        <div id="panel-headtext">
          <div id="panel-title"><div id="panel-name">…</div><div id="panel-name-native"></div>{funding_panel.ACQUIRED_SPAN}{funding_panel.SHUTDOWN_SPAN}</div>
          <div id="panel-former-names"></div>
          <div id="panel-subsectors"></div>
        </div>
      </div>
      <div id="panel-chips">
        <div id="panel-links">
          <a id="panel-link" class="panel-icon-link" href="#" target="_blank" rel="noopener" aria-label="Site web" title="Site web"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg></a>
          <a id="panel-linkedin" class="panel-icon-link" href="#" target="_blank" rel="noopener" aria-label="LinkedIn" title="LinkedIn"><svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor"><path d="M20.45 20.45h-3.55v-5.57c0-1.33-.03-3.04-1.85-3.04-1.85 0-2.14 1.45-2.14 2.94v5.67H9.36V9h3.41v1.56h.05c.48-.9 1.64-1.85 3.37-1.85 3.6 0 4.27 2.37 4.27 5.46v6.28zM5.34 7.43a2.06 2.06 0 1 1 0-4.12 2.06 2.06 0 0 1 0 4.12zM7.12 20.45H3.56V9h3.56v11.45zM22.22 0H1.77C.79 0 0 .77 0 1.73v20.54C0 .77 0 0 1.77 0 1.73v20.54C0 24 .79 24 1.77 24h20.45c.98 0 1.78-.77 1.78-1.73V1.73C24 .77 23.2 0 22.22 0z"/></svg></a>
        </div>
        {IDENTITY_HTML}
        <div class="badges" id="panel-badges"></div>
      </div>
      <div id="fiche-facts" aria-label="Chiffres clés" hidden></div>
      <div id="panel-desc"></div>
      {funding_panel.PANEL_DIV}
    </div>
    <aside id="fiche-side" aria-label="Concurrents">
      <div id="fiche-card">
        <div id="graph-col">
          <svg id="graph" role="img" aria-label="Graphe des concurrents"></svg>
          <div id="empty-msg" style="display:none">Aucun concurrent trouvé dans le graphe.</div>
          {funding_panel.GRAPH_LEGEND}
        </div>
        <div id="comp-list" hidden></div>
      </div>
    </aside>
  </div>
  {SHEET_REOPEN}

  <script src="https://d3js.org/d3.v7.min.js"></script>
  <script>
{SECTOR_COLORS_JS}
{funding_panel.PANEL_JS}

// Escapes everything the page interpolates into innerHTML (sector/subsector labels come from the DB).
{ESCAPE_HTML_JS}
{SEARCH_MATCH_JS}
{TOPBAR_SEARCH_JS}
const LOGO_DOWNLOAD_ENABLED = {str(LOGO_DOWNLOAD_ENABLED).lower()};

const STARTUP_DOMAIN = __STARTUP_DOMAIN_JSON__;

document.getElementById("page-title").textContent = STARTUP_DOMAIN;
document.getElementById("page-name").textContent  = STARTUP_DOMAIN;

let nodeSel = null, linkSel = null;
let FICHE_NODE = null, FICHE_FUNDING = null;

// Key facts: the startup's funding (pfPaint, through pfOnPaint), once showPanel has set the node. Country and founding
// year live in the identity row only (renderIdentity). A cell without data is left out; the grid goes when none is left.
function renderFacts() {{
  const n = FICHE_NODE, d = FICHE_FUNDING;
  if (!n) return;
  const cell = (label, main, sub) => main
    ? `<div><dt>${{label}}</dt><dd>${{escapeHtml(main)}}${{sub ? `<span>${{escapeHtml(sub)}}</span>` : ""}}</dd></div>` : "";
  const r0 = d && d.rounds && d.rounds[0];
  const leads = (r0 && r0.lead) || [];
  const totalCount = d && d.total && Number.isFinite(d.total.n) ? d.total.n : 0;
  const html =
    (d && d.total ? cell("Total levé", d.total.amount,
      [d.total.usd_amount, totalCount + " tour" + (totalCount > 1 ? "s" : "")].filter(Boolean).join(" · ")) : "") +
    (r0 ? cell("Dernier tour", [r0.type, r0.amount].filter(Boolean).join(" · "), r0.date) : "") +
    cell("Leads du dernier tour", leads.slice(0, 2).join(", ") + (leads.length > 2 ? " +" + (leads.length - 2) : ""), "");
  const el = document.getElementById("fiche-facts");
  el.innerHTML = html;
  el.hidden = !html;
}}
function pfOnPaint(d) {{ FICHE_FUNDING = d; renderFacts(); }}

{SHEET_JS}
{IDENTITY_JS}function showPanel(node) {{
  sheetCollapse(false);
  const logoEl        = document.getElementById("panel-logo");
  const logoDlEl      = document.getElementById("panel-logo-download");
  const logoInitialEl = document.getElementById("panel-logo-initial");
  const logoSrc = node.flaticon_url;
  const color   = sectorColor(node.sectors);
  const initial = (node.name || "?")[0].toUpperCase();
  function showLogoInitial() {{
    logoEl.style.display = "none";
    logoDlEl.style.display = "none";
    logoInitialEl.style.background = color + "26";
    logoInitialEl.style.color = {SECTOR_TEXT_OPEN_JS}color{SECTOR_TEXT_CLOSE_JS};
    logoInitialEl.textContent = initial;
    logoInitialEl.style.display = "flex";
  }}
  logoEl.onerror = showLogoInitial;
  if (logoSrc) {{
    logoInitialEl.style.display = "none";
    logoEl.src           = logoSrc;
    logoEl.style.background = faviconBg(node);
    logoEl.style.display = "";
    logoDlEl.href        = logoSrc;
    logoDlEl.download    = node.name.replace(/[^a-z0-9]+/gi, "_") + "_logo" + logoSrc.slice(logoSrc.lastIndexOf("."));
    logoDlEl.style.display = LOGO_DOWNLOAD_ENABLED ? "flex" : "none";
  }} else {{
    showLogoInitial();
  }}

  document.getElementById("panel-name").textContent = node.name;
  document.getElementById("panel-name-native").textContent = node.name_native || "";
  // textContent: aliases are text scraped from the web, never markup
  document.getElementById("panel-former-names").textContent =
    node.former_names && node.former_names.length ? "Anciennement : " + node.former_names.join(", ") : "";

  const linkEl = document.getElementById("panel-link");
  if (node.website) {{
    linkEl.href = node.website; linkEl.title = node.website; linkEl.style.display = "";
  }} else {{
    linkEl.style.display = "none";
  }}

  const linkedinEl = document.getElementById("panel-linkedin");
  if (node.linkedin_url) {{
    linkedinEl.href = node.linkedin_url; linkedinEl.style.display = "";
  }} else {{
    linkedinEl.style.display = "none";
  }}
  document.getElementById("panel-links").style.display = node.website || node.linkedin_url ? "" : "none";
  renderIdentity(node);

  document.getElementById("panel-badges").innerHTML = (node.sectors || []).map(s =>
    `<span class="badge" style="background:${{sectorColor([s])}}; color:${{sectorOnColor(sectorColor([s]))}}">${{sectorIcon([s])}}${{escapeHtml(s)}}</span>`
  ).join("") + aiBadge(node.tags);

  document.getElementById("panel-subsectors").innerHTML = (node.subsectors || []).map(s =>
    `<span class="subsector-tag">${{escapeHtml(s)}}</span>`
  ).join("");

  document.getElementById("panel-desc").textContent = stripEmDashes(node.description || "");
  {funding_panel.PANEL_CALL}
  FICHE_NODE = node;
  renderFacts();
}}

// Hovering or focusing a competitor lights it up in both the graph and the list.
function highlight(domain, on) {{
  for (const row of document.querySelectorAll("#comp-list .comp"))
    if (row.dataset.domain === domain) row.classList.toggle("on", on);
  if (nodeSel) nodeSel.filter(d => d.domain === domain).classed("on", on);
  if (linkSel) linkSel.filter(d => d.domain === domain).classed("on", on);
}}

const COMP_FIRST = 8;   // rows shown before "Voir les N autres"
function renderCompList(comps) {{
  const box = document.getElementById("comp-list");
  if (!comps.length) return;
  box.innerHTML = `<h4>Concurrents <small>${{comps.length}}</small></h4>` + comps.map((c, i) => {{
    const color = sectorColor(c.sectors);
    const sub = (c.subsectors || [])[0] || (c.sectors || [])[0] || "";
    const country = typeof c.country === "string" ? c.country.trim() : "";
    // the initial sits under the logo and shows through when the image fails
    return `<a class="comp" href="/startup/${{encodeURIComponent(c.domain)}}" data-domain="${{escapeHtml(c.domain)}}"${{i >= COMP_FIRST ? " hidden" : ""}}>` +
      `<span class="comp-logo" style="background:${{color}}; color:${{sectorOnColor(color)}}">${{escapeHtml((c.name || "?")[0].toUpperCase())}}` +
      (c.flaticon_url ? `<img src="${{escapeHtml(c.flaticon_url)}}" alt="" loading="lazy" style="background:${{faviconBg(c)}}" onerror="this.remove()">` : "") +
      `</span><span class="comp-text"><span class="comp-name">${{escapeHtml(c.name)}}` +
      (country ? ` <small>· ${{escapeHtml(country)}}</small>` : "") + `</span>` +
      (sub ? `<span class="comp-sub">${{escapeHtml(sub)}}</span>` : "") + `</span></a>`;
  }}).join("") +
    (comps.length > COMP_FIRST ? `<button type="button" id="comp-more">Voir les ${{comps.length - COMP_FIRST}} autres</button>` : "");
  box.hidden = false;
  for (const row of box.querySelectorAll(".comp")) {{
    const on = v => () => highlight(row.dataset.domain, v);
    row.addEventListener("mouseenter", on(true)); row.addEventListener("mouseleave", on(false));
    row.addEventListener("focus", on(true)); row.addEventListener("blur", on(false));
  }}
  const more = document.getElementById("comp-more");
  if (more) more.onclick = () => {{
    for (const row of box.querySelectorAll(".comp[hidden]")) row.hidden = false;
    more.remove();
  }};
}}

const nodeR = d => d._isCenter ? 30 : 18;
function drawGraph(center, comps) {{
  // Every competitor on one ring, the same distance from the centre (Julien, 2026-12-09: no distance-by-score), the
  // most similar at 12 o'clock and on clockwise. The ring grows with the count so neighbours keep ~60 units apart;
  // the viewBox fits it into the card.
  const R = Math.max(130, comps.length * 10), pad = 64;
  comps.forEach((d, i) => {{
    const a = -Math.PI / 2 + i * 2 * Math.PI / comps.length;
    d.x = R * Math.cos(a); d.y = R * Math.sin(a);
  }});
  center.x = 0; center.y = 0;
  const svg = d3.select("svg#graph")
    .attr("viewBox", [-R - pad, -R - pad, 2 * (R + pad), 2 * (R + pad)].join(" "))
    .attr("preserveAspectRatio", "xMidYMid meet");
  const defs = svg.append("defs");
  linkSel = svg.append("g").selectAll("line").data(comps).join("line")
    .attr("class", "link")
    .attr("x1", 0).attr("y1", 0).attr("x2", d => d.x).attr("y2", d => d.y);

  const allNodes = [...comps, center];
  // Positioned with a CSS transform, not the attribute, so the arrival animation can start them at the centre.
  nodeSel = svg.append("g")
    .selectAll("g")
    .data(allNodes)
    .join("g")
      .attr("class", d => d._isCenter ? "node center" : "node")
      .style("transform", d => `translate(${{d.x}}px, ${{d.y}}px)`)
      .style("animation-delay", (d, i) => (d._isCenter ? 0 : Math.min(i * 15, 200)) + "ms")
      .on("mouseenter", (e, d) => {{ if (!d._isCenter) highlight(d.domain, true); }})
      .on("mouseleave", (e, d) => {{ if (!d._isCenter) highlight(d.domain, false); }});

  // Circle — always rendered as click target
  nodeSel.append("circle")
    .attr("r",      nodeR)
    .attr("fill",   d => d.flaticon_url ? faviconBg(d) : (d._isCenter ? "{JS_TEXT}" : sectorColor(d.sectors)))
    .attr("stroke", d => d._isCenter ? "{JS_TEXT}" : (d.flaticon_url ? sectorColor(d.sectors) : "{JS_SURFACE}"))
    .style("pointer-events", "all")
    .on("click", (e, d) => {{
      if (!d._isCenter) window.location.href = "/startup/" + encodeURIComponent(d.domain);
    }});

  // Sector-icon (or initial) fallback, shown whenever there's no logo image (never
  // had one, or its <image> below failed to load) -- sits under the image
  // in paint order, invisible whenever the image successfully renders.
  nodeSel.append("g")
    .attr("class",  "node-initial")
    .style("color", {JS_NODE_INITIAL_FILL})
    .style("pointer-events", "none")
    .style("display", d => d.flaticon_url ? "none" : null)
    .html(d => sectorNodeMarker(d, nodeR(d)));

  // Circular logo images for nodes that have flaticon_url
  nodeSel.each(function(d, i) {{
    if (!d.flaticon_url) return;
    const r = nodeR(d);
    defs.append("clipPath")
      .attr("id", "logo-clip-" + i)
      .append("circle").attr("r", r);
    const half = r * 0.68;
    d3.select(this).append("image")
      .attr("href", d.flaticon_url)
      .attr("x", -half).attr("y", -half)
      .attr("width",  half * 2).attr("height", half * 2)
      .attr("clip-path", "url(#logo-clip-" + i + ")")
      .attr("preserveAspectRatio", "xMidYMid meet")
      .style("pointer-events", "none")
      .on("error", function() {{
        // Missing/unreadable file -- fall back to the same plain colored
        // circle + initial a node with no flaticon_url at all would show.
        const g = d3.select(this.parentNode);
        d3.select(this).remove();
        g.select("circle")
          .attr("fill", d._isCenter ? "{JS_TEXT}" : sectorColor(d.sectors))
          .attr("stroke", d._isCenter ? "{JS_TEXT}" : "{JS_SURFACE}");
        g.select(".node-initial").style("display", null);
      }});
  }});

  // Keep the established Latin label truncation contract for the graph node text.
  // .text(d => d.name.length > 20 ? d.name.slice(0, 18) + "…" : d.name)
  nodeSel.append("text")
    .attr("x",            0)
    .attr("y",            d => nodeR(d) + 16)
    .attr("text-anchor",  "middle")
    .attr("font-weight",  d => d._isCenter ? "700" : "400")
    .style("fill",        "{JS_TEXT}")
    .style("font-size",   "11px")
    .style("stroke",         "{JS_SURFACE}")
    .style("stroke-width",   "3px")
    .style("paint-order",    "stroke")
    .style("pointer-events", "none")
    .text(d => (d.name || "?").length > 20 ? (d.name || "?").slice(0, 18) + "…" : (d.name || "?"));

  {funding_panel.GRAPH_MARK_CALL}
}}

{funding_panel.PAGE_LOAD_CALL}fetch("/api/graph/" + encodeURIComponent(STARTUP_DOMAIN))
  .then(r => r.json())
  .then(data => {{
    const center = data && data.center;
    const nodes = Array.isArray(data && data.nodes) ? data.nodes.filter(n => n && n.domain) : [];
    const links = Array.isArray(data && data.links) ? data.links : [];

    if (!center) {{
      document.getElementById("empty-msg").textContent = "Startup introuvable.";
      document.getElementById("empty-msg").style.display = "";
      return;
    }}

    document.getElementById("page-title").textContent = center.name;
    document.getElementById("page-name").textContent  = center.name;

    showPanel(center);
    document.body.classList.add("fiche-ready");

    // Keyed by domain, not name -- two startups can share a display name.
    const domainOf = x => (typeof x === "object" ? x.domain : x);
    const scores = new Map(links.map(l =>
      [domainOf(l.source) === center.domain ? domainOf(l.target) : domainOf(l.source), l.score || 0]));
    // Most similar first. The score orders the list and the ring, it is never shown (Julien, 2026-12-09).
    const comps = nodes.map(n => ({{ ...n, _isCenter: false }}))
      .sort((a, b) => (scores.get(b.domain) || 0) - (scores.get(a.domain) || 0) || (a.name || "").localeCompare(b.name || ""));
    renderCompList(comps);

    if (!comps.length) {{
      document.getElementById("empty-msg").style.display = "";
      return;
    }}
    drawGraph({{ ...center, _isCenter: true }}, comps);
  }});

{TOUR_JS}
{STARTUP_TOUR_JS}
  </script>
</body>
</html>"""


GLOBAL_GRAPH_HTML = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Graphe complet · Kinn</title>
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
{LOGO_CSS}    /* The Kinn logo is the way back home (2026-10-10; it replaced a ← arrow, id kept for the tour). */
    #back {{ --logo-h: 22px; --logo-shift: -1px; }}
    #topbar-search {{ position: relative; margin-left: auto; width: 260px; }}
    #topbar-search-input {{
      width: 100%; padding: 8px 12px; font-size: 13px;
      background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px;
      color: var(--text); outline: none; transition: border-color 0.15s;
    }}
    #topbar-search-input::placeholder {{ color: var(--text-faint); }}
    #topbar-search-input:focus {{ border-color: var(--accent); }}
    #topbar-search-results {{
      position: absolute; top: calc(100% + 6px); right: 0; width: 100%;
      max-height: 320px; overflow-y: auto; z-index: 10;
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
      display: none; flex-direction: column;
    }}
    #topbar-search-results.open {{ display: flex; }}
    .search-result {{
      padding: 9px 12px; cursor: pointer; display: flex; align-items: center; gap: 10px;
      border-bottom: 1px solid var(--border); transition: background 0.15s;
    }}
    .search-result:last-child {{ border-bottom: none; }}
    .search-result:hover, .search-result.active {{ background: var(--border); }}
    /* matched part of the name (search highlight): bolder, no new colour */
    .search-result-name mark {{ background: transparent; color: inherit; font-weight: 600; }}
    .search-result-name .search-native {{ color: var(--text-muted); }}
    .search-result-logo {{
      width: 24px; height: 24px; border-radius: 50%; object-fit: contain; flex-shrink: 0;
      background: var(--text); padding: 3px;
    }}
    .search-result-logo-initial {{
      width: 24px; height: 24px; border-radius: 50%; flex-shrink: 0;
      display: flex; align-items: center; justify-content: center;
      font-size: 11px; font-weight: 700; color: var(--on-sector);
    }}
    .search-result-name {{ font-size: 13px; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .search-result-empty {{ padding: 12px; font-size: 12px; color: var(--text-faint); text-align: center; }}
    #main {{ flex: 1; display: flex; overflow: hidden; }}
    #graph-col {{ flex: 0 0 100%; position: relative; }}
    #links-canvas {{ position: absolute; top: 0; left: 0; width: 100%; height: 100%; pointer-events: none; touch-action: none; }}
    svg#graph {{ position: absolute; top: 0; left: 0; width: 100%; height: 100%; display: block; cursor: grab; background: transparent; touch-action: none; }}
    svg#graph:active {{ cursor: grabbing; }}
    #panel {{
      flex: 0 0 30%; background: var(--bg); border-left: 1px solid var(--border);
      padding: 24px 20px; overflow-y: auto; display: none; flex-direction: column; gap: 16px;
      position: relative;
    }}
    #panel-close {{
      position: absolute; top: 16px; right: 16px; width: 28px; height: 28px;
      display: flex; align-items: center; justify-content: center;
      background: transparent; border: none; border-radius: 50%;
      color: var(--text-faint); font-size: 18px; line-height: 1; cursor: pointer;
      transition: background 0.15s, color 0.15s;
    }}
    #panel-close:hover {{ background: var(--border); color: var(--text); }}
    #panel-logo-row {{ display: flex; align-items: center; gap: 10px; align-self: flex-start; }}
    #panel-logo {{
      width: 80px; height: 80px; border-radius: 12px; object-fit: contain;
      background: var(--text); border: 1px solid var(--border); padding: 14px;
    }}
    #panel-logo-initial {{
      width: 80px; height: 80px; border-radius: 12px;
      display: none; align-items: center; justify-content: center;
      font-size: 32px; font-weight: 700;
    }}
    #panel-logo-download {{
      display: none; width: 28px; height: 28px; align-items: center; justify-content: center;
      background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px;
      color: var(--text-faint); text-decoration: none; font-size: 15px; flex-shrink: 0;
      transition: background 0.15s, color 0.15s;
    }}
    #panel-logo-download:hover {{ background: var(--border); color: var(--text); }}
    #panel-title {{ display: flex; flex-wrap: wrap; align-items: baseline; column-gap: 8px; row-gap: 2px; padding-right: 24px; }}
    #panel-name {{ font-size: 20px; font-weight: 700; color: var(--text); line-height: 1.3; }}
    /* the original non-Latin brand (compspro.name_native) beside the Latin name, discreet */
    #panel-name-native {{ font-size: 15px; font-weight: 500; color: var(--text-muted); line-height: 1.3; }}
    #panel-name-native:empty {{ display: none; }}
    /* former names (startup_name_aliases) under the title, discreet like the native name */
    #panel-former-names {{ font-size: 13px; color: var(--text-muted); line-height: 1.3; }}
    #panel-former-names:empty {{ display: none; }}
    #panel-links {{ display: flex; gap: 8px; }}
    .panel-icon-link {{
      display: inline-flex; align-items: center; justify-content: center; width: 34px; height: 34px;
      background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px; color: var(--text-muted);
      text-decoration: none; transition: background 0.15s, color 0.15s, border-color 0.15s;
    }}
    .panel-icon-link:hover {{ background: var(--border); border-color: var(--border-strong); color: var(--text); }}
    #panel-linkedin:hover {{ color: var(--info); }}
{IDENTITY_CSS}    .badges {{ display: flex; flex-wrap: wrap; gap: 6px; }}
    .badge {{ font-size: 12.5px; padding: 4px 11px; border-radius: 20px; font-weight: 600; color: var(--on-sector); white-space: nowrap; }}
    #panel-desc {{ font-size: 13px; color: var(--text-muted); line-height: 1.6; }}
{funding_panel.PANEL_CSS}
    #panel-view-btn {{
      display: none; margin-top: 8px;
      background: var(--surface-2); border: 1px solid var(--border-strong); border-radius: 8px;
      color: var(--text); padding: 10px 16px; font-size: 13px;
      text-align: center; text-decoration: none; transition: background 0.15s, color 0.15s;
    }}
    #panel-view-btn:hover {{ background: var(--border); color: var(--text); }}
    .node circle {{ cursor: pointer; stroke-width: 2px; transition: stroke 0.15s; }}
    .node circle.selected {{ stroke: var(--text) !important; stroke-width: 3px; }}
    .node text {{ font-size: 11px; fill: var(--text); pointer-events: none; }}
    .link {{ stroke: var(--text-muted); fill: none; }}
    @media (max-width: 768px) {{
      #topbar {{ padding: 0 12px; gap: 10px; }}
      #topbar-search {{ width: 100%; }}
      #topbar-search-input {{ font-size: 16px; }}
      #panel {{
        position: fixed; left: 0; right: 0; bottom: 0; top: auto;
        flex: none !important; width: 100%; max-height: 65vh;
        border-left: none; border-top: 1px solid var(--border);
        border-radius: 16px 16px 0 0;
        box-shadow: 0 -8px 24px rgba(var(--text-rgb), 0.12);
        z-index: 15;
      }}
    }}
{SHEET_CSS}  </style>
</head>
<body>
  <div id="topbar">
    {logo_link("back")}
    <div id="topbar-search">
      <input id="topbar-search-input" type="text" placeholder="Rechercher une startup…" autocomplete="off">
      <div id="topbar-search-results"></div>
    </div>
__EDIT_TOGGLE__  </div>
  <div id="main">
    <div id="graph-col">
      <canvas id="links-canvas"></canvas>
      <svg id="graph"></svg>
      {funding_panel.GRAPH_LEGEND}
    </div>
    <div id="panel">
      <button id="panel-close" aria-label="Fermer" title="Fermer">&#10005;</button>
      {SHEET_BUTTON}
      <div id="panel-logo-row">
        <img id="panel-logo" src="" alt="" style="display:none">
        <div id="panel-logo-initial"></div>
        <a id="panel-logo-download" href="#" download title="Télécharger le logo">&#8681;</a>
      </div>
      <div id="panel-title"><div id="panel-name">Cliquez sur un point</div><div id="panel-name-native"></div>{funding_panel.ACQUIRED_SPAN}</div>
      <div id="panel-former-names"></div>
      <div id="panel-links">
        <a id="panel-link" class="panel-icon-link" href="#" target="_blank" rel="noopener" aria-label="Site web" title="Site web"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg></a>
        <a id="panel-linkedin" class="panel-icon-link" href="#" target="_blank" rel="noopener" aria-label="LinkedIn" title="LinkedIn"><svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor"><path d="M20.45 20.45h-3.55v-5.57c0-1.33-.03-3.04-1.85-3.04-1.85 0-2.14 1.45-2.14 2.94v5.67H9.36V9h3.41v1.56h.05c.48-.9 1.64-1.85 3.37-1.85 3.6 0 4.27 2.37 4.27 5.46v6.28zM5.34 7.43a2.06 2.06 0 1 1 0-4.12 2.06 2.06 0 0 1 0 4.12zM7.12 20.45H3.56V9h3.56v11.45zM22.22 0H1.77C.79 0 0 .77 0 1.73v20.54C0 23.23.79 24 1.77 24h20.45c.98 0 1.78-.77 1.78-1.73V1.73C24 .77 23.2 0 22.22 0z"/></svg></a>
      </div>
      {IDENTITY_HTML}
      <div class="badges" id="panel-badges"></div>
      <div id="panel-desc"></div>
      {funding_panel.PANEL_DIV}
      <a id="panel-view-btn">View graph →</a>
    </div>
  </div>
  {SHEET_REOPEN}
  <script src="https://d3js.org/d3.v7.min.js"></script>
  <script>
{SECTOR_COLORS_JS}
{funding_panel.PANEL_JS}
const LOGO_DOWNLOAD_ENABLED = {str(LOGO_DOWNLOAD_ENABLED).lower()};

// Same helper as SEARCH_HTML's: everything a result row interpolates into innerHTML goes through it.
{ESCAPE_HTML_JS}
{SEARCH_MATCH_JS}
{GRAPH_POS_CACHE_JS}
// "/" focuses the search bar from page load (the search itself is wired once the graph has loaded).
searchSlashShortcut(document.getElementById("topbar-search-input"));

// Shared onerror fallback for a flaticon_url/logo_url <img> in a list --
// see SEARCH_HTML's copy of this function for the full rationale (each page
// here is a fully separate document with no shared script file, hence the
// duplication).
function handleLogoImgError(imgEl) {{
  const div = document.createElement("div");
  div.className = imgEl.dataset.fallbackClass;
  if (imgEl.dataset.fallbackBg) div.style.background = imgEl.dataset.fallbackBg;
  if (imgEl.dataset.fallbackColor) div.style.color = imgEl.dataset.fallbackColor;
  div.textContent = imgEl.dataset.fallbackInitial || "";
  imgEl.replaceWith(div);
}}

const isMobile = () => window.matchMedia("(max-width: 768px)").matches;

{SHEET_JS}
{IDENTITY_JS}function showPanel(node) {{
  document.getElementById("panel").style.display = "flex";
  sheetCollapse(false);
  if (!isMobile()) document.getElementById("graph-col").style.flex = "0 0 70%";
  const logoEl        = document.getElementById("panel-logo");
  const logoDlEl      = document.getElementById("panel-logo-download");
  const logoInitialEl = document.getElementById("panel-logo-initial");
  const logoSrc = node.flaticon_url;
  const color   = sectorColor(node.sectors);
  const initial = (node.name || "?")[0].toUpperCase();
  function showLogoInitial() {{
    logoEl.style.display = "none";
    logoDlEl.style.display = "none";
    logoInitialEl.style.background = color + "26";
    logoInitialEl.style.color = {SECTOR_TEXT_OPEN_JS}color{SECTOR_TEXT_CLOSE_JS};
    logoInitialEl.textContent = initial;
    logoInitialEl.style.display = "flex";
  }}
  logoEl.onerror = showLogoInitial;
  if (logoSrc) {{
    logoInitialEl.style.display = "none";
    logoEl.src           = logoSrc;
    logoEl.style.background = faviconBg(node);
    logoEl.style.display = "";
    logoDlEl.href        = logoSrc;
    logoDlEl.download    = node.name.replace(/[^a-z0-9]+/gi, "_") + "_logo" + logoSrc.slice(logoSrc.lastIndexOf("."));
    logoDlEl.style.display = LOGO_DOWNLOAD_ENABLED ? "flex" : "none";
  }} else {{
    showLogoInitial();
  }}
  document.getElementById("panel-name").textContent = node.name;
  document.getElementById("panel-name-native").textContent = node.name_native || "";
  // textContent: aliases are text scraped from the web, never markup
  document.getElementById("panel-former-names").textContent =
    node.former_names && node.former_names.length ? "Anciennement : " + node.former_names.join(", ") : "";
  const linkEl = document.getElementById("panel-link");
  if (node.website) {{
    linkEl.href = node.website; linkEl.title = node.website; linkEl.style.display = "";
  }} else {{
    linkEl.style.display = "none";
  }}
  const linkedinEl = document.getElementById("panel-linkedin");
  if (node.linkedin_url) {{
    linkedinEl.href = node.linkedin_url; linkedinEl.style.display = "";
  }} else {{
    linkedinEl.style.display = "none";
  }}
  document.getElementById("panel-links").style.display = node.website || node.linkedin_url ? "" : "none";
  renderIdentity(node);
  document.getElementById("panel-badges").innerHTML = (node.sectors || []).map(s =>
    `<span class="badge" style="background:${{sectorColor([s])}}; color:${{sectorOnColor(sectorColor([s]))}}">${{sectorIcon([s])}}${{escapeHtml(s)}}</span>`
  ).join("") + aiBadge(node.tags);
  document.getElementById("panel-desc").textContent = stripEmDashes(node.description || "");
  {funding_panel.PANEL_CALL}
  const btn = document.getElementById("panel-view-btn");
  btn.style.display = "";
  btn.onclick = () => {{ window.location.href = "/startup/" + encodeURIComponent(node.domain); }};
}}

fetch("/api/graph/all")
  .then(r => r.json())
  .then(data => {{
    const nodes = data.nodes;
    const links = data.links;
    // Keyed by domain, not name -- two startups can share a display name.
    const nodeByDomain = new Map(nodes.map(n => [n.domain, n]));

    // Compute degree before D3 resolves link source/target to objects
    const deg = {{}};
    links.forEach(l => {{
      deg[l.source] = (deg[l.source] || 0) + 1;
      deg[l.target] = (deg[l.target] || 0) + 1;
    }});
    const maxDeg = Math.max(...Object.values(deg), 1);
    const nodeR = n => 5 + ((deg[n.domain] || 0) / maxDeg) * 15;

    let W = document.getElementById("graph-col").clientWidth;
    let H = document.getElementById("graph-col").clientHeight;
    const svg = d3.select("svg#graph").attr("width", W).attr("height", H);

    // Links are drawn on a <canvas> instead of as SVG <line> elements -- with
    // ~6000 links, redrawing that many DOM nodes every simulation tick (and on
    // every pan/zoom) is what made the graph laggy. A canvas repaint of the
    // same lines is one imperative draw call per link with no DOM/layout cost.
    const linkCanvas = document.getElementById("links-canvas");
    const lctx = linkCanvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    linkCanvas.width  = W * dpr;
    linkCanvas.height = H * dpr;
    let currentTransform = d3.zoomIdentity;

    function drawLinks() {{
      lctx.save();
      lctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      lctx.clearRect(0, 0, W, H);
      lctx.translate(currentTransform.x, currentTransform.y);
      lctx.scale(currentTransform.k, currentTransform.k);
      lctx.strokeStyle = "{JS_GRAPH_LINK}";
      for (const l of links) {{
        lctx.globalAlpha = 0.15 + (l.score || 0) * 0.45;
        lctx.lineWidth = 1 + (l.score || 0) * 4;
        lctx.beginPath();
        lctx.moveTo(l.source.x, l.source.y);
        lctx.lineTo(l.target.x, l.target.y);
        lctx.stroke();
      }}
      lctx.restore();
    }}

    // #graph-col's width changes whenever the side panel opens/closes (its flex-basis
    // flips between 100% and 70%, see showPanel()/panel-close below) and on a plain
    // window resize. svg#graph has no viewBox, so a CSS-driven box resize just clips
    // its visible area -- node positions (translate(d.x,d.y), unaffected) stay correct
    // automatically. links-canvas is a raster <canvas>, though: resizing its CSS box
    // without also resizing its width/height attributes makes the browser stretch the
    // existing bitmap to fit, scaling every already-drawn line -- producing exactly the
    // "nodes don't move but edges do (or vice versa)" mismatch this fixes. Re-reading W/H
    // and re-applying them to both svg and canvas keeps the two perfectly in sync.
    function syncGraphViewportSize() {{
      const newW = document.getElementById("graph-col").clientWidth;
      const newH = document.getElementById("graph-col").clientHeight;
      if (newW === W && newH === H) return;
      W = newW; H = newH;
      svg.attr("width", W).attr("height", H);
      linkCanvas.width  = W * dpr;
      linkCanvas.height = H * dpr;
      drawLinks();
    }}
    new ResizeObserver(syncGraphViewportSize).observe(document.getElementById("graph-col"));

    const g = svg.append("g");
    const defs = svg.append("defs");

    const zoom = d3.zoom()
      .scaleExtent([0.05, 4])
      // d3's default only boosts wheel delta 10x for ctrlKey events (how browsers
      // report a trackpad pinch) -- a plain two-finger scroll gets the un-boosted
      // 0.002 multiplier, which reads as "nothing happens". Applying the same
      // boost regardless of ctrlKey makes a two-finger scroll zoom just as
      // responsively as a pinch, without needing to pinch.
      .wheelDelta(event => -event.deltaY * (event.deltaMode === 1 ? 0.05 : event.deltaMode ? 1 : 0.002) * 10)
      .on("zoom", e => {{
        currentTransform = e.transform;
        g.attr("transform", e.transform);
        drawLinks();
      }});
    svg.call(zoom);

    // Before the simulation exists: it only places nodes whose x/y are still unset.
    const freshNodes = graphPosSeed(nodes, links, W, H);

    // Full-graph layout cost (2026-10-25, ~4,400 nodes): the repulsion is most of each tick. alphaDecay 0.05
    // (default ~0.0228) converges in 135 ticks instead of 300, theta 1.2 (default 0.9) coarsens its Barnes-Hut
    // approximation, and the collision force only joins for the last 20 ticks of a full layout -- overlaps are
    // only worth resolving once nodes are near their final place. Synthetic bench (same size): 30 s -> 7-8 s,
    // mean link length 1170 -> 1128, no overlapping node.
    const collision = d3.forceCollide().radius(d => nodeR(d) + 4);
    const sim = d3.forceSimulation(nodes)
      .alphaDecay(0.05)
      .force("link",      d3.forceLink(links).id(d => d.domain).distance(120))
      .force("charge",    d3.forceManyBody().strength(-300).theta(1.2))
      .force("center",    d3.forceCenter(W / 2, H / 2))
      .force("collision", collision);

    const nodeSel = g.append("g")
      .selectAll("g")
      .data(nodes)
      .join("g")
        .attr("class", "node")
        .call(d3.drag()
          .on("start", (e, d) => {{ if (!e.active) sim.alphaTarget(0.3).restart(); d.fx = d.x; d.fy = d.y; }})
          .on("drag",  (e, d) => {{ d.fx = e.x; d.fy = e.y; }})
          .on("end",   (e, d) => {{ if (!e.active) sim.alphaTarget(0); d.fx = null; d.fy = null; }})
        );

    function selectNode(d) {{
      nodeSel.selectAll("circle").classed("selected", false);
      nodeSel.filter(n => n.domain === d.domain).select("circle").classed("selected", true);
      showPanel(d);
    }}

    document.getElementById("panel-close").addEventListener("click", () => {{
      document.getElementById("panel").style.display = "none";
      document.getElementById("graph-col").style.flex = "0 0 100%";
      nodeSel.selectAll("circle").classed("selected", false);
    }});

    function centerOnNode(d) {{
      const scale = Math.max(d3.zoomTransform(svg.node()).k, 1.4);
      const transform = d3.zoomIdentity
        .translate(W / 2, H / 2)
        .scale(scale)
        .translate(-d.x, -d.y);
      svg.transition().duration(600).call(zoom.transform, transform);
    }}

    nodeSel.append("circle")
      .attr("r",      nodeR)
      .attr("fill",   d => d.flaticon_url ? faviconBg(d) : sectorColor(d.sectors))
      .attr("stroke", d => d.flaticon_url ? sectorColor(d.sectors) : "{JS_SURFACE}")
      .style("pointer-events", "all")
      .on("click", (e, d) => {{
        selectNode(d);
        e.stopPropagation();
      }});

    // Sector-icon (or initial) fallback, shown whenever there's no logo image (never
    // had one, or its <image> below failed to load).
    nodeSel.append("g")
      .attr("class",  "node-initial")
      .style("color", {JS_NODE_INITIAL_FILL})
      .style("pointer-events", "none")
      .style("display", d => d.flaticon_url ? "none" : null)
      .html(d => sectorNodeMarker(d, nodeR(d)));

    nodeSel.each(function(d, i) {{
      if (!d.flaticon_url) return;
      const r = nodeR(d);
      defs.append("clipPath")
        .attr("id", "logo-clip-" + i)
        .append("circle").attr("r", r);
      const half = r * 0.68;
      d3.select(this).append("image")
        .attr("href", d.flaticon_url)
        .attr("x", -half).attr("y", -half)
        .attr("width",  half * 2).attr("height", half * 2)
        .attr("clip-path", "url(#logo-clip-" + i + ")")
        .attr("preserveAspectRatio", "xMidYMid meet")
        .style("pointer-events", "none")
        .on("error", function() {{
          const g = d3.select(this.parentNode);
          d3.select(this).remove();
          g.select("circle").attr("fill", sectorColor(d.sectors)).attr("stroke", "{JS_SURFACE}");
          g.select(".node-initial").style("display", null);
        }});
    }});

    nodeSel.append("text")
      .attr("x",           0)
      .attr("y",           d => nodeR(d) + 16)
      .attr("text-anchor", "middle")
      .style("fill",         "{JS_TEXT}")
      .style("font-size",    "11px")
      .style("stroke",       "{JS_SURFACE}")
      .style("stroke-width", "3px")
      .style("paint-order",  "stroke")
      .style("pointer-events", "none")
      .text(d => d.name.length > 20 ? d.name.slice(0, 18) + "…" : d.name);

    {funding_panel.GRAPH_MARK_CALL}

    function renderAll() {{
      drawLinks();
      nodeSel.attr("transform", d => `translate(${{d.x}},${{d.y}})`);
    }}

    // Run the layout to convergence headlessly (pure math, no DOM writes) instead
    // of animating from a random scatter -- that animation was the other big
    // source of lag, since every one of the in-between frames repainted every
    // node and link. simulation.tick() applies the same alpha decay as the
    // internal timer, so this reaches the same resting layout, just instantly.
    sim.stop();
    if (freshNodes < 0) {{
      // No saved layout: the full run, until alpha reaches alphaMin (what the internal timer would do).
      const ticks = Math.ceil(Math.log(sim.alphaMin()) / Math.log(1 - sim.alphaDecay()));
      sim.force("collision", null);
      for (let i = 0; i < ticks; ++i) {{
        if (i === ticks - 20) sim.force("collision", collision);
        sim.tick();
      }}
    }} else if (freshNodes > 0) {{
      // Saved layout plus a few newcomers next to a neighbour: a short, gentle settle around them.
      sim.alpha(0.05);
      for (let i = 0; i < 20; ++i) sim.tick();
    }}
    renderAll();
    graphPosSave(nodes);

    sim.on("tick", renderAll);

    // ── Search bar ──────────────────────────────────────────────────────────
    // Searches the nodes already loaded in this graph (no /api/search round-trip): instant, and every result is
    // a node jumpToNode() can actually center on. Same ranking as /api/search (searchRankList, search_match.py).
    const searchInput   = document.getElementById("topbar-search-input");
    const searchResults = document.getElementById("topbar-search-results");

    function clearSearchResults() {{
      searchResults.classList.remove("open");
      searchResults.innerHTML = "";
    }}

    function jumpToNode(domain) {{
      const d = nodeByDomain.get(domain);
      if (!d) return;
      searchInput.value = "";
      clearSearchResults();
      selectNode(d);
      centerOnNode(d);
    }}

    const searchNav = searchKeyNav(searchInput, searchResults, ".search-result",
      card => jumpToNode(card.dataset.domain), clearSearchResults);

    function renderSearchResults(list, q) {{
      searchNav.reset();
      if (!list.length) {{
        searchResults.innerHTML = '<div class="search-result-empty">Aucune startup trouvée dans ce graphe</div>';
        searchResults.classList.add("open");
        return;
      }}
      searchResults.innerHTML = list.map(s => {{
        const color   = sectorColor(s.sectors);
        const initial = escapeHtml((s.name || "?")[0].toUpperCase());
        const logoHtml = s.flaticon_url
          ? `<img class="search-result-logo" src="${{escapeHtml(s.flaticon_url)}}" style="background:${{escapeHtml(faviconBg(s))}}" alt="" onerror="handleLogoImgError(this)" data-fallback-class="search-result-logo-initial" data-fallback-bg="${{color}}" data-fallback-color="${{sectorOnColor(color)}}" data-fallback-initial="${{initial}}">`
          : `<div class="search-result-logo-initial" style="background:${{color}}; color:${{sectorOnColor(color)}}">${{initial}}</div>`;
        return `<div class="search-result" data-domain="${{escapeHtml(s.domain)}}">
          ${{logoHtml}}
          <div class="search-result-name">${{searchHighlight(s.name, q)}}${{searchNativeHtml(s.name_native, q)}}${{searchFormerHtml(s.former_names, q)}}</div>
        </div>`;
      }}).join("");
      searchResults.classList.add("open");
    }}

    searchInput.addEventListener("input", () => {{
      const q = searchInput.value.trim();
      if (q.length < 2) {{
        clearSearchResults();
        searchNav.reset();
        return;
      }}
      renderSearchResults(searchRankList(nodes, q, 10), q);
    }});

    searchResults.addEventListener("click", e => {{
      const card = e.target.closest(".search-result");
      if (card) jumpToNode(card.dataset.domain);
    }});

    document.addEventListener("click", e => {{
      if (!document.getElementById("topbar-search").contains(e.target)) {{
        searchResults.classList.remove("open");
      }}
    }});
  }})
  .catch(err => {{
    console.error("Erreur de chargement du graphe :", err);
    document.title = "Erreur de chargement · Graphe complet";
  }});
  </script>
</body>
</html>"""
