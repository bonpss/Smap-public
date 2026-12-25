"""Client-side search helpers shared by the home search (web/templates/search.py) and the global graph's search bar
(web/templates/graph.py): accent/case folding, the ranking tiers of /api/search (web/routes/api.search_rank) in JS,
matched-part highlighting, keyboard navigation over the result list and the '/' focus shortcut.

Plain (raw, non-f) strings are injected into the f-string templates, so braces and backslashes are written here exactly
as JS reads them.
"""

# JS twin of text_style.strip_em_dashes, for third-party text shown as is (descriptions, headlines, theses). Rides
# with ESCAPE_HTML_JS so every page that escapes also has it. fromCharCode keeps the served page free of the dash.
STRIP_EM_DASHES_JS = r"""function stripEmDashes(text) {
  const D = String.fromCharCode(0x2014);
  if (typeof text !== "string" || text.indexOf(D) < 0) return text;
  return text
    .replace(new RegExp("([.!?])\\s*" + D + "\\s*", "g"), "$1 ")
    .replace(new RegExp("\\s*" + D + "\\s*([^" + D + ".;:]+?)\\s*" + D + "\\s*", "g"), ", $1, ")
    .replace(new RegExp("\\s*" + D + "\\s*", "g"), ", ")
    .replace(/\s*,(?:\s*,)+/g, ",")
    .replace(/\s+,/g, ",")
    .replace(/,\s*([.!?;:])/g, "$1")
    .replace(/^\s*,\s*/, "")
    .replace(/,\s*$/, "");
}
"""

ESCAPE_HTML_JS = STRIP_EM_DASHES_JS + r"""function escapeHtml(str) {
  const map = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  return String(str == null ? "" : str).replace(/[&<>"']/g, ch => map[ch]);
}
"""

