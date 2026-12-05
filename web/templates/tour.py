"""The first-login guided tour, shared by the home page and the startup page."""


# First-login guided tour (2026-09-28). A tiny spotlight engine shared by the
# home page (search, add, queue, open a startup) and the startup page (graph,
# panel, back), which it reaches through /startup/anthropic.com?tour=1.
# Plain strings (not f-strings): interpolated into the page templates as-is.
TOUR_CSS = """
    .tour-blocker { position: fixed; inset: 0; z-index: 9998; }
    .tour-spot {
      position: fixed; z-index: 9999; border-radius: 12px; pointer-events: none;
      box-shadow: 0 0 0 9999px rgba(var(--scrim-rgb), 0.74);
      outline: 2px solid rgba(var(--accent-rgb), 0.85);
      transition: left 0.25s ease, top 0.25s ease, width 0.25s ease, height 0.25s ease;
    }
    .tour-spot.none { outline: none; }
    .tour-tip {
      position: fixed; z-index: 10000; max-width: calc(100vw - 32px);
      background: var(--surface); border: 1px solid var(--border); border-top: 3px solid var(--accent); border-radius: 12px;
      padding: 18px 18px 14px; color: var(--text); text-align: left;
      font-family: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      box-shadow: 0 16px 40px rgba(var(--shadow-rgb), 0.5);
    }
    .tour-tip.centered { left: 50% !important; top: 50% !important; transform: translate(-50%, -50%); }
    .tour-count { font-size: 11px; font-weight: 600; letter-spacing: 0.04em; text-transform: uppercase; color: var(--accent); margin-bottom: 6px; }
    .tour-tip h3 { font-size: 16px; font-weight: 700; line-height: 1.3; color: var(--text); margin-bottom: 6px; }
    .tour-body { font-size: 13.5px; line-height: 1.45; color: var(--text-muted); }
    .tour-body b { color: var(--text); font-weight: 600; }
    .tour-body p + p { margin-top: 2px; }
    .tour-mock { display: flex; gap: 6px; margin-top: 12px; }
    .tour-mock span {
      padding: 7px 11px; border-radius: 8px; font-size: 12.5px;
      background: var(--surface); border: 1px solid var(--border); color: var(--text);
    }
    .tour-mock span:first-child { flex: 1; }
    .tour-mock span:last-child { font-weight: 600; }
    .tour-dot { display: inline-block; width: 9px; height: 9px; border-radius: 50%; vertical-align: 0; }
    .tour-actions { display: flex; align-items: center; gap: 8px; margin-top: 16px; }
    .tour-spacer { flex: 1; }
    .tour-actions button { font-family: inherit; font-size: 13px; cursor: pointer; border-radius: 8px; }
    .tour-skip { background: none; border: none; color: var(--text-faint); padding: 6px 0; }
    .tour-skip:hover { color: var(--text-faint); }
    .tour-back { background: var(--surface-2); border: 1px solid var(--border); color: var(--text); padding: 7px 12px; }
    .tour-back:hover { border-color: var(--border-strong); }
    .tour-next { background: var(--accent); border: 1px solid var(--accent); color: var(--surface); font-weight: 600; padding: 7px 14px; }
    .tour-next:hover { background: var(--accent-600); border-color: var(--accent-600); }
    .tour-point { border-color: var(--accent) !important; box-shadow: 0 0 0 3px rgba(var(--accent-rgb), 0.18); flex-wrap: wrap; }
    .tour-point-hint { flex-basis: 100%; margin-top: 6px; font-size: 12px; font-weight: 600; color: var(--accent); }
    .tour-actions button:focus { outline: none; }
    .tour-actions button:focus-visible { outline: 2px solid rgba(var(--accent-rgb), 0.6); outline-offset: 2px; }
"""

