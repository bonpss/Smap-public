"""What several pages share: the colour palette (design tokens), the self-hosted fonts and the sector palette (JS).

Colours (2026-10-08): this module is the ONE place a colour value is written. Every served page (web/templates/*,
review.py, funding/panel.py) emits `THEME_CSS` -- a single `:root { --token: value }` block -- once at the top of
its first <style>, and its CSS reads `var(--token)`. Places CSS custom properties cannot reach use the Python
constants below instead, interpolated into the template:
  - JS values that end up in SVG presentation attributes (d3 `.attr("fill", ...)`), on a <canvas>, or that the
    code extends with an alpha suffix (`color + "26"`) -- those need a literal hex;
  - static SVG attributes (`<circle fill=...>`), for the same reason.
Alpha variants of a token use its RGB triplet: `rgba(var(--accent-rgb), 0.15)` (a hex var cannot be fed to rgba()).
test_theme_tokens.py fails the build when a colour literal shows up anywhere else.

Values are the light-cream theme's (commit 3e9741f). Near-duplicates were merged by Julien on 2026-10-09 (kept
#55524c, #4a4845, #111111, #2f8f5b, #d1a565); the old token names stay as aliases so call sites didn't move.
"""
from web.templates.sector_icons import SECTOR_ICONS_JS


def _rgb(hex_color):
    """'#81894d' -> '129, 137, 77' (for rgba(var(--x-rgb), alpha))."""
    h = hex_color.lstrip("#")
    return ", ".join(str(int(h[i:i + 2], 16)) for i in (0, 2, 4))


# ── neutrals (Parchment / Ivory) ─────────────────────────────────────────────
BG = "#f5f4ed"                # page background (auth, home, invites); top bar + side panel on the graphs
SURFACE = "#faf9f5"           # cards, inputs, drawers; page background of graph/admin/review; text halo on nodes
SURFACE_2 = "#ece7da"         # hover fill, secondary buttons, bar tracks, logo placeholders
BORDER = "#e8e6dc"            # hairlines and card borders (also a hover fill)
BORDER_STRONG = "#ddd8ca"     # hovered borders
BORDER_ACTIVE = "#4a4845"     # active queue tab / scope pill outline (merged with ICON_DIM, 2026-10-09)
TEXT = "#111111"              # primary text; dark favicon backdrop; centre node (merged with ON_SECTOR, 2026-10-09)
TEXT_2 = "#3d3d3a"            # secondary strong text (labels, table cells, link hover)
TEXT_MUTED = "#55524c"        # muted text (ledes, descriptions, header links); graph links (one muted grey, 2026-10-09)
TEXT_MUTED_2 = TEXT_MUTED          # muted notes on admin/auth (generated-at, empty notes, foot hint)
TEXT_SUBTLE = "#55524c"       # logout link, news time / "more" line
TEXT_FAINT = "#87867f"        # faint text (hints, placeholders, h2 of review, panel close)
ON_SECTOR = TEXT              # legacy token; dynamic sector fills use sectorOnColor()
WHITE = "#ffffff"             # light favicon backdrop
GRAPH_LINK = "#aaaaaa"        # full-graph links (canvas strokeStyle)

# ── brand accent (olive) ─────────────────────────────────────────────────────
ACCENT = "#81894d"            # accent-500: focus rings, primary buttons, active states
ACCENT_600 = "#6d743e"        # primary button hover
ACCENT_700 = "#585e31"        # "(racheté par …)" note, acquired marker on the graph
ACCENT_A20 = "#81894d33"      # home counter: the "+N cette semaine" pill
ACQUIRED_MARK_ARROW = "#1b1206"  # arrow inside the acquired marker

