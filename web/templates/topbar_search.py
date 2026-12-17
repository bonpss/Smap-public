"""Global search field in the top bar of the startup fiche and the investor page (Julien, 2026-12-10): startups AND
investors from /api/search (ranked server-side), with the home search's behaviour -- 250 ms debounce, abort + request
token against stale responses, ↑/↓/Enter/Escape and the '/' shortcut (search_match.py). On a phone (<= 640 px) the
field folds into a loupe button that opens it over the top bar.

One component, three pieces injected into a page: TOPBAR_SEARCH_CSS in its <style>, TOPBAR_SEARCH_HTML in its #topbar
(before __EDIT_TOGGLE__), TOPBAR_SEARCH_JS in its <script> after SECTOR_COLORS_JS, ESCAPE_HTML_JS and SEARCH_MATCH_JS.
Plain strings: braces and backslashes are written as CSS/JS read them; the __SMAP_JS_SECTOR_TEXT_*__ placeholders
(theme.SECTOR_TEXT_OPEN/CLOSE) are resolved per request by edit_mode.render -> theme.resolve_js_colours. The #topbar must be a positioned box.
"""
_LOUPE = ('<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
          'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/>'
          '<path d="m20 20-3.5-3.5"/></svg>')

TOPBAR_SEARCH_CSS = """    #site-search { position: relative; margin-left: auto; width: 300px; min-width: 0; flex-shrink: 1; }
    .site-search-field { position: relative; display: block; flex: 1; min-width: 0; }
    .site-search-field svg { position: absolute; left: 9px; top: 50%; transform: translateY(-50%); color: var(--text-faint); pointer-events: none; }
    #site-search-input { width: 100%; height: 32px; padding: 0 10px 0 31px; border: 1px solid var(--border-strong); border-radius: 8px;
      background: var(--surface); color: var(--text); font: inherit; font-size: 13px; outline: none; }
    #site-search-input::placeholder { color: var(--text-faint); }
    #site-search-input::-webkit-search-cancel-button { -webkit-appearance: none; appearance: none; }
    #site-search-input:focus { border-color: var(--accent); }
    #site-search-results { position: absolute; top: calc(100% + 6px); right: 0; width: max(100%, 360px); max-width: calc(100vw - 24px);
      max-height: 60vh; overflow-y: auto; display: none; flex-direction: column; gap: 2px; padding: 4px; z-index: 30;
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px; box-shadow: 0 8px 24px rgba(var(--shadow-rgb), 0.12); }
    #site-search-results.open { display: flex; }
    .site-search-item { display: flex; align-items: center; gap: 10px; min-width: 0; padding: 7px 8px; border-radius: 7px;
      color: var(--text); text-decoration: none; }
    .site-search-item:hover, .site-search-item.active { background: var(--surface-2); }
    .site-search-logo { width: 26px; height: 26px; flex: none; border-radius: 6px; object-fit: contain; border: 1px solid var(--border); padding: 2px; }
    .site-search-initial { width: 26px; height: 26px; flex: none; border-radius: 6px; display: flex; align-items: center; justify-content: center;
      font-size: 12px; font-weight: 700; }
    .site-search-body { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
    .site-search-name { font-size: 13px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .site-search-name mark { background: var(--accent-a20); color: inherit; border-radius: 2px; }
    .site-search-name .search-native { color: var(--text-muted); font-weight: 400; }
    .site-search-badge { align-self: flex-start; display: inline-flex; align-items: center; font-size: 10.5px; font-weight: 600;
      padding: 1px 7px; border-radius: 999px; white-space: nowrap; max-width: 100%; overflow: hidden; text-overflow: ellipsis; }
    .site-search-empty { padding: 10px; font-size: 12.5px; color: var(--text-faint); }
    .site-search-btn { display: none; align-items: center; justify-content: center; width: 34px; height: 34px; flex: none;
      border: 1px solid var(--border); border-radius: 8px; background: var(--surface); color: var(--text-muted); cursor: pointer; font: inherit; }
    .site-search-btn:hover { color: var(--text); border-color: var(--border-strong); }
    @media (max-width: 640px) {
      #site-search-open { display: inline-flex; margin-left: auto; }
      #site-search { display: none; position: absolute; inset: 0; width: auto; margin: 0; padding: 0 8px; gap: 6px;
        align-items: center; background: var(--bg); z-index: 40; }
      #site-search.open { display: flex; }
      #site-search-close { display: inline-flex; }
      #site-search-input { font-size: 16px; height: 36px; }
      #site-search-results { left: 8px; right: 8px; width: auto; max-width: none; }
    }
"""

TOPBAR_SEARCH_HTML = (
    '<button type="button" id="site-search-open" class="site-search-btn" aria-label="Rechercher une startup, un fonds" '
    'aria-controls="site-search" aria-expanded="false">' + _LOUPE + '</button>'
    '<div id="site-search" role="search">'
    '<span class="site-search-field">' + _LOUPE
    + '<input id="site-search-input" type="search" placeholder="Rechercher une startup, un fonds…" autocomplete="off" '
    'spellcheck="false" aria-label="Rechercher une startup, un fonds" aria-controls="site-search-results"></span>'
    '<button type="button" id="site-search-close" class="site-search-btn" aria-label="Fermer la recherche">&#10005;</button>'
    '<div id="site-search-results" role="listbox" aria-label="Résultats"></div>'
    '</div>'
)