TOUR_JS = """
const TOUR_TOTAL = 9;

function markOnboarded() {
  fetch("/api/onboarding/done", { method: "POST", keepalive: true }).catch(() => {});
}

// Resolves once `selector` matches a visible element, or after `ms` anyway --
// a step whose target never shows up just falls back to a centered card.
function waitFor(selector, ms) {
  return new Promise(resolve => {
    const start = Date.now();
    (function check() {
      const el = document.querySelector(selector);
      if ((el && el.getBoundingClientRect().width) || Date.now() - start > (ms || 3000)) return resolve(el);
      setTimeout(check, 80);
    })();
  });
}

const Tour = (() => {
  let steps = [], idx = 0, opts = {}, els = null;

  function targetEl() {
    // A step's target is a selector, or a function returning one (the home page points at a different control
    // on a phone, where the header folds into the ☰ menu).
    const raw = steps[idx] && steps[idx].target;
    const sel = typeof raw === "function" ? raw() : raw;
    const el = sel ? document.querySelector(sel) : null;
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return r.width && r.height ? el : null;
  }

  function place() {
    if (!els) return;
    const { spot, tip } = els;
    const vw = window.innerWidth, vh = window.innerHeight;
    const tw = Math.min(420, vw - 32);
    tip.style.width = tw + "px";
    const el = targetEl();
    if (!el) {
      spot.classList.add("none");
      spot.style.cssText = `left:${vw / 2}px;top:${vh / 2}px;width:0;height:0`;
      tip.classList.add("centered");
      return;
    }
    spot.classList.remove("none");
    tip.classList.remove("centered");
    const r = (steps[idx].rect && steps[idx].rect()) || el.getBoundingClientRect(), pad = 6;
    const left = Math.max(r.left - pad, 4), top = Math.max(r.top - pad, 4);
    const right = Math.min(r.right + pad, vw - 4), bottom = Math.min(r.bottom + pad, vh - 4);
    spot.style.cssText = `left:${left}px;top:${top}px;width:${right - left}px;height:${bottom - top}px`;
    // Below, above, then beside the target; overlap it only as a last resort.
    const th = tip.offsetHeight, gap = 14;
    const centeredX = Math.min(Math.max(left + (right - left) / 2 - tw / 2, 16), vw - tw - 16);
    const sideY = Math.min(Math.max(top, 12), vh - th - 12);
    let x = centeredX, y;
    if (bottom + gap + th <= vh - 12) y = bottom + gap;
    else if (top - gap - th >= 12) y = top - gap - th;
    else if (left - gap - tw >= 16) { x = left - gap - tw; y = sideY; }
    else if (right + gap + tw <= vw - 16) { x = right + gap; y = sideY; }
    else y = Math.max(12, vh - th - 12);
    tip.style.left = x + "px";
    tip.style.top = y + "px";
  }

  function onKey(e) {
    if (e.key === "Escape") end(true);
  }

  async function show(n) {
    idx = n;
    const s = steps[idx];
    if (s.before) await s.before();
    if (!els) return;  // ended while waiting
    const last = idx === steps.length - 1 && !s.onNext;
    els.tip.innerHTML = `
      <div class="tour-count">Étape ${(opts.offset || 0) + idx + 1} sur ${TOUR_TOTAL}</div>
      <h3>${s.title}</h3>
      <div class="tour-body">${typeof s.body === "function" ? s.body() : s.body}</div>
      <div class="tour-actions">
        ${last ? "" : '<button class="tour-skip" type="button">Passer</button>'}
        <span class="tour-spacer"></span>
        ${idx > 0 ? '<button class="tour-back" type="button">Retour</button>' : ""}
        <button class="tour-next" type="button">${s.next || (last ? "Terminer" : "Suivant")}</button>
      </div>`;
    const skip = els.tip.querySelector(".tour-skip");
    if (skip) skip.onclick = () => end(true);
    const back = els.tip.querySelector(".tour-back");
    if (back) back.onclick = () => show(idx - 1);
    const next = els.tip.querySelector(".tour-next");
    next.onclick = () => {
      if (s.onNext) return s.onNext();
      if (idx < steps.length - 1) show(idx + 1); else end(false);
    };
    place();
    requestAnimationFrame(place);
    setTimeout(place, 400);
    setTimeout(place, 1000);
    next.focus({ preventScroll: true });
  }

  function end(skipped) {
    if (!els) return;
    Object.values(els).forEach(el => el.remove());
    els = null;
    window.removeEventListener("resize", place);
    window.removeEventListener("scroll", place, true);
    document.removeEventListener("keydown", onKey);
    if (opts.onEnd) opts.onEnd(skipped);
  }

  function start(tourSteps, tourOpts) {
    if (els) return;
    steps = tourSteps;
    opts = tourOpts || {};
    const blocker = document.createElement("div");
    blocker.className = "tour-blocker";
    const spot = document.createElement("div");
    spot.className = "tour-spot none";
    const tip = document.createElement("div");
    tip.className = "tour-tip centered";
    tip.setAttribute("role", "dialog");
    tip.setAttribute("aria-modal", "true");
    document.body.append(blocker, spot, tip);
    els = { blocker, spot, tip };
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    document.addEventListener("keydown", onKey);
    show(0);
  }

  return { start, end };
})();
"""