# ── status ───────────────────────────────────────────────────────────────────
DANGER = "#a9424a"            # errors, delete, failed-ingestion dot
SHUTDOWN_MARK = DANGER         # X inside the activity-stopped marker
DANGER_BG = "#f3e3e3"         # delete button hover
SUCCESS = "#2f8f5b"           # done badge, "Levée" news, used invite, ok bars (one green, 2026-10-09)
SUCCESS_BG = "#e3f3e6"        # "C'est elle" hover (review)
SUCCESS_TEXT = "#2f6b3f"      # "C'est elle" label (review)
SUCCESS_2 = SUCCESS                   # funding panel "in the map" mark
INFO = "#3a6ea5"              # links, processing / unseen badge, partnership news, cost bars
WARNING = "#f2c94c"           # queued badge
WARNING_2 = "#d1a565"         # completeness bar over 30 %
WARNING_TEXT = "#816337"      # review warnings, funding flags: the ochre darkened to 4.6:1 on cream, readable as text (2026-10-09)
WARNING_BG = "#f1e9db"        # funding flag pill

# ── shadows / scrims (only ever used as rgba triplets) ───────────────────────
SHADOW = "#000000"
SCRIM = "#050506"             # tour backdrop

# Funding avatar: hue computed per company in JS (pfHue), saturation + lightness here.
AVATAR_BG_SL = "45% 22%"
AVATAR_FG_SL = "70% 72%"

# ── investor pages (Julien, 2026-10-10 — final, approved) ───────────────────
# --accent (olive) stays the app's general chrome colour everywhere it already is. Two new accents for the
# investor pages: --investor (mahogany, L=0.32 step hue 0.036/sat 0.471) marks the "investisseur" side --
# badges/pills, deal-round tags, the investor logo placeholder background on /investor/{slug}. --company
# (blue-grey "brume") marks the "entreprise" side -- the portfolio column's cards/badges on the same page.
# Scale convention: *-100 is a light tint background, the bare name is the mid/primary tone (text, icons,
# borders), *-600/*-700 are darker, used as text ON the *-100 tint (same role --accent-600/700 play already).
INVESTOR = "#693426"          # mid tone: investor badges/pills, logo placeholder bg text, accents
INVESTOR_100 = "#cc8470"      # light tint background behind an investor badge/pill
INVESTOR_700 = "#2d1610"      # dark variant: text on the --investor-100 tint, investor logo placeholder bg
COMPANY = "#5a7f8c"           # mid tone ("brume" 500): portfolio card accents on an investor page
COMPANY_100 = "#e7ecee"       # light tint background behind a sector badge on the portfolio column
COMPANY_300 = "#a9c0c9"       # lighter border/accent variant
COMPANY_600 = "#456570"       # darker text-on-tint variant
COMPANY_700 = "#324b53"       # darkest variant

# ── business angel (Julien, 2026-10-17 — admin/investors redesign) ───────────────────────────────────
# --angel (bordeaux) is the accent reserved for business-angel rows: the type selector button, backlog
# initials, form chrome. Same scale convention as --investor above.
ANGEL = "#8b1a4a"             # mid bordeaux: angel type button, backlog initial bg, form accent
ANGEL_100 = "#e8b4ca"         # light tint background behind an angel badge/pill
ANGEL_700 = "#4a0e28"         # dark variant: text on the --angel-100 tint

# Sector palette (approved by Julien 2026-12-10, replaces the 2026-10-06 30-colour palette): one colour per
# family, every sector of a family shares it; the sector itself is told apart by its Lucide icon
# (sector_icons.py) and its name. Used from JS only, see SECTOR_COLORS_JS. taxonomy_v3's "Uncategorized" keeps
# DEFAULT_SECTOR.
SECTOR_FAMILIES = {
    "Sécurité & risque": ("#944a46", ["Cybersecurity", "InsurTech", "LegalTech"]),
    "Business & finance": ("#a38043", ["FinTech", "Sales Tech", "Marketing Tech", "HRTech", "PropTech", "GovTech"]),
    "Énergie & climat": ("#69854a", ["CleanTech", "Energy", "AgriTech"]),
    "Santé & science": ("#508e7e", ["HealthTech", "Life Sciences"]),
    "Tech & IA": ("#3a6f92", ["AI & Machine Learning", "Enterprise Software", "Developer Tools & Infrastructure",
                              "Quantum Computing"]),
    "Hardware & spatial": ("#4f5276", ["Robotics", "Hardware", "SpaceTech", "Aerospace & Defense", "Mobility",
                                       "Telecom & Connectivity"]),
    "Consumer & média": ("#a96988", ["E-commerce & Retail", "Consumer Tech", "MediaTech", "Gaming", "EdTech",
                                     "FoodTech"]),
}
DEFAULT_SECTOR = "#777777"