SEARCH_MATCH_JS = r"""
// ---- Search helpers (web/templates/search_match.py) --------------------------------------------------------
// Case- and accent-insensitive form, the JS twin of api._fold: NFKD, combining marks dropped, lowercased.
function searchFold(str) {
  return String(str == null ? "" : str).normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();
}

// The domain form of a query ("https://www.Foo.io/x" -> "foo.io"), like storage.normalize_domain.
function searchDomainForm(q) {
  return String(q == null ? "" : q).trim().toLowerCase()
    .replace(/^[a-z][a-z0-9+.\-]*:\/\//, "").replace(/^\/\//, "").replace(/^www\./, "")
    .split(/[\/?#:]/)[0];
}

// Ranking tier, same order as api.search_rank: 0 exact name, 1 exact domain, 2 name starts with q,
// 3 domain starts with q, 4 a word of the name starts with q, 5 name contains q; -1 = no match.
// nameNative (compspro.name_native, e.g. "カミナシ") and formerNames (former_names) count as names: the best tier wins.
function searchRank(q, name, domain, nameNative, formerNames) {
  const fq = searchFold(q).trim();
  if (!fq) return -1;
  const dom = String(domain || "").trim().toLowerCase();
  const dq = searchDomainForm(q);
  let tier = Math.min(searchNameTier(fq, name), searchNameTier(fq, nameNative),
    ...(formerNames || []).map(n => searchNameTier(fq, n)));
  if (dq && dom === dq) tier = Math.min(tier, 1);
  else if (dq && dom.startsWith(dq)) tier = Math.min(tier, 3);
  return tier > 5 ? -1 : tier;
}

// searchRank's name tiers for one name (fq already folded): 0, 2, 4, 5, or 6 = no match.
function searchNameTier(fq, name) {
  const fn = searchFold(name).trim();
  if (!fn) return 6;
  if (fn === fq) return 0;
  if (fn.startsWith(fq)) return 2;
  if (fn.split(/[^\p{L}\p{N}]+/u).some(w => w && w.startsWith(fq))) return 4;
  if (fn.includes(fq)) return 5;
  return 6;
}

// The `limit` best items of `items` for q: tier, then shorter name, then name (folded) -- deterministic.
function searchRankList(items, q, limit) {
  const scored = [];
  for (const item of items) {
    const tier = searchRank(q, item.name, item.domain, item.name_native, item.former_names);
    if (tier < 0) continue;
    const fn = searchFold(item.name).trim();
    scored.push({ item, tier, fn });
  }
  scored.sort((a, b) => a.tier - b.tier || a.fn.length - b.fn.length || (a.fn < b.fn ? -1 : a.fn > b.fn ? 1 : 0));
  return scored.slice(0, limit).map(s => s.item);
}

// The name as HTML with the matched part of q wrapped in <mark>; every piece is escaped separately.
// Matching is accent-insensitive, so the folded text keeps, for each of its characters, the index of
// the original character it came from.
function searchHighlight(name, q) {
  const s = String(name == null ? "" : name);
  const fq = searchFold(q).trim();
  if (!fq) return escapeHtml(s);
  let folded = "";
  const origin = [];
  let i = 0;
  for (const ch of s) {
    const f = searchFold(ch);
    for (let k = 0; k < f.length; k++) origin.push(i);
    folded += f;
    i += ch.length;
  }
  let at = folded.startsWith(fq) ? 0 : -1;
  if (at < 0) {
    for (let from = folded.indexOf(fq); from >= 0; from = folded.indexOf(fq, from + 1)) {
      if (!/[\p{L}\p{N}]/u.test(folded[from - 1] || "")) {
        at = from;
        break;
      }
    }
  }
  if (at < 0) at = folded.indexOf(fq);
  if (at < 0) return escapeHtml(s);
  const start = origin[at];
  const last = origin[at + fq.length - 1];
  const end = last + (s.codePointAt(last) > 0xffff ? 2 : 1);
  return escapeHtml(s.slice(0, start)) + "<mark>" + escapeHtml(s.slice(start, end)) + "</mark>" + escapeHtml(s.slice(end));
}

// The native-script name (compspro.name_native) shown after the Latin one in a result, highlighted like it, in a
// muted span the page styles as .search-native; "" when there is none.
function searchNativeHtml(nativeName, q) {
  if (!nativeName) return "";
  return ' <span class="search-native">' + searchHighlight(nativeName, q) + "</span>";
}

// The best-matching former name of a result, highlighted, as "(anciennement X)" in the same muted span; "" when
// none matches q (the startup was found by its current name).
function searchFormerHtml(formerNames, q) {
  const fq = searchFold(q).trim();
  let best = null, bestTier = 6;
  for (const n of formerNames || []) {
    const tier = searchNameTier(fq, n);
    if (tier < bestTier) { best = n; bestTier = tier; }
  }
  return best == null ? "" : ' <span class="search-native">(anciennement ' + searchHighlight(best, q) + ")</span>";
}

// ArrowDown/ArrowUp move an .active highlight over container's `itemSelector` children (clamped), Enter opens the
// active one (the first when none is), Escape clears the list -- and blurs the input when it's already empty.
// Hovering a result makes it the active one. Returns reset(), to call after each re-render.
function searchKeyNav(input, container, itemSelector, openItem, clearList) {
  let active = -1;
  const items = () => Array.from(container.querySelectorAll(itemSelector));
  function paint() {
    const list = items();
    list.forEach((el, idx) => el.classList.toggle("active", idx === active));
    const el = list[active];
    if (el && el.scrollIntoView) el.scrollIntoView({ block: "nearest" });
  }
  input.addEventListener("keydown", e => {
    if (e.isComposing) return;
    const list = items();
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!list.length) return;
      e.preventDefault();
      active = e.key === "ArrowDown" ? Math.min(active + 1, list.length - 1) : Math.max(active - 1, 0);
      paint();
    } else if (e.key === "Enter") {
      if (!list.length) return;
      e.preventDefault();
      openItem(list[active >= 0 && active < list.length ? active : 0]);
    } else if (e.key === "Escape") {
      if (container.innerHTML.trim()) {
        clearList();
        active = -1;
      } else {
        input.blur();
      }
    }
  });
  container.addEventListener("mouseover", e => {
    const el = e.target.closest(itemSelector);
    if (!el || !container.contains(el)) return;
    const idx = items().indexOf(el);
    if (idx !== active) {
      active = idx;
      items().forEach((item, n) => item.classList.toggle("active", n === active));
    }
  });
  return { reset() { active = -1; } };
}

// '/' anywhere on the page (outside a text field) focuses the search input instead of typing the character.
function searchSlashShortcut(input) {
  document.addEventListener("keydown", e => {
    if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented || !input) return;
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName || ""))) return;
    e.preventDefault();
    input.focus();
    if (input.select) input.select();
  });
}
"""
