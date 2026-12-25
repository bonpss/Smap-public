"""The owner's edit mode ("Mode édition", 2026-10-09): the header switch, the banner, and the LinkedIn editor of the
startup panel. Only web/edit_mode.render() ever puts these in a page, and only for the owner -- a member's page is
the template it always was. Colours are the theme's CSS custom properties only: in edit mode the whole token set is the dark one
(theme.EDIT_THEME_CSS), so these fragments follow it without knowing.
"""

# The switch, placed where each page template has __EDIT_TOGGLE__ (the right end of its header). Self-contained:
# its <style> and <script> ride with it, so a page outside edit mode differs from the member's by this fragment
# and nothing else. Flipping it POSTs /api/me/edit-mode and reloads: the server re-renders the page in the other
# palette, with or without the owner's controls, instead of the browser patching itself half-way.
_TOGGLE = """<style>
    .smap-edit-toggle {
      display: inline-flex; align-items: center; gap: 8px; flex-shrink: 0; margin-left: auto;
      background: none; border: none; padding: 4px 2px; cursor: pointer; font: inherit; font-size: 12.5px;
      color: var(--text-muted); white-space: nowrap; user-select: none;
    }
    #topbar-search ~ .smap-edit-toggle, #site-search ~ .smap-edit-toggle, #dash-generated ~ .smap-edit-toggle, #nav-actions .smap-edit-toggle { margin-left: 0; }
    .smap-edit-toggle:hover { color: var(--text); }
    .smap-edit-toggle:disabled { cursor: progress; opacity: 0.6; }
    .smap-edit-sw {
      position: relative; width: 34px; height: 19px; flex-shrink: 0; border-radius: 10px;
      background: var(--surface-2); border: 1px solid var(--border-strong); transition: background 0.2s, border-color 0.2s;
    }
    .smap-edit-sw::after {
      content: ""; position: absolute; top: 2px; left: 2px; width: 13px; height: 13px; border-radius: 50%;
      background: var(--text-faint); transition: transform 0.2s, background 0.2s;
    }
    .smap-edit-toggle[aria-checked="true"] { color: var(--text); }
    .smap-edit-toggle[aria-checked="true"] .smap-edit-sw { background: var(--accent); border-color: var(--accent); }
    .smap-edit-toggle[aria-checked="true"] .smap-edit-sw::after { transform: translateX(15px); background: var(--surface); }
    @media (max-width: 480px) { .smap-edit-toggle .smap-edit-label { display: none; } }
  </style>
  <button type="button" id="edit-toggle" class="smap-edit-toggle" role="switch" aria-checked="__ON__"
          title="Mode édition : visible par toi seul" onclick="smapToggleEdit(this)"><span class="smap-edit-label">Mode édition</span><span class="smap-edit-sw" aria-hidden="true"></span></button>
  <script>
  function smapToggleEdit(btn) {
    const on = btn.getAttribute("aria-checked") !== "true";
    btn.disabled = true;
    fetch("/api/me/edit-mode", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ on: on }),
    })
      .then(r => r.ok ? location.reload() : r.json().catch(() => ({})).then(d => { throw new Error(d.detail || r.status); }))
      .catch(e => { btn.disabled = false; alert("Mode édition non modifié : " + e.message); });
  }
  </script>
"""


def toggle(on: bool) -> str:
    return _TOGGLE.replace("__ON__", "true" if on else "false")


# The banner across the top of every page in edit mode (mockup option A). Fixed, and the body gets a transparent
# top border of the same height, so no page layout -- the 100vh graph pages included -- has to know about it.
BANNER_CSS = """    .smap-edit-banner {
      position: fixed; top: 0; left: 0; right: 0; height: 28px; z-index: 12;
      display: flex; align-items: center; gap: 10px; padding: 0 14px; overflow: hidden; white-space: nowrap;
      background: var(--surface-2); color: var(--accent-700); border-bottom: 1px solid var(--border);
      font: 600 12px/1 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; letter-spacing: 0.02em;
    }
    .smap-edit-banner small { font-weight: 400; font-size: 11.5px; color: var(--text-2); overflow: hidden; text-overflow: ellipsis; }
    .smap-edit-banner .sp { flex: 1; }
    html.edit-mode body { border-top: 28px solid transparent; }
    @media (max-width: 640px) { .smap-edit-banner .smap-edit-more { display: none; } }
"""