# ── shared font stacks (Hallmark audit, consolidate the repeated literal) ───
FONT_BODY = '-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif'
FONT_DISPLAY = '"Inter Tight", "Inter", sans-serif'

# CSS custom property -> value, in :root order.
TOKENS = {
    "--bg": BG,
    "--surface": SURFACE,
    "--surface-2": SURFACE_2,
    "--border": BORDER,
    "--border-strong": BORDER_STRONG,
    "--border-active": BORDER_ACTIVE,
    "--text": TEXT,
    "--text-2": TEXT_2,
    "--text-muted": TEXT_MUTED,
    "--text-muted-2": TEXT_MUTED_2,
    "--text-subtle": TEXT_SUBTLE,
    "--text-faint": TEXT_FAINT,
    "--on-sector": ON_SECTOR,
    "--accent": ACCENT,
    "--accent-600": ACCENT_600,
    "--accent-700": ACCENT_700,
    "--accent-a20": ACCENT_A20,
    "--danger": DANGER,
    "--danger-bg": DANGER_BG,
    "--success": SUCCESS,
    "--success-bg": SUCCESS_BG,
    "--success-text": SUCCESS_TEXT,
    "--success-2": SUCCESS_2,
    "--info": INFO,
    "--warning": WARNING,
    "--warning-2": WARNING_2,
    "--warning-text": WARNING_TEXT,
    "--warning-bg": WARNING_BG,
    # investor pages (2026-10-10)
    "--investor": INVESTOR,
    "--investor-100": INVESTOR_100,
    "--investor-700": INVESTOR_700,
    "--company": COMPANY,
    "--company-100": COMPANY_100,
    "--company-300": COMPANY_300,
    "--company-600": COMPANY_600,
    "--company-700": COMPANY_700,
    # business angel (2026-10-17)
    "--angel": ANGEL,
    "--angel-100": ANGEL_100,
    "--angel-700": ANGEL_700,
    # rgb triplets, for rgba(var(--x-rgb), alpha)
    "--accent-rgb": _rgb(ACCENT),
    "--text-rgb": _rgb(TEXT),
    "--surface-rgb": _rgb(SURFACE),
    "--success-rgb": _rgb(SUCCESS),
    "--danger-rgb": _rgb(DANGER),
    "--shadow-rgb": _rgb(SHADOW),
    "--scrim-rgb": _rgb(SCRIM),
    "--investor-rgb": _rgb(INVESTOR),
    "--company-rgb": _rgb(COMPANY),
    "--angel-rgb": _rgb(ANGEL),
    # funding avatar: hsl(<hue> var(--avatar-bg-sl))
    "--avatar-bg-sl": AVATAR_BG_SL,
    "--avatar-fg-sl": AVATAR_FG_SL,
    # shared font stacks
    "--font-body": FONT_BODY,
    "--font-display": FONT_DISPLAY,
}

# Site-wide button feedback (Julien, 2026-12-09): colours ease, a press shrinks the button a little. `scale`, not
# `transform`, so a button that is already positioned with a transform (#sheet-reopen) keeps it. A page rule that
# sets its own `transition` on a button wins (more specific); its press then just snaps, which is fine.
MOTION_CSS = """    @media (prefers-reduced-motion: no-preference) {
      button, .nav-icon-btn, .panel-icon-link {
        transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease, scale 0.12s ease;
      }
      button:not(:disabled):active, .nav-icon-btn:active, .panel-icon-link:active { scale: 0.97; }
    }
"""

# The one :root block, followed by the shared motion rules. Inserted once at the top of each page's first <style>
# (never in a fragment such as TOUR_CSS or funding.panel.PANEL_CSS, which ride inside a page that already has it).
THEME_CSS = "    :root {\n" + "".join(f"      {k}: {v};\n" for k, v in TOKENS.items()) + "    }\n" + MOTION_CSS


