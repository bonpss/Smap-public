"""The Kinn brand (2026-10-10): the wordmark logo shown top-left on every page, linking home, and the favicon tags.

One place for the logo markup so every header draws the same thing. The logo is INLINE SVG, not an <img>, so its
colours follow the theme tokens (web/templates/theme.py is the only place a colour literal may live):
  - the glyphs k, i, n, n use var(--text);
  - the two olive dots (the k's node and the i's dot) use var(--accent);
  - the k-node sits inside a halo ring that "cuts" the k's strokes around the node. The ring must be painted in
    whatever colour is BEHIND the logo, so it reads as empty space: var(--logo-halo, var(--bg)). A header sitting on
    --surface (review, admin dashboard) sets `--logo-halo: var(--surface)` on itself.
The static files in assets/brand/ (favicons, PNG exports) keep their own literal colours: they are images, not
templates, and the colour guard (test_theme_tokens.py) only scans the templates.

Geometry is the designer's export (assets/brand/kinn_wordmark_light.svg, viewBox below), coordinates rounded to one
decimal. The k-node position/size is in named constants on purpose: the owner may still nudge it -- change
K_NODE_* here (and re-export assets/brand/*.svg/png to match) and every page follows.
"""

# ── geometry (viewBox units) -- may be fine-tuned later (k-node position) ────────────────────────────────────────
VIEWBOX = "205 135 2118 905"
ASPECT = 2118 / 905                  # width / height of the viewBox
K_NODE_CX = 399.4                    # the k's node (olive dot on the k's junction)
K_NODE_CY = 704.0
K_NODE_R = 120
K_NODE_HALO_R = 154                  # the background-coloured ring around it (node radius + gap)
I_DOT_CX = 916.6                     # the i's dot (olive)
I_DOT_CY = 295
I_DOT_R = 120

# The glyphs k, i, n, n as one path.
GLYPHS_PATH = (
    "M291.4 1000Q280 1000 272.7 992.7Q265.4 985.5 265.4 974V288.7Q265.4 277.2 272.7 270Q280 262.7 291.4 262.7H393"
    ".2Q403.5 262.7 410.8 270Q418.1 277.2 418.1 288.7V639.7L578 477.7Q586.3 470.4 593.1 465.2Q599.8 460 614.3 460"
    "H731.7Q742.1 460 748.3 466.8Q754.5 473.5 754.5 482.8Q754.5 487 752.5 492.2Q750.4 497.4 745.2 500.5L544.8 702"
    "L771.2 960.5Q780.5 968.8 780.5 977.2Q780.5 986.5 773.8 993.2Q767 1000 757.7 1000H637.2Q621.6 1000 614.9 994."
    "8Q608.1 989.6 599.8 982.3L418.1 778.8V974Q418.1 985.5 410.8 992.7Q403.5 1000 393.2 1000ZM864.2 1000Q853.8 10"
    "00 846.5 992.7Q839.2 985.5 839.2 974V486Q839.2 474.5 846.5 467.3Q853.8 460 864.2 460H968Q979.4 460 986.7 467"
    ".3Q994 474.5 994 486V974Q994 985.5 986.7 992.7Q979.4 1000 968 1000ZM1133.7 1000Q1123.3 1000 1116 992.7Q1108."
    "8 985.5 1108.8 974V486Q1108.8 474.5 1116 467.3Q1123.3 460 1133.7 460H1235.5Q1246.9 460 1254.2 467.3Q1261.4 4"
    "74.5 1261.4 486V526.5Q1288.4 493.2 1331 471.4Q1373.6 449.6 1434.8 449.6Q1496.1 449.6 1542.3 477.1Q1588.5 504"
    ".7 1615 557.1Q1641.5 609.5 1641.5 684.3V974Q1641.5 985.5 1633.7 992.7Q1625.9 1000 1615.5 1000H1505.5Q1494 10"
    "00 1486.8 992.7Q1479.5 985.5 1479.5 974V690.5Q1479.5 635.5 1453 604.9Q1426.5 574.2 1375.7 574.2Q1326.8 574.2"
    " 1297.8 604.9Q1268.7 635.5 1268.7 690.5V974Q1268.7 985.5 1261.4 992.7Q1254.2 1000 1243.8 1000ZM1776 1000Q176"
    "5.7 1000 1758.4 992.7Q1751.1 985.5 1751.1 974V486Q1751.1 474.5 1758.4 467.3Q1765.7 460 1776 460H1877.8Q1889."
    "2 460 1896.5 467.3Q1903.8 474.5 1903.8 486V526.5Q1930.8 493.2 1973.3 471.4Q2015.9 449.6 2077.2 449.6Q2138.5 "
    "449.6 2184.7 477.1Q2230.9 504.7 2257.4 557.1Q2283.8 609.5 2283.8 684.3V974Q2283.8 985.5 2276.1 992.7Q2268.3 "
    "1000 2257.9 1000H2147.8Q2136.4 1000 2129.1 992.7Q2121.8 985.5 2121.8 974V690.5Q2121.8 635.5 2095.4 604.9Q206"
    "8.9 574.2 2018 574.2Q1969.2 574.2 1940.1 604.9Q1911 635.5 1911 690.5V974Q1911 985.5 1903.8 992.7Q1896.5 1000"
    " 1886.1 1000Z"
)


