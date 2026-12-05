"""Login, invite (signup) and password-reset pages."""
from web.templates.brand import FAVICON_LINKS, LOGO_CSS, LOGO_SVG
from web.templates.theme import FONT_FACE_CSS, FONT_PRELOADS, THEME_CSS




# Login and signup deliberately look different (2026-09-28): login is a bare,
# neutral form; signup is an amber-accented "invitation" card with labelled
# fields and a password confirmation -- so an invitee can't mistake one for
# the other. Same palette/font as the search page.
AUTH_PAGE_STYLE = THEME_CSS + FONT_FACE_CSS + LOGO_CSS + """
    *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background: var(--bg); color: var(--text);
      font-family: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      min-height: 100vh; display: flex; flex-direction: column;
      align-items: center; justify-content: center; padding: 40px 20px;
    }
    main { width: 100%; max-width: 380px; }
    /* The Kinn logo above the form (2026-10-10). Not a link: "/" bounces a logged-out visitor back here. */
    .brand { --logo-h: 34px; display: flex; justify-content: center; margin-bottom: 22px; }
    h1 { font-family: "Inter Tight", "Inter", sans-serif; font-size: 1.7rem; font-weight: 700; letter-spacing: -0.02em; color: var(--text); }
    .lede { color: var(--text-muted); font-size: 14px; line-height: 1.5; margin-top: 6px; margin-bottom: 24px; }
    form { display: flex; flex-direction: column; gap: 12px; }
    label { display: flex; flex-direction: column; gap: 6px; font-size: 13px; font-weight: 500; color: var(--text-2); }
    .hint { font-weight: 400; color: var(--text-faint); font-size: 12px; }
    input {
      width: 100%; padding: 13px 16px; font-size: 16px; font-family: inherit;
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
      color: var(--text); outline: none; transition: border-color 0.15s, box-shadow 0.15s;
    }
    input::placeholder { color: var(--text-faint); }
    input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(var(--accent-rgb), 0.15); }
    button {
      margin-top: 4px; padding: 14px; font-size: 15px; font-weight: 600; font-family: inherit;
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
      color: var(--text); cursor: pointer; transition: border-color 0.15s, background 0.15s, opacity 0.15s;
    }
    button:hover { border-color: var(--border-strong); background: var(--surface-2); }
    button:disabled { cursor: default; opacity: 0.6; }
    .error { color: var(--danger); font-size: 13px; min-height: 1.2em; }
    .foot { color: var(--text-faint); font-size: 13px; margin-top: 20px; }
    .foot a { color: var(--text-2); text-decoration: none; }
    .foot a:hover { color: var(--accent); }
    main.login { text-align: center; }
    main.login h1 { margin-bottom: 24px; }
    .foot-hint { color: var(--text-muted-2); font-size: 12px; line-height: 1.5; margin-top: 8px; }

    /* Invitation card (signup + invalid-invite pages) */
    .invite-card {
      max-width: 420px; background: var(--surface); border: 1px solid var(--border);
      border-top: 3px solid var(--accent); border-radius: 14px; padding: 28px 28px 24px;
    }
    .invite-card.dead { border-top-color: var(--border-strong); }
    .invite-card button { background: var(--accent); border-color: var(--accent); color: var(--surface); }
    .invite-card button:hover { background: var(--accent-600); border-color: var(--accent-600); }
    .invite-card .foot { border-top: 1px solid var(--surface-2); padding-top: 16px; }

    @media (max-width: 480px) {
      body { padding: 24px 16px; justify-content: flex-start; padding-top: 12vh; }
      h1 { font-size: 1.45rem; }
      .invite-card { padding: 22px 18px 20px; }
    }
"""

AUTH_PAGE_HEAD = f"""
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
{FONT_PRELOADS}
{FAVICON_LINKS}"""

# Shared submit handler: 422s from pydantic carry a list, not a string.
AUTH_FORM_JS = """
function submitAuthForm(url, payload, btn, idleLabel, busyLabel, errorEl) {
  errorEl.textContent = "";
  btn.disabled = true;
  btn.textContent = busyLabel;
  fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  })
    .then(async r => {
      const body = await r.json().catch(() => ({}));
      if (!r.ok) {
        const detail = Array.isArray(body.detail) ? "Vérifiez les champs du formulaire." : body.detail;
        throw new Error(detail || "Erreur inconnue");
      }
      return body;
    })
    .then(() => { window.location.href = "/"; })
    .catch(err => {
      btn.disabled = false;
      btn.textContent = idleLabel;
      errorEl.textContent = err.message;
    });
}
"""

LOGIN_HTML = f"""<!DOCTYPE html>
<html lang="fr">
<head>
{AUTH_PAGE_HEAD}
  <title>Connexion — Kinn</title>
  <style>{AUTH_PAGE_STYLE}</style>
</head>
<body>
  <main class="login">
    <div class="brand" role="img" aria-label="Kinn">{LOGO_SVG}</div>
    <h1>Connexion</h1>
    <form id="auth-form">
      <input id="email" type="email" placeholder="Email" autocomplete="username" required>
      <input id="password" type="password" placeholder="Mot de passe" autocomplete="current-password" required>
      <div class="error" id="error"></div>
      <button id="submit-btn" type="submit">Se connecter</button>
    </form>
    <p class="foot">Accès sur invitation uniquement</p>
    <p class="foot-hint">Mot de passe oublié ? Demandez un lien de réinitialisation à la personne qui vous a invité.</p>
  </main>
  <script>
{AUTH_FORM_JS}
document.getElementById("auth-form").addEventListener("submit", e => {{
  e.preventDefault();
  submitAuthForm("/api/login", {{
    email: document.getElementById("email").value,
    password: document.getElementById("password").value,
  }}, document.getElementById("submit-btn"), "Se connecter", "Connexion…", document.getElementById("error"));
}});
  </script>
</body>
</html>"""