# ── dark theme: the owner's edit mode (Julien, 2026-10-09, mockup option A) ──────────────────────────────────────
# Every token redefined, in the same order. Only the owner in edit mode ever gets it: web/edit_mode.py appends
# EDIT_THEME_CSS right after THEME_CSS and puts class="edit-mode" on <html> server-side, so the page paints dark
# from the first frame. `html.edit-mode` outranks `:root` (one more type selector), so the block below wins
# without !important. The mockup fixed bg..text-faint, accent*, info, danger*, success; the rest is derived:
#   - text-muted-2 / text-subtle / border-active: the muted grey, as their light values alias it;
#   - on-sector stays near-black: the sector colours are not themed, so the text on them must not be either;
#   - success-bg / warning-bg: the hue at ~18% lightness, a pill or hover tint behind light text;
#   - success-text / warning-text: lightened until they read >= 4.5:1 on the dark surfaces;
#   - warning / warning-2: unchanged (a badge text and a bar fill that are already light);
#   - avatar: the per-company hue a little lighter on both ends so the disc stands off the darker panel.
DARK_TOKENS = {
    "--bg": "#1c1c19",
    "--surface": "#232320",
    "--surface-2": "#2e2e29",
    "--border": "#3a3934",
    "--border-strong": "#4a4943",
    "--border-active": "#b3b0a5",
    "--text": "#f1efe7",
    "--text-2": "#d9d6cc",
    "--text-muted": "#b3b0a5",
    "--text-muted-2": "#b3b0a5",
    "--text-subtle": "#b3b0a5",
    "--text-faint": "#8b887e",
    "--on-sector": TEXT,
    "--accent": "#a9b06f",
    "--accent-600": "#bcc383",
    "--accent-700": "#c4ca8e",
    "--accent-a20": "#a9b06f33",
    "--danger": "#e0858c",
    "--danger-bg": "#3a2628",
    "--success": "#5fbf88",
    "--success-bg": "#1f3327",
    "--success-text": "#7fd3a1",
    "--success-2": "#5fbf88",
    "--info": "#82aedc",
    "--warning": WARNING,
    "--warning-2": WARNING_2,
    "--warning-text": "#dcb878",
    "--warning-bg": "#3a3122",
    # investor pages: lightened for contrast on dark surfaces (same move as --accent/--success above);
    # the *-100 tint becomes a dark background (mirrors --success-bg/--danger-bg's darkened-not-lightened
    # tint), and the darkest light-mode step becomes the lightest, so it still reads as "text on the tint".
    "--investor": "#b0705c",
    "--investor-100": "#3a2019",
    "--investor-700": "#e3b2a0",
    "--company": "#8fb0bc",
    "--company-100": "#1f2d31",
    "--company-300": "#5a7f8c",
    "--company-600": "#bcd3da",
    "--company-700": "#e7ecee",
    # business angel: same lightening pattern as --investor above
    "--angel": "#c06080",
    "--angel-100": "#3a1220",
    "--angel-700": "#f0c4d6",
}
DARK_TOKENS.update({
    "--accent-rgb": _rgb(DARK_TOKENS["--accent"]),
    "--text-rgb": _rgb(DARK_TOKENS["--text"]),
    "--surface-rgb": _rgb(DARK_TOKENS["--surface"]),
    "--success-rgb": _rgb(DARK_TOKENS["--success"]),
    "--danger-rgb": _rgb(DARK_TOKENS["--danger"]),
    "--shadow-rgb": _rgb(SHADOW),
    "--scrim-rgb": _rgb(SCRIM),
    "--investor-rgb": _rgb(DARK_TOKENS["--investor"]),
    "--company-rgb": _rgb(DARK_TOKENS["--company"]),
    "--angel-rgb": _rgb(DARK_TOKENS["--angel"]),
    "--avatar-bg-sl": "45% 26%",
    "--avatar-fg-sl": "70% 76%",
    # shared font stacks: unchanged between themes
    "--font-body": FONT_BODY,
    "--font-display": FONT_DISPLAY,
})
DARK_GRAPH_LINK = "#a7a49a"   # full-graph links on the dark canvas (drawn at 15-60 % alpha)