def logo_svg(extra_class=""):
    """The wordmark as inline SVG. Decorative (aria-hidden): the link or heading around it carries the name."""
    cls = ("kinn-logo-svg " + extra_class).strip()
    return (
        f'<svg class="{cls}" viewBox="{VIEWBOX}" aria-hidden="true" focusable="false">'
        f'<path style="fill:var(--text)" d="{GLYPHS_PATH}"/>'
        f'<circle cx="{K_NODE_CX}" cy="{K_NODE_CY}" r="{K_NODE_HALO_R}" style="fill:var(--logo-halo, var(--bg))"/>'
        f'<circle cx="{K_NODE_CX}" cy="{K_NODE_CY}" r="{K_NODE_R}" style="fill:var(--accent)"/>'
        f'<circle cx="{I_DOT_CX}" cy="{I_DOT_CY}" r="{I_DOT_R}" style="fill:var(--accent)"/>'
        "</svg>"
    )


LOGO_SVG = logo_svg()


def logo_link(element_id=None):
    """The logo as the "back to home" link every page has top-left. The startup page and the full graph keep
    id="back" on it (the startup tour points at #back)."""
    id_attr = f' id="{element_id}"' if element_id else ""
    return f'<a{id_attr} href="/" class="kinn-logo" aria-label="Kinn — accueil" title="Accueil">{LOGO_SVG}</a>'


LOGO_LINK = logo_link()

# Logo sizing: each page sets --logo-h on the element around the logo (default fits a 48px top bar), and --logo-shift
# (a translateY, no layout effect) so the logo's baseline lines up with the text beside it -- the dot of the i makes
# the box taller than the letters, so plain flex centring leaves the wordmark sitting low. Width follows
# the viewBox ratio. The visually-hidden helper gives a heading an accessible name without showing text.
LOGO_CSS = (
    "    .kinn-logo { display: inline-flex; align-items: center; flex-shrink: 0; line-height: 0;"
    " text-decoration: none; border-radius: 4px; }\n"
    "    .kinn-logo-svg { display: block; height: var(--logo-h, 22px);"
    f" width: calc(var(--logo-h, 22px) * {ASPECT:.4f}); overflow: visible;"
    f" transform: translateY(var(--logo-shift, 0px)); }}\n"
    "    a.kinn-logo { transition: opacity 0.15s; }\n"
    "    a.kinn-logo:hover { opacity: 0.75; }\n"
    "    a.kinn-logo:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }\n"
    "    .visually-hidden { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden;"
    " clip: rect(0 0 0 0); white-space: nowrap; border: 0; }\n"
)

# Favicon tags for every page <head>. /assets is a StaticFiles mount and allowlisted by the auth gate
# (web/middleware.py), so they also load on the login page.
# Safari ignores SVG favicons and asks for /favicon.ico (then shows a letter monogram when it gets the login
# redirect instead): the .ico (16/32/48/64, the k alone) is linked first and also served at the root, unauthenticated
# (web/routes/brand_files.py + the auth_gate allowlist). Bump FAVICON_VERSION when the icon changes so browsers
# drop their cached copy.
FAVICON_VERSION = "2"
FAVICON_LINKS = (
    f'  <link rel="icon" href="/favicon.ico?v={FAVICON_VERSION}" sizes="any">\n'
    f'  <link rel="icon" type="image/svg+xml" href="/assets/brand/kinn_icon_light.svg?v={FAVICON_VERSION}">\n'
    f'  <link rel="icon" type="image/png" sizes="32x32" href="/assets/brand/kinn_icon_light_32.png?v={FAVICON_VERSION}">\n'
    f'  <link rel="icon" type="image/png" sizes="16x16" href="/assets/brand/kinn_icon_light_16.png?v={FAVICON_VERSION}">\n'
    f'  <link rel="apple-touch-icon" sizes="180x180" href="/assets/brand/kinn_icon_light_180.png?v={FAVICON_VERSION}">\n'
)
