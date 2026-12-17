# Fonts

Inter and Inter Tight, the two families every page uses, served from this app instead of
from `fonts.googleapis.com` (2026-10-05). The Google stylesheet is render-blocking: nothing
painted until a DNS lookup, a TLS handshake and that CSS had come back from a third party,
and only then did these files start downloading from a second host.

The files are the `latin` and `latin-ext` woff2 subsets Google itself serves — fetched from
`fonts.gstatic.com` via the `css2?family=Inter:wght@400;500;600;700&family=Inter+Tight:wght@600;700`
stylesheet, with its `@font-face` blocks copied into `FONT_FACE_CSS` in `graph_app.py` and
their URLs pointed here. `latin` covers French (and is preloaded); `latin-ext` is fetched
on demand by `unicode-range`, for the accents foreign startup names come with.

To refresh them, re-fetch that stylesheet (with a browser User-Agent, or Google serves ttf),
download the `latin`/`latin-ext` URLs of both families over these names, and update
`FONT_FACE_CSS` to match — several weights naming one file is expected, they are variable
fonts.

Both families are licensed under the SIL Open Font License 1.1: https://openfontlicense.org