EDIT_THEME_CSS = ("    html.edit-mode {\n      color-scheme: dark;\n"
                  + "".join(f"      {k}: {v};\n" for k, v in DARK_TOKENS.items()) + "    }\n")


# ── colours that JS / SVG attributes need as literals ─────────────────────────────────────────────────────────────
# d3 `.attr("fill", ...)`, canvas strokeStyle, inline styles built in JS: var() cannot reach them, so the templates
# interpolate one of these placeholders instead, and web/edit_mode.render() swaps it for the light value (every
# member, the owner outside edit mode -- the page is then byte-for-byte what it was before placeholders existed) or
# the dark one (the owner in edit mode). Names are chosen so none is a substring of another.
JS_TEXT = "__SMAP_JS_TEXT__"
JS_TEXT_MUTED = "__SMAP_JS_TEXT_MUTED__"
JS_SURFACE = "__SMAP_JS_SURFACE__"
JS_GRAPH_LINK = "__SMAP_JS_GRAPH_LINK__"
JS_ACCENT = "__SMAP_JS_ACCENT__"
JS_ACCENT_700 = "__SMAP_JS_ACCENT_700__"
JS_INFO = "__SMAP_JS_INFO__"
JS_SUCCESS = "__SMAP_JS_SUCCESS__"

# A sector colour used as TEXT on its own 15 % tint (home cards' badges and initials, the panel's logo initial) can
# read below 3:1. In both themes it is mixed towards var(--text), keeping the sector hue while reaching 4.5:1.
# Two contexts:
#   - inside a JS template literal / HTML attribute:  color:{SECTOR_TEXT_OPEN}${c}{SECTOR_TEXT_CLOSE}
#   - in a JS expression:                              el.style.color = {SECTOR_TEXT_OPEN_JS}c{SECTOR_TEXT_CLOSE_JS}
SECTOR_TEXT_OPEN = "__SMAP_JS_SECTOR_TEXT_OPEN__"
SECTOR_TEXT_CLOSE = "__SMAP_JS_SECTOR_TEXT_CLOSE__"
SECTOR_TEXT_OPEN_JS = "__SMAP_JS_SECTOR_EXPR_OPEN__"
SECTOR_TEXT_CLOSE_JS = "__SMAP_JS_SECTOR_EXPR_CLOSE__"
SECTOR_TEXT_MIX = "55%"   # share of the sector colour; the rest is var(--text)
# The icon or initial on a graph node (d3 `.style("color", ...)`, a whole JS VALUE, quotes included). It sits on the
# node's sector colour, so sectorOnColor() chooses its accessible foreground. The startup page's centre node has
# a themed text-colour circle and therefore keeps the themed surface colour as its initial.
JS_NODE_INITIAL_FILL = "__SMAP_JS_NODE_INITIAL_FILL__"

JS_COLOURS_LIGHT = {
    JS_TEXT: TEXT, JS_TEXT_MUTED: TEXT_MUTED, JS_SURFACE: SURFACE, JS_GRAPH_LINK: GRAPH_LINK,
    JS_ACCENT: ACCENT, JS_ACCENT_700: ACCENT_700, JS_INFO: INFO, JS_SUCCESS: SUCCESS,
    SECTOR_TEXT_OPEN: "color-mix(in srgb, ", SECTOR_TEXT_CLOSE: f" {SECTOR_TEXT_MIX}, var(--text))",
    SECTOR_TEXT_OPEN_JS: '"color-mix(in srgb, " + ', SECTOR_TEXT_CLOSE_JS: f' + " {SECTOR_TEXT_MIX}, var(--text))"',
    JS_NODE_INITIAL_FILL: f'd => d._isCenter ? "{SURFACE}" : sectorOnColor(sectorColor(d.sectors))',
}
JS_COLOURS_DARK = {
    JS_TEXT: DARK_TOKENS["--text"], JS_TEXT_MUTED: DARK_TOKENS["--text-muted"], JS_SURFACE: DARK_TOKENS["--surface"],
    JS_GRAPH_LINK: DARK_GRAPH_LINK, JS_ACCENT: DARK_TOKENS["--accent"], JS_ACCENT_700: DARK_TOKENS["--accent-700"],
    JS_INFO: DARK_TOKENS["--info"], JS_SUCCESS: DARK_TOKENS["--success"],
    SECTOR_TEXT_OPEN: "color-mix(in srgb, ", SECTOR_TEXT_CLOSE: f" {SECTOR_TEXT_MIX}, var(--text))",
    SECTOR_TEXT_OPEN_JS: '"color-mix(in srgb, " + ', SECTOR_TEXT_CLOSE_JS: f' + " {SECTOR_TEXT_MIX}, var(--text))"',
    JS_NODE_INITIAL_FILL: f'd => d._isCenter ? "{DARK_TOKENS["--surface"]}" : sectorOnColor(sectorColor(d.sectors))',
}