HOME_TOUR_JS = """
const TOUR_EXAMPLE_DOMAIN = "anthropic.com";
// Below 1040px the header's controls live in the ☰ menu (bandeau layout 2026-10-09, breakpoint
// raised from 640px on 2026-10-23). Keep in sync with the @media rule in web/templates/search.py.
const tourNarrow = () => window.matchMedia("(max-width: 1040px)").matches;

function resetSearch() {
  searchEl.value = "";
  lastQuery = "";
  resultsEl.innerHTML = "";
  addBtn.style.display = "none";
  closeDemoQueue();
}

// The tour opens the drawer on made-up rows, without openQueueDrawer(): no
// polling (it would overwrite them) and no mark-seen call (it would clear the
// user's real "done" badge).
const DEMO_QUEUE_ROWS = [
  { status: "processing", url: "https://mistral.ai" },
  { status: "queued", url: "https://huggingface.co" },
  { status: "done", url: "https://cohere.com", result: { name: "Cohere", domain: "cohere.com" } },
  { id: 0, status: "error", url: "https://startup-exemple.io", error_message: "site inaccessible" },
];

function openDemoQueue() {
  queueStatusFilter = "";
  queueTabs.forEach(t => t.classList.toggle("active", t.dataset.status === ""));
  renderQueue(DEMO_QUEUE_ROWS);
  // Point at the finished row: that's the one you click to open the startup.
  const doneRow = queuePanel.querySelector(".queue-row-clickable");
  if (doneRow) {
    doneRow.classList.add("tour-point");
    doneRow.insertAdjacentHTML("beforeend", '<div class="tour-point-hint">Cliquez pour ouvrir sa page →</div>');
  }
  queueDrawer.classList.add("open");
  queueBackdrop.classList.add("open");
  queueToggleBtn.classList.add("open");
  return new Promise(resolve => setTimeout(resolve, 300));  // drawer slide-in
}

function closeDemoQueue() {
  if (!queueDrawer.classList.contains("open")) return;
  queueDrawer.classList.remove("open");
  queueBackdrop.classList.remove("open");
  queueToggleBtn.classList.remove("open");
  queuePanel.innerHTML = "";
}

function startHomeTour() {
  closeQueueDrawer();
  Tour.start([
    {
      title: "Bienvenue sur Kinn",
      body: "<p>Kinn cartographie les startups et leurs concurrents.</p>"
        + "<p>Voici un tour rapide de l'app, en moins d'une minute.</p>",
      next: "C'est parti",
    },
    {
      target: "#search-wrap",
      before: resetSearch,
      title: "Rechercher une startup",
      body: "<p>Tapez le nom d'une startup ou l'adresse de son site.</p>"
        + "<p>Chaque résultat affiche ses secteurs et sa description.</p>"
        + "<p>Cliquez dessus pour ouvrir sa page.</p>",
    },
    {
      target: "#news-section",
      before: resetSearch,
      title: "Les dernières news",
      body: "<p>Sous la recherche, les derniers jours d'actualité des médias sélectionnés.</p>"
        + "<p>Uniquement trois types d'événement : <b>levées</b>, <b>partenariats commerciaux</b> et <b>acquisitions</b>.</p>"
        + "<p>Faites défiler le bandeau avec les flèches ‹ ›. Un clic sur le titre ouvre l'article, "
        + "un clic sur la pastille ouvre la page de la startup.</p>",
    },
    {
      target: "#search-wrap",
      before: resetSearch,
      title: "Elle n'est pas dans la base ? Ajoutez-la",
      body: "<p>Collez l'adresse de son site.</p>"
        + "<p>Si elle est inconnue, un bouton <b>Ajouter</b> apparaît.</p>"
        + "<p>Kinn analyse alors le site et cherche ses concurrents.</p>"
        + "<p>Comptez quelques minutes.</p>"
        + '<div class="tour-mock"><span>mistral.ai</span><span>Ajouter</span></div>',
    },
    {
      target: () => tourNarrow() ? "#menu-btn" : "#queue-toggle-btn",
      before: resetSearch,
      title: "Suivre vos ajouts",
      body: () => (tourNarrow()
          ? "<p>Le menu ☰ ouvre la liste d'attente (« En attente »), avec le nombre d'ajouts en cours.</p>"
          : "<p>Le bouton <b>En attente</b> ouvre la liste d'attente, avec le nombre d'ajouts en cours.</p>")
        + (tourNarrow()
          ? "<p>Dans le menu, une pastille apparaît sur « En attente » quand il y a du nouveau :</p>"
          : "<p>Une pastille apparaît dessus quand il y a du nouveau :</p>")
        + '<p><span class="tour-dot" style="background:var(--info)"></span> bleue pour un ajout terminé, <span class="tour-dot" style="background:var(--danger)"></span> rouge pour un échec.</p>',
    },
    {
      target: "#queue-drawer",
      before: openDemoQueue,
      title: "La liste d'attente",
      body: "<p>Chaque startup ajoutée passe par ces étapes :</p>"
        + "<p><b>en attente</b>, <b>traitement</b>, puis <b>terminé</b> ou <b>échec</b>.</p>"
        + "<p>Une fois terminée, <b>cliquez sur sa ligne</b> pour ouvrir sa page.</p>"
        + "<p>Un échec peut être relancé. <i>(Exemples fictifs.)</i></p>",
    },
    {
      target: "#results .card",
      before: async () => {
        closeDemoQueue();
        searchEl.value = "Anthropic";
        doSearch("Anthropic");
        await waitFor("#results .card", 3000);
      },
      title: "Ouvrir la page d'une startup",
      body: "<p>Prenons <b>Anthropic</b> comme exemple.</p>"
        + "<p>Un clic sur sa carte ouvre sa page, avec ses concurrents.</p>",
      next: "Voir Anthropic →",
      onNext: () => {
        const card = document.querySelector(`#results .card[data-domain="${TOUR_EXAMPLE_DOMAIN}"]`)
          || document.querySelector("#results .card");
        const domain = card ? card.dataset.domain : TOUR_EXAMPLE_DOMAIN;
        window.location.href = "/startup/" + encodeURIComponent(domain) + "?tour=1";
      },
    },
  ], {
    offset: 0,
    onEnd: skipped => {
      resetSearch();
      if (skipped) markOnboarded();
    },
  });
}

document.getElementById("tour-btn").addEventListener("click", startHomeTour);
if (SHOW_TOUR) startHomeTour();
"""

