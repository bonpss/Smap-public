"""Pick the backdrop a favicon needs to stay visible on Smap's dark UI
(migration 024, compspro.favicon_bg).

A dark favicon on a transparent background vanishes on the dark pages, and a
white one vanishes on a white backdrop -- so no single backdrop works for
every favicon. This looks at the image once (at ingestion) and records which backdrop it needs:

  "dark"  -- light artwork on transparency (e.g. a white logo): dark backdrop
  "light" -- everything else, including opaque images that bring their own
             background: white backdrop

Returns None when the image can't be analysed (SVG, unreadable file, Pillow
missing); the pages treat None as "light", the previous behaviour.
"""

import io

import httpx

# Mean luminance (0-1, alpha-weighted) of the visible pixels above which the
# artwork counts as light. A white logo sits near 1.0; black near 0.
LIGHT_ARTWORK_THRESHOLD = 0.78

# An image this opaque brings its own background, so the backdrop barely shows.
OPAQUE_FRACTION = 0.95


def background_for_image(content: bytes) -> str | None:
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        image = Image.open(io.BytesIO(content))
        image.load()
    except Exception:
        return None

    image = image.convert("RGBA")
    image.thumbnail((64, 64))
    pixels = list(image.getdata())
    visible = [p for p in pixels if p[3] > 32]
    if not visible:
        return None
    if len(visible) >= OPAQUE_FRACTION * len(pixels):
        return "light"

    weight = sum(a for _, _, _, a in visible)
    luminance = sum((0.2126 * r + 0.7152 * g + 0.0722 * b) * a for r, g, b, a in visible) / (255 * weight)
    return "dark" if luminance > LIGHT_ARTWORK_THRESHOLD else "light"


def background_for_url(url: str | None) -> str | None:
    """Same as background_for_image, for a saved favicon (an R2 URL, or a
    /assets/... path under LOGO_STORAGE=local). Never raises."""
    if not url:
        return None
    try:
        if url.startswith("/"):
            with open(url.lstrip("/"), "rb") as f:
                content = f.read()
        else:
            response = httpx.get(url, timeout=10, follow_redirects=True)
            response.raise_for_status()
            content = response.content
    except Exception:
        return None
    return background_for_image(content)