BANNER = ('<div class="smap-edit-banner" role="status"><span>✎ MODE ÉDITION</span>'
          '<small class="smap-edit-more">tes changements sont visibles par tous · le pipeline ne réécrira pas un champ '
          'modifié à la main</small><span class="sp"></span><small>visible par toi seul</small></div>')


# The LinkedIn editor, appended to the startup page and the full graph (both have #panel-linkedin) in edit mode
# only. It wraps the page's own showPanel() rather than living inside it, so the templates stay what members get.
LINKEDIN_EDITOR = """<style>
    #panel-links { flex-wrap: wrap; align-items: center; }
    .smap-pen {
      border: 1px dashed var(--accent); background: transparent; color: var(--accent-700); border-radius: 8px;
      padding: 0 10px; height: 34px; font: inherit; font-size: 12px; cursor: pointer;
    }
    .smap-pen:hover { background: rgba(var(--accent-rgb), 0.12); }
    .smap-manual {
      display: none; font-size: 10.5px; color: var(--accent-700); border: 1px solid var(--accent);
      border-radius: 8px; padding: 1px 6px; white-space: nowrap;
    }
    .smap-manual.on { display: inline-block; }
    #smap-li-editor { display: none; padding: 10px; border: 1px solid var(--accent); border-radius: 8px; background: var(--surface); }
    #smap-li-editor.open { display: block; }
    #smap-li-editor label { display: block; font-size: 11px; color: var(--text-faint); }
    #smap-li-input {
      width: 100%; margin: 5px 0 8px; padding: 7px 9px; border: 1px solid var(--border-strong); border-radius: 6px;
      background: var(--bg); color: var(--text); font: inherit; font-size: 13px;
    }
    #smap-li-input:focus { outline: 2px solid rgba(var(--accent-rgb), 0.35); border-color: var(--accent); }
    #smap-li-editor .row { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
    .smap-btn { border: 1px solid transparent; border-radius: 6px; padding: 6px 11px; font: inherit; font-size: 12.5px; cursor: pointer; }
    .smap-btn.p { background: var(--accent); color: var(--surface); }
    .smap-btn.p:hover { background: var(--accent-600); }
    .smap-btn.s { background: var(--surface-2); color: var(--text-2); border-color: var(--border); }
    .smap-btn:disabled { opacity: 0.6; cursor: progress; }
    .smap-lock { font-size: 11px; color: var(--text-faint); margin-left: auto; }
    #smap-li-error { display: none; font-size: 12px; color: var(--danger); margin-top: 6px; }
    #smap-li-saved { display: none; font-size: 11.5px; color: var(--success); }
  </style>
  <script>
  (() => {
    const links = document.getElementById("panel-links");
    const liEl = document.getElementById("panel-linkedin");
    if (!links || !liEl || typeof showPanel !== "function") return;
    const pen = document.createElement("button");
    pen.type = "button"; pen.className = "smap-pen"; pen.id = "smap-li-pen"; pen.textContent = "✎ LinkedIn";
    pen.title = "Modifier la page LinkedIn (verrouillée ensuite contre le pipeline)";
    const tag = document.createElement("span");
    tag.className = "smap-manual"; tag.id = "smap-li-manual"; tag.textContent = "modifié à la main";
    tag.title = "Saisi à la main : l'ingestion et les backfills ne le réécriront pas";
    links.append(pen, tag);
    const ed = document.createElement("div");
    ed.id = "smap-li-editor";
    ed.innerHTML = '<label for="smap-li-input">Page LinkedIn</label>' +
      '<input id="smap-li-input" type="url" maxlength="300" placeholder="https://www.linkedin.com/company/…" autocomplete="off">' +
      '<div class="row"><button type="button" class="smap-btn p" id="smap-li-save">Enregistrer</button>' +
      '<button type="button" class="smap-btn s" id="smap-li-cancel">Annuler</button>' +
      '<span class="smap-lock">🔒 verrouillé contre le pipeline</span></div>' +
      '<div id="smap-li-error"></div>';
    const saved = document.createElement("div");
    saved.id = "smap-li-saved"; saved.textContent = "✓ LinkedIn enregistré";
    links.after(ed, saved);
    const input = ed.querySelector("#smap-li-input"), err = ed.querySelector("#smap-li-error");
    const saveBtn = ed.querySelector("#smap-li-save");
    let current = null;   // the node the panel shows
    const editState = node => "/api/startups/" + encodeURIComponent(node.domain) + "/edit-state";

    function paintLink(url) {
      if (url) { liEl.href = url; liEl.style.display = ""; } else { liEl.style.display = "none"; }
      // the row stays visible in edit mode: the pen lives in it, even for a startup with no link at all
      links.style.display = "";
    }
    function close() { ed.classList.remove("open"); err.style.display = "none"; }
    pen.onclick = () => {
      if (ed.classList.contains("open")) { close(); return; }
      input.value = (current && current.linkedin_url) || "";
      saved.style.display = "none"; err.style.display = "none";
      ed.classList.add("open"); input.focus();
    };
    ed.querySelector("#smap-li-cancel").onclick = close;
    input.addEventListener("keydown", e => {
      if (e.key === "Enter") saveBtn.click();
      if (e.key === "Escape") close();
    });
    saveBtn.onclick = () => {
      if (!current) return;
      const node = current;
      saveBtn.disabled = true; err.style.display = "none";
      fetch("/api/startups/" + encodeURIComponent(node.domain) + "/linkedin", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url: input.value }),
      })
        .then(r => r.ok ? fetch(editState(node)) : r.json().catch(() => ({})).then(d => {
          throw new Error(typeof d.detail === "string" ? d.detail : "Erreur " + r.status);
        }))
        .then(r => r.json())
        .then(d => {
          node.linkedin_url = d.linkedin_url || "";
          if (current === node) {
            paintLink(node.linkedin_url);
            tag.classList.add("on");
            close();
            saved.style.display = "block";
            setTimeout(() => { saved.style.display = "none"; }, 2200);
          }
        })
        .catch(e => { err.textContent = e.message; err.style.display = "block"; })
        .finally(() => { saveBtn.disabled = false; });
    };

    const pagesShowPanel = showPanel;
    showPanel = function (node, ...rest) {
      pagesShowPanel(node, ...rest);
      current = node;
      close(); saved.style.display = "none"; tag.classList.remove("on");
      links.style.display = "";
      if (!node || !node.domain) return;
      fetch(editState(node))
        .then(r => (r.ok ? r.json() : null))
        .then(d => {
          if (!d || current !== node) return;
          tag.classList.toggle("on", (d.manual_fields || []).includes("linkedin_url"));
        })
        .catch(() => {});
    };
  })();
  </script>
"""