STARTUP_TOUR_JS = """
// Clicks the first node matching `pred`, exactly as a user would (selection
// ring + panel). Returns false when no node matches.
function selectNode(pred) {
  const match = d3.selectAll("#graph .node").filter(pred);
  if (match.empty()) return false;
  match.select("circle").node().dispatchEvent(new MouseEvent("click", { bubbles: true }));
  return true;
}

// Union of the node boxes, so the spotlight frames the graph itself rather
// than the whole (mostly empty) canvas.
function graphNodesRect() {
  const rects = [...document.querySelectorAll("#graph .node")].map(n => n.getBoundingClientRect());
  if (!rects.length) return null;
  const left = Math.min(...rects.map(r => r.left)), top = Math.min(...rects.map(r => r.top));
  const right = Math.max(...rects.map(r => r.right)), bottom = Math.max(...rects.map(r => r.bottom));
  return { left: left - 16, top: top - 16, right: right + 16, bottom: bottom + 16 };
}

function startStartupTour() {
  const name = () => document.getElementById("page-name").textContent || "cette startup";
  const panel = document.getElementById("panel");
  Tour.start([
    {
      target: "#graph-col",
      rect: graphNodesRect,
      before: async () => {
        await waitFor("#graph .node", 4000);
        // On mobile the panel is a bottom sheet covering the graph.
        if (isMobile()) panel.style.display = "none";
      },
      title: "Le graphe des concurrents",
      body: () => `<p>Au centre, <b>${name()}</b>. Autour, ses concurrents.</p>`
        + "<p>Plus un point est gros, plus le concurrent est proche.</p>"
        + "<p>Sa couleur indique son secteur.</p>",
    },
    {
      target: "#panel",
      before: () => {
        selectNode(d => !d._isCenter && d.domain === "openai.com") || selectNode(d => !d._isCenter);
        panel.style.display = "flex";
      },
      title: "La fiche d'un concurrent",
      body: () => `<p>Un clic sur un point ouvre sa fiche, ici <b>${document.getElementById("panel-name").textContent}</b>.</p>`
        + "<p>Description, secteurs, site et LinkedIn.</p>"
        + "<p><b>View graph&nbsp;→</b> ouvre sa page, avec ses propres concurrents.</p>",
    },
    {
      target: "#back",
      title: "Revenir à l'accueil",
      body: "<p>Le logo <b>Kinn</b>, en haut à gauche, vous ramène à l'accueil depuis n'importe quelle page.</p>"
        + "<p>Relancez ce tutoriel à tout moment avec le bouton <b>?</b>.</p>",
    },
  ], {
    offset: 6,
    onEnd: () => {
      selectNode(d => d._isCenter);
      panel.style.display = "flex";
      markOnboarded();
    },
  });
}

if (new URLSearchParams(window.location.search).get("tour") === "1") {
  history.replaceState(null, "", window.location.pathname);
  startStartupTour();
}
"""