# The result rows as HTML (a global so tests can call it): every scraped string goes through escapeHtml or
# searchHighlight (which escapes each piece).
TOPBAR_SEARCH_JS = r"""
// ---- Top-bar search (web/templates/topbar_search.py) ----------------------------------------------------
function siteSearchResultsHtml(data, q) {
  if (!data.length) return '<div class="site-search-empty">Aucun résultat</div>';
  return data.map(s => {
    const investor = s.kind === "investor";
    const href = investor ? "/investor/" + encodeURIComponent(s.slug || "") : "/startup/" + encodeURIComponent(s.domain || "");
    const initial = escapeHtml((s.name || "?")[0].toUpperCase());
    const sector = investor ? null : (s.sectors || [])[0];
    const c = sectorColor(sector ? [sector] : []);
    const logoUrl = investor ? s.favicon_url : s.flaticon_url;
    const initialStyle = investor ? "background:var(--investor-100);color:var(--investor-700)"
      : `background:${c}26;color:__SMAP_JS_SECTOR_TEXT_OPEN__${c}__SMAP_JS_SECTOR_TEXT_CLOSE__`;
    const logo = /^https?:\/\//i.test(logoUrl || "")
      ? `<img class="site-search-logo" src="${escapeHtml(logoUrl)}" style="background:${escapeHtml(faviconBg(s))}" alt="" data-initial="${initial}" data-initial-style="${escapeHtml(initialStyle)}">`
      : `<span class="site-search-initial" style="${initialStyle}">${initial}</span>`;
    const badge = investor
      ? '<span class="site-search-badge" style="background:var(--investor-100);color:var(--investor-700)">Investisseur</span>'
      : (sector ? `<span class="site-search-badge" style="background:${c}26;color:__SMAP_JS_SECTOR_TEXT_OPEN__${c}__SMAP_JS_SECTOR_TEXT_CLOSE__">${sectorIcon([sector], 12)}${escapeHtml(sector)}</span>` : "");
    const extra = investor ? "" : searchNativeHtml(s.name_native, q) + searchFormerHtml(s.former_names, q);
    return `<a class="site-search-item" role="option" href="${escapeHtml(href)}">${logo}`
      + `<span class="site-search-body"><span class="site-search-name">${searchHighlight(s.name, q)}${extra}</span>${badge}</span></a>`;
  }).join("");
}

(function () {
  const box = document.getElementById("site-search");
  const input = document.getElementById("site-search-input");
  const results = document.getElementById("site-search-results");
  const openBtn = document.getElementById("site-search-open");
  const closeBtn = document.getElementById("site-search-close");
  if (!box || !input || !results) return;
  let timer = null, seq = 0, abort = null;
  const clear = () => { results.innerHTML = ""; results.classList.remove("open"); nav.reset(); };
  function show(html) {
    results.innerHTML = html;
    results.classList.add("open");
    nav.reset();
    results.querySelectorAll("img[data-initial]").forEach(img => img.addEventListener("error", () => {
      const span = document.createElement("span");
      span.className = "site-search-initial";
      span.setAttribute("style", img.dataset.initialStyle || "");
      span.textContent = img.dataset.initial;
      img.replaceWith(span);
    }, { once: true }));
  }
  function doSearch(q) {
    const mine = ++seq;
    if (abort) { abort.abort(); abort = null; }
    if (q.length < 2) { clear(); return; }
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    abort = ctrl;
    fetch("/api/search?q=" + encodeURIComponent(q), ctrl ? { signal: ctrl.signal } : {})
      .then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(data => { if (mine === seq) show(siteSearchResultsHtml(Array.isArray(data) ? data : [], q)); })
      .catch(err => { if (mine === seq && !(err && err.name === "AbortError")) clear(); });
  }
  function closeOverlay() {
    if (!box.classList.contains("open")) return;
    box.classList.remove("open");
    if (openBtn) { openBtn.setAttribute("aria-expanded", "false"); openBtn.focus(); }
  }
  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => doSearch(input.value.trim()), 250); });
  // Registered before searchKeyNav's: a second Escape (list already empty) also folds the phone overlay.
  input.addEventListener("keydown", e => { if (e.key === "Escape" && !results.innerHTML.trim()) closeOverlay(); });
  const nav = searchKeyNav(input, results, ".site-search-item", el => { window.location.href = el.getAttribute("href"); }, clear);
  searchSlashShortcut(input);
  input.addEventListener("focus", () => { if (results.innerHTML.trim()) results.classList.add("open"); });
  document.addEventListener("click", e => { if (!box.contains(e.target)) results.classList.remove("open"); });
  if (openBtn) openBtn.addEventListener("click", () => {
    box.classList.add("open"); openBtn.setAttribute("aria-expanded", "true"); input.focus();
  });
  if (closeBtn) closeBtn.addEventListener("click", () => { clear(); input.value = ""; closeOverlay(); });
})();
"""