# The "startup reroll" button and review panel: re-run every candidate pipeline for the current startup, and later
# review/accept/reject the result. Appended after LINKEDIN_EDITOR (edit_mode.render()), so it wraps the showPanel
# LINKEDIN_EDITOR already wrapped. Reuses LINKEDIN_EDITOR's .smap-pen / .smap-btn classes rather than redefining them.
REROLL_PANEL = """<style>
    #smap-rr-status { font-size: 11.5px; color: var(--text-faint); margin-left: 6px; }
    #smap-rr-panel {
      display: none; margin-top: 8px; padding: 10px; border: 1px solid var(--accent); border-radius: 8px;
      background: var(--surface); font-size: 12.5px; color: var(--text);
    }
    #smap-rr-panel.open { display: block; }
    #smap-rr-panel h4 { margin: 0 0 6px; font-size: 12px; color: var(--text-2); }
    #smap-rr-panel .row { display: flex; gap: 6px; align-items: baseline; flex-wrap: wrap; margin: 2px 0; }
    #smap-rr-panel .old { color: var(--text-faint); text-decoration: line-through; }
    #smap-rr-panel .new { color: var(--success); }
    #smap-rr-panel .warn { color: var(--danger); }
    #smap-rr-panel .round { border-top: 1px solid var(--border); padding-top: 6px; margin-top: 6px; }
    #smap-rr-panel .cap { font-size: 11px; color: var(--text-faint); }
    #smap-rr-panel .err { color: var(--danger); margin-top: 6px; }
    #smap-rr-panel .actions { margin-top: 10px; display: flex; gap: 6px; }
  </style>
  <script>
  (() => {
    const links = document.getElementById("panel-links");
    if (!links || typeof showPanel !== "function") return;
    const FIELD_LABELS = {
      name: "Nom", website: "Site", description: "Description", sectors: "Secteurs",
      subsectors: "Sous-secteurs", sub_subsectors: "Sous-sous-secteurs", tags: "Tags",
      ai_usage: "Usage IA", country: "Pays", founding_year: "Année de création", linkedin_url: "LinkedIn",
      flaticon_url: "Favicon",
    };
    // the baseline snapshot (edit.py's api_startup_reroll) stores sector/subsector singular; the candidate
    // profile (startup_reroll.py) uses sectors/subsectors plural -- same data, different key names.
    const BASELINE_ALIAS = { sectors: "sector", subsectors: "subsector" };

    const btn = document.createElement("button");
    btn.type = "button"; btn.className = "smap-pen"; btn.id = "smap-rr-btn"; btn.textContent = "↻ Revérifier";
    btn.title = "Relancer l'analyse (profil, concurrents, financements) pour revue";
    const status = document.createElement("span");
    status.id = "smap-rr-status";
    links.append(btn, status);
    const panel = document.createElement("div");
    panel.id = "smap-rr-panel";
    links.after(panel);

    let current = null;      // the node the panel shows
    let timer = null;        // active poll interval
    let run = null;          // the active run row, or null

    function ajax(url, opts) {
      return fetch(url, { ...opts, headers: { ...(opts && opts.headers), "X-Requested-With": "XMLHttpRequest" } });
    }
    function stopPoll() { if (timer) { clearInterval(timer); timer = null; } }
    function reset() {
      stopPoll(); run = null; status.textContent = "";
      panel.classList.remove("open"); panel.innerHTML = "";
      btn.disabled = false; btn.style.display = "";
    }

    function fmtVal(v) {
      if (Array.isArray(v)) return v.join(", ") || "n.c.";
      return (v === null || v === undefined || v === "") ? "n.c." : stripEmDashes(String(v));
    }
    function diffRows(baseline, candidate) {
      const rows = [];
      for (const key of Object.keys(FIELD_LABELS)) {
        if (!(key in candidate)) continue;
        const bkey = BASELINE_ALIAS[key] || key;
        const a = baseline ? baseline[bkey] : undefined, b = candidate[key];
        if (b === null || b === undefined || b === "" || (Array.isArray(b) && !b.length)) continue;  // not applied: the fiche keeps its value
        if (JSON.stringify(a ?? null) === JSON.stringify(b ?? null)) continue;
        const show = key === "flaticon_url" ? v => /^https:\\/\\/[^"<>\\s]+$/.test(v || "") ? `<img src="${v}" alt="" height="32">` : fmtVal(v) : fmtVal;
        rows.push(`<div class="row"><b>${FIELD_LABELS[key]}</b> <span class="old">${show(a)}</span> → <span class="new">${show(b)}</span></div>`);
      }
      return rows.join("") || '<div class="row cap">Profil identique.</div>';
    }
    function competitorRows(baselineCompetitors, competitors) {
      const baseIds = new Set((baselineCompetitors || []).map(c => c.id));
      const rows = [];
      for (const c of (competitors || [])) {
        if (c.link_type === true && !baseIds.has(c.id)) rows.push(`<div class="row new">+ ${c.name} : nouveau lien</div>`);
        else if (c.link_type === false && baseIds.has(c.id)) rows.push(`<div class="row warn">⚠ ${c.name} : lien retiré, à vérifier</div>`);
      }
      return rows.join("") || '<div class="row cap">Aucun changement de concurrent.</div>';
    }
    function fundingRoundLabel(r) {
      return [r.inferred_type ? r.inferred_type + " (déduit)" : r.round_type, r.amount_raw || r.amount, r.announced_date].filter(Boolean).join(" · ") || "Levée";
    }
    function fundingRoundsHtml(rounds, existingRounds) {
      if (!rounds || !rounds.length) return '<div class="row cap">Aucune levée détectée.</div>';
      const existing = existingRounds || [];
      const options = existing.map(e => `<option value="${e.id}">${fundingRoundLabel(e)} (#${e.id})</option>`).join("");
      return rounds.map((r, i) => `<div class="round" data-round="${i}">
          <div class="row"><b>${fundingRoundLabel(r)}</b></div>
          ${r.owner_rejected ? '<div class="row warn">rétractée par décision propriétaire; excluez-la du reroll ou restaurez-la via le flux existant</div>' : '<label class="row"><input type="radio" name="smap-rr-round-' + i + '" value="new" checked> Nouvelle levée</label>'}
          ${r.owner_rejected ? '<label class="row"><input type="radio" name="smap-rr-round-' + i + '" value="skip" checked> Exclure cette levée du reroll</label><div class="row cap">Restaurez cette levée via le flux de restauration existant avant de la réutiliser.</div>' : '<label class="row"><input type="radio" name="smap-rr-round-' + i + '" value="existing" ' + (existing.length ? '' : 'disabled') + '> Mettre à jour la levée existante : <select ' + (existing.length ? '' : 'disabled') + '>' + options + '</select></label><label class="row"><input type="radio" name="smap-rr-round-' + i + '" value="skip"> Ne rien changer (ignorer cette levée)</label>'}
        </div>`).join("") +
        (existing.length ? '<div class="row cap">Serveur : une levée quasi-identique à une levée existante est bloquée '
          + 'automatiquement si « Nouvelle levée » reste choisi par erreur.</div>'
          : '<div class="row cap">Aucune levée existante sur cette fiche : chaque levée sera créée comme nouvelle levée.</div>');
    }
    function readRoundDecisions(nRounds) {
      const decisions = {};
      for (let i = 0; i < nRounds; i++) {
        const checked = panel.querySelector(`input[name="smap-rr-round-${i}"]:checked`);
        if (!checked || checked.value === "new") { decisions[i] = "new"; continue; }
        if (checked.value === "skip") { decisions[i] = "skip"; continue; }
        const select = checked.closest(".row").querySelector("select");
        decisions[i] = select && select.value ? parseInt(select.value, 10) : "new";
      }
      return decisions;
    }

    function renderReview(r) {
      const candidates = r.candidate_results || [];
      const profileC = candidates.find(c => c.kind === "profile") || {};
      const fundingC = candidates.find(c => c.kind === "funding") || {};
      const baseline = r.baseline_snapshot || {};
      const rounds = (fundingC.candidate && fundingC.candidate.funding_rounds) || [];
      const unread = Number(fundingC.candidate && fundingC.candidate.unread_sources) || 0;
      panel.innerHTML = `<h4>Revue du reroll</h4>
        <div>${diffRows(baseline.profile, profileC.profile || {})}</div>
        <h4>Concurrents</h4>
        <div>${competitorRows(baseline.competitors, profileC.competitors)}</div>
        <h4>Financements</h4>
        ${unread > 0 ? `<div class="row warn">⚠ ${unread} source(s) n'ont pas pu être lues : levées à vérifier à la main.</div>` : ""}
        <div>${fundingRoundsHtml(rounds, baseline.funding_rounds)}</div>
        <div class="err" id="smap-rr-err" style="display:none"></div>
        <div class="actions">
          <button type="button" class="smap-btn p" id="smap-rr-accept">Accepter</button>
          <button type="button" class="smap-btn s" id="smap-rr-reject">Rejeter</button>
        </div>`;
      panel.classList.add("open");
      status.textContent = "";
      btn.style.display = "none";
      panel.querySelector("#smap-rr-reject").onclick = () => doReject(r);
      panel.querySelector("#smap-rr-accept").onclick = () => doAccept(r, rounds.length);
    }

    function doReject(r) {
      ajax(`/api/startups/${encodeURIComponent(r.domain)}/reroll/${encodeURIComponent(r.id)}/reject`, { method: "POST" })
        .then(resp => { if (resp.status === 204 || resp.status === 409) reset(); });
    }
    function doAccept(r, nRounds) {
      const rounds = ((r.candidate_results || []).find(c => c.kind === "funding") || {}).candidate;
      const decisions = readRoundDecisions(nRounds);
      const err = panel.querySelector("#smap-rr-err");
      err.style.display = "none";
      ajax(`/api/startups/${encodeURIComponent(r.domain)}/reroll/${encodeURIComponent(r.id)}/accept`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ round_decisions: decisions }),
      })
        .then(resp => resp.json().catch(() => ({})).then(d => ({ resp, d })))
        .then(({ resp, d }) => {
          if (resp.status === 202) { location.reload(); return; }
          if (resp.status === 409) { reset(); poll(r.domain); return; }
          err.textContent = (d.detail && (d.detail.message || d.detail)) || "Erreur " + resp.status;
          err.style.display = "block";
        })
        .catch(() => { err.textContent = "Erreur réseau."; err.style.display = "block"; });
    }

    function applyRun(r) {
      run = r;
      if (!r) { reset(); return; }
      if (r.status === "pending" || r.status === "running") {
        panel.classList.remove("open"); panel.innerHTML = "";
        btn.style.display = "none"; status.textContent = "Analyse en cours…";
      } else if (r.status === "review") {
        stopPoll(); renderReview(r);
      } else if (r.status === "applying") {
        panel.classList.remove("open"); panel.innerHTML = "";
        btn.style.display = "none"; status.textContent = "Application en cours…";
      } else if (r.status === "failed") {
        stopPoll(); panel.classList.remove("open"); panel.innerHTML = "";
        btn.disabled = false; btn.style.display = "";
        status.textContent = "Revérification échouée ; réessayer.";
      } else {
        reset();
      }
    }
    function poll(domain) {
      stopPoll();
      timer = setInterval(() => {
        if (!run) { stopPoll(); return; }
        fetch(`/api/startups/${encodeURIComponent(domain)}/reroll/${encodeURIComponent(run.id)}`)
          .then(r => r.ok ? r.json() : Promise.reject(new Error("Lecture du reroll impossible.")))
          .then(d => { if (current && current.domain === domain) applyRun(d); })
          .catch(e => {
            stopPoll();
            if (current && current.domain === domain) {
              status.textContent = e.message || "Lecture du reroll impossible.";
              btn.disabled = false; btn.style.display = "";
            }
          });
      }, 4000);
    }

    btn.onclick = () => {
      if (!current) return;
      const node = current;
      btn.disabled = true; status.textContent = "Analyse en cours…";
      ajax(`/api/startups/${encodeURIComponent(node.domain)}/reroll`, { method: "POST" })
        .then(resp => resp.json().catch(() => ({})).then(d => ({ resp, d })))
        .then(({ resp, d }) => {
          if (current !== node) return;
          if (resp.status === 202) { applyRun({ id: d.run_id, domain: node.domain, status: d.status }); poll(node.domain); }
          else if (resp.status === 409 && d.detail) { applyRun({ id: d.detail.run_id, domain: node.domain, status: d.detail.status }); poll(node.domain); }
          else { status.textContent = ""; btn.disabled = false; }
        })
        .catch(() => { status.textContent = ""; btn.disabled = false; });
    };

    const pagesShowPanel2 = showPanel;
    showPanel = function (node, ...rest) {
      pagesShowPanel2(node, ...rest);
      current = node;
      reset();
      if (!node || !node.domain) return;
      fetch(`/api/startups/${encodeURIComponent(node.domain)}/reroll/active`)
        .then(r => (r.ok ? r.json() : null))
        .then(d => {
          if (!d || current !== node) return;
          const r = (d.runs || [])[0];
          if (!r) return;
          applyRun(r);
          if (r.status === "pending" || r.status === "running" || r.status === "applying") poll(node.domain);
        })
        .catch(() => {});
    };
  })();
  </script>
"""