def resolve_js_colours(html: str, dark: bool = False) -> str:
    """Swap the JS_* placeholders for the light (default) or the dark palette's literal values."""
    for placeholder, value in (JS_COLOURS_DARK if dark else JS_COLOURS_LIGHT).items():
        html = html.replace(placeholder, value)
    return html


SECTOR_COLORS_JS = """
// Backdrop behind a favicon (compspro.favicon_bg, favicon_tone.py): dark for
// light artwork on transparency (a white logo), white for everything else --
// including not-yet-analysed favicons.
const FAVICON_DARK_BG = \"""" + TEXT + """";
function faviconBg(item) {
  return item && item.favicon_bg === "dark" ? FAVICON_DARK_BG : \"""" + WHITE + """";
}

// 7 family colours (Julien, 2026-12-10), generated from theme.SECTOR_FAMILIES.
const SECTOR_COLORS = {
""" + "\n".join(f'  "{s}": "{color}",' for color, sectors in SECTOR_FAMILIES.values() for s in sectors) + """
};
const DEFAULT_COLOR = \"""" + DEFAULT_SECTOR + """";
function sectorColor(sectors) {
  return SECTOR_COLORS[(sectors || [])[0]] || DEFAULT_COLOR;
}
function sectorLuminance(color) {
  const channels = [1, 3, 5].map(i => parseInt(color.slice(i, i + 2), 16) / 255)
    .map(channel => channel <= 0.04045 ? channel / 12.92 : Math.pow((channel + 0.055) / 1.055, 2.4));
  return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
}
function sectorOnColor(color) {
  const background = sectorLuminance(color);
  const darkColor = FAVICON_DARK_BG;
  const lightColor = faviconBg(null);
  const dark = sectorLuminance(darkColor);
  const light = sectorLuminance(lightColor);
  const darkContrast = (Math.max(background, dark) + 0.05) / (Math.min(background, dark) + 0.05);
  const lightContrast = (Math.max(background, light) + 0.05) / (Math.min(background, light) + 0.05);
  if (Math.max(darkContrast, lightContrast) < 4.5) return "#000000";
  return darkContrast >= lightContrast ? darkColor : lightColor;
}
// "AI" tag (compspro.tags, v3 classifier): the company uses AI -- or builds
// hardware for it -- without being an AI & ML company. Outlined, so it never
// reads as one more sector.
function aiBadge(tags) {
  return (tags || []).includes("AI")
    ? `<span class="badge" title="Utilise l'IA dans son produit" style="background:transparent; color:""" + JS_TEXT + """; border:1px solid """ + JS_TEXT + """88">AI</span>`
    : "";
}
""" + SECTOR_ICONS_JS