SIGNUP_HTML = f"""<!DOCTYPE html>
<html lang="fr">
<head>
{AUTH_PAGE_HEAD}
  <title>Invitation — Kinn</title>
  <style>{AUTH_PAGE_STYLE}</style>
</head>
<body>
  <div class="brand" role="img" aria-label="Kinn">{LOGO_SVG}</div>
  <main class="invite-card">
    <h1>Rejoindre Kinn</h1>
    <p class="lede">Créez votre compte pour explorer les startups et leurs concurrents.</p>
    <form id="auth-form">
      <label>Email
        <input id="email" type="email" autocomplete="username" required>
      </label>
      <label>Mot de passe <span class="hint">8 caractères minimum</span>
        <input id="password" type="password" autocomplete="new-password" minlength="8" required>
      </label>
      <label>Confirmer le mot de passe
        <input id="password-confirm" type="password" autocomplete="new-password" minlength="8" required>
      </label>
      <div class="error" id="error"></div>
      <button id="submit-btn" type="submit">Créer mon compte</button>
    </form>
  </main>
  <script>
const INVITE_TOKEN = __INVITE_TOKEN_JSON__;
{AUTH_FORM_JS}
document.getElementById("auth-form").addEventListener("submit", e => {{
  e.preventDefault();
  const errorEl = document.getElementById("error");
  const password = document.getElementById("password").value;
  if (password !== document.getElementById("password-confirm").value) {{
    errorEl.textContent = "Les deux mots de passe ne correspondent pas.";
    return;
  }}
  submitAuthForm("/api/signup", {{
    email: document.getElementById("email").value,
    password: password,
    invite: INVITE_TOKEN,
  }}, document.getElementById("submit-btn"), "Créer mon compte", "Création…", errorEl);
}});
  </script>
</body>
</html>"""


INVALID_INVITE_HTML = f"""<!DOCTYPE html>
<html lang="fr">
<head>
{AUTH_PAGE_HEAD}
  <title>Invitation invalide — Kinn</title>
  <style>{AUTH_PAGE_STYLE}</style>
</head>
<body>
  <div class="brand" role="img" aria-label="Kinn">{LOGO_SVG}</div>
  <main class="invite-card dead">
    <h1>Lien invalide</h1>
    <p class="lede">Ce lien d'invitation a expiré, a déjà été utilisé ou a été révoqué. Demandez un nouveau lien à la personne qui vous l'a envoyé.</p>
    <p class="foot">Déjà un compte ? <a href="/login">Se connecter</a></p>
  </main>
</body>
</html>"""


RESET_HTML = f"""<!DOCTYPE html>
<html lang="fr">
<head>
{AUTH_PAGE_HEAD}
  <title>Nouveau mot de passe — Kinn</title>
  <style>{AUTH_PAGE_STYLE}</style>
</head>
<body>
  <div class="brand" role="img" aria-label="Kinn">{LOGO_SVG}</div>
  <main class="invite-card">
    <h1>Nouveau mot de passe</h1>
    <p class="lede">Pour le compte <b>__RESET_EMAIL__</b>.</p>
    <form id="auth-form">
      <label>Nouveau mot de passe <span class="hint">8 caractères minimum</span>
        <input id="password" type="password" autocomplete="new-password" minlength="8" required>
      </label>
      <label>Confirmer le mot de passe
        <input id="password-confirm" type="password" autocomplete="new-password" minlength="8" required>
      </label>
      <div class="error" id="error"></div>
      <button id="submit-btn" type="submit">Enregistrer</button>
    </form>
  </main>
  <script>
const RESET_TOKEN = __RESET_TOKEN_JSON__;
{AUTH_FORM_JS}
document.getElementById("auth-form").addEventListener("submit", e => {{
  e.preventDefault();
  const errorEl = document.getElementById("error");
  const password = document.getElementById("password").value;
  if (password !== document.getElementById("password-confirm").value) {{
    errorEl.textContent = "Les deux mots de passe ne correspondent pas.";
    return;
  }}
  submitAuthForm("/api/reset-password", {{ token: RESET_TOKEN, password: password }},
    document.getElementById("submit-btn"), "Enregistrer", "Enregistrement…", errorEl);
}});
  </script>
</body>
</html>"""


INVALID_RESET_HTML = f"""<!DOCTYPE html>
<html lang="fr">
<head>
{AUTH_PAGE_HEAD}
  <title>Lien invalide — Kinn</title>
  <style>{AUTH_PAGE_STYLE}</style>
</head>
<body>
  <div class="brand" role="img" aria-label="Kinn">{LOGO_SVG}</div>
  <main class="invite-card dead">
    <h1>Lien invalide</h1>
    <p class="lede">Ce lien a expiré, a déjà servi ou a été remplacé par un plus récent. Demandez-en un nouveau à la personne qui vous a invité.</p>
    <p class="foot"><a href="/login">Retour à la connexion</a></p>
  </main>
</body>
</html>"""