# Self-hosted Inter / Inter Tight (2026-10-05, SIL OFL). Every page used to pull both
# families from fonts.googleapis.com with a plain <link rel="stylesheet">, which is
# render-blocking: nothing painted until a DNS lookup, a TLS handshake and that stylesheet
# had come back from a third-party host, and only THEN did the font files start downloading
# from a second one (fonts.gstatic.com) -- two serial round-trips to two strangers in front
# of the first pixel. Served from /assets instead: same origin, connection already open,
# and the two subsets every page needs are preloaded in parallel with the HTML.
#
# assets/fonts/ holds the woff2 subsets Google serves (latin and latin-ext, which together
# cover French plus the accented characters startup names come with); the @font-face blocks
# are Google's own CSS with the URLs pointed locally, which is why several weights name the
# same file -- those are variable fonts, and keeping the declarations as issued avoids
# asserting a weight range we have not verified. Only the latin files are preloaded:
# latin-ext is fetched on demand by unicode-range, as it was before.
FONT_PRELOADS = (
    '  <link rel="preload" href="/assets/fonts/inter-latin.woff2" as="font" type="font/woff2" crossorigin>\n'
    '  <link rel="preload" href="/assets/fonts/inter-tight-latin.woff2" as="font" type="font/woff2" crossorigin>'
)

FONT_FACE_CSS = """
    @font-face {
      font-family: 'Inter'; font-style: normal; font-weight: 400; font-display: swap;
      src: url(/assets/fonts/inter-latin-ext.woff2) format('woff2');
      unicode-range: U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, U+0308, U+0329, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, U+2C60-2C7F, U+A720-A7FF;
    }
    @font-face {
      font-family: 'Inter'; font-style: normal; font-weight: 400; font-display: swap;
      src: url(/assets/fonts/inter-latin.woff2) format('woff2');
      unicode-range: U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD;
    }
    @font-face {
      font-family: 'Inter'; font-style: normal; font-weight: 500; font-display: swap;
      src: url(/assets/fonts/inter-latin-ext.woff2) format('woff2');
      unicode-range: U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, U+0308, U+0329, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, U+2C60-2C7F, U+A720-A7FF;
    }
    @font-face {
      font-family: 'Inter'; font-style: normal; font-weight: 500; font-display: swap;
      src: url(/assets/fonts/inter-latin.woff2) format('woff2');
      unicode-range: U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD;
    }
    @font-face {
      font-family: 'Inter'; font-style: normal; font-weight: 600; font-display: swap;
      src: url(/assets/fonts/inter-latin-ext.woff2) format('woff2');
      unicode-range: U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, U+0308, U+0329, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, U+2C60-2C7F, U+A720-A7FF;
    }
    @font-face {
      font-family: 'Inter'; font-style: normal; font-weight: 600; font-display: swap;
      src: url(/assets/fonts/inter-latin.woff2) format('woff2');
      unicode-range: U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD;
    }
    @font-face {
      font-family: 'Inter'; font-style: normal; font-weight: 700; font-display: swap;
      src: url(/assets/fonts/inter-latin-ext.woff2) format('woff2');
      unicode-range: U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, U+0308, U+0329, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, U+2C60-2C7F, U+A720-A7FF;
    }
    @font-face {
      font-family: 'Inter'; font-style: normal; font-weight: 700; font-display: swap;
      src: url(/assets/fonts/inter-latin.woff2) format('woff2');
      unicode-range: U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD;
    }
    @font-face {
      font-family: 'Inter Tight'; font-style: normal; font-weight: 600; font-display: swap;
      src: url(/assets/fonts/inter-tight-latin-ext.woff2) format('woff2');
      unicode-range: U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, U+0308, U+0329, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, U+2C60-2C7F, U+A720-A7FF;
    }
    @font-face {
      font-family: 'Inter Tight'; font-style: normal; font-weight: 600; font-display: swap;
      src: url(/assets/fonts/inter-tight-latin.woff2) format('woff2');
      unicode-range: U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD;
    }
    @font-face {
      font-family: 'Inter Tight'; font-style: normal; font-weight: 700; font-display: swap;
      src: url(/assets/fonts/inter-tight-latin-ext.woff2) format('woff2');
      unicode-range: U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, U+0308, U+0329, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, U+2C60-2C7F, U+A720-A7FF;
    }
    @font-face {
      font-family: 'Inter Tight'; font-style: normal; font-weight: 700; font-display: swap;
      src: url(/assets/fonts/inter-tight-latin.woff2) format('woff2');
      unicode-range: U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD;
    }
"""
