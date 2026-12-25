"""Find an investor's own logo on its homepage: the image (or inline <svg>) of the header's link back home.

No LLM. A VC homepage is full of portfolio logos, so only the header / home link is searched, never the page body.
Used by investors.enrich_investor (new funds) and by `python -m investor_logo` (backfill of enriched funds).
A logo uploaded by hand (investors.set_logo) is never overwritten.
"""
import io
import re
from urllib.parse import urljoin, urlparse

# Startup fiches show the logo at 18 px high instead of the fund's name: only a wordmark stays legible there.
# A bare symbol or a stacked block (Orange's square, Framework's "F", Lavrock's bird over its name) keeps the name.
MIN_ASPECT = 1.6
MIN_RASTER_HEIGHT = 20
_PAGE_MAX_BYTES = 3_000_000

_SKIP_WORDS = {"capital", "ventures", "venture", "partners", "the", "fund", "funds", "and", "vc", "invest"}
_LIGHT_VARIANT = re.compile(r"white|light|blanc|negati|inverse|reverse", re.I)
_HOME_HREF = re.compile(r"""\shref=["']\s*(?:/|\./|/(?:index\.html?|home|en|fr)/?|https?://[^"'/]+/?(?:en|fr)?/?)\s*["']""", re.I)


_SOCIAL_LINK = re.compile(r"""<a\b[^>]*(?:href=["'][^"']*(?:linkedin|twitter|x\.com|facebook|instagram|youtube|medium|github|substack|crunchbase)\.|class=["'][^"']*social)[^>]*>.*?</a>""", re.I | re.S)


def _first(rx: str, s: str) -> str | None:
    m = re.search(rx, s, re.I | re.S)
    return m.group(0) if m else None


def _attr(tag: str, name: str) -> str | None:
    m = re.search(r"""\s%s\s*=\s*(["'])(.*?)\1""" % re.escape(name), tag, re.I | re.S)
    return m.group(2).strip() if m else None


def _src(tag: str) -> str | None:
    """Lazy-loaded logos keep the real file in data-src/srcset and a 1px data: placeholder in src."""
    for name in ("data-src", "data-lazy-src", "src"):
        v = _attr(tag, name)
        if v and not v.startswith("data:"):
            return v
    srcset = _attr(tag, "srcset") or _attr(tag, "data-srcset")
    return srcset.split(",")[0].split()[0] if srcset else None


def _tokens(name: str, base_url: str) -> set[str]:
    host = (urlparse(base_url).hostname or "").removeprefix("www.")
    words = {w for w in re.findall(r"[a-z0-9]+", name.lower()) if len(w) > 2 and w not in _SKIP_WORDS}
    return words | ({host.split(".")[0]} if host else set())


def _home_links(scope: str, base_url: str) -> list[str]:
    host = (urlparse(base_url).hostname or "").removeprefix("www.")
    out = []
    for m in re.finditer(r"<a\b[^>]*>.*?</a>", scope, re.I | re.S):
        open_tag = m.group(0)[:m.group(0).find(">") + 1]
        href = _attr(open_tag, "href") or ""
        own_root = urlparse(urljoin(base_url, href)).hostname or ""
        if _HOME_HREF.search(open_tag) and (href.startswith(("/", ".")) or own_root.removeprefix("www.") == host) \
                or re.search(r"logo|brand", open_tag, re.I):
            out.append(m.group(0))
    return out


def find_logo(html: str, base_url: str, name: str) -> dict | None:
    """-> {"kind": "img", "url": absolute URL} | {"kind": "svg", "content": bytes} | None."""
    html = _SOCIAL_LINK.sub("", html)  # header social icons (LinkedIn...) are not the fund's logo
    header = _first(r"<header\b.*?</header>", html) or _first(r"<nav\b.*?</nav>", html)
    # shortcut: no <header>/<nav> -> the top of the page; a site with its logo further down is missed.
    scopes = [*_home_links(header or html[:40000], base_url), header or ""]
    tokens = _tokens(name, base_url)
    for scope in scopes:
        imgs = [t for t in re.findall(r"<img\b[^>]*>", scope, re.I) if _src(t)]
        named = [t for t in imgs if "logo" in t.lower() or any(k in t.lower() for k in tokens)]
        pick = named or (imgs if scope is not header and len(imgs) == 1 else [])
        if pick:
            dark_first = sorted(pick, key=lambda t: bool(_LIGHT_VARIANT.search(_src(t) or "")))
            return {"kind": "img", "url": urljoin(base_url, _src(dark_first[0]))}
        svg = _first(r"<svg\b.*?</svg>", scope) if scope is not header or re.search(r"logo", scope[:2000], re.I) else None
        # shortcut: a Lottie-animated header logo (translate3d) renders blank in an <img>; skipped, not rendered.
        if svg and len(svg) > 200 and "translate3d" not in svg[:600]:   # under 200 chars an inline svg is a burger/arrow icon, not a wordmark
            if "xmlns=" not in svg[:300]:
                svg = svg.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"', 1)
            return {"kind": "svg", "content": svg.encode()}
    return None


def normalize_svg(content: bytes) -> bytes:
    """Make an inline logo stand alone. It often gets its colour from the page's CSS (root fill="none", shapes with no fill): alone in
    an <img> it would render invisible. Give the unfilled shapes black; shapes with their own fill keep it."""
    text = content.decode("utf-8", "ignore")
    root = _first(r"<svg\b[^>]*>", text) or ""
    # HTML is case-insensitive, a standalone SVG is not: an inline "viewbox" is ignored in an <img> (logo cropped).
    fixed = re.sub(r"\sviewbox=", " viewBox=", re.sub(r"\spreserveaspectratio=", " preserveAspectRatio=", root))
    text, root = text.replace(root, fixed, 1), fixed
    if re.search(r"""\sfill=["']none["']""", root):
        text = text.replace(root, re.sub(r"""\sfill=["']none["']""", ' fill="#000"', root, count=1), 1)
    return text.encode()


def _rgb(colour: str) -> tuple[float, float, float] | None:
    c = colour.lower()
    if c == "white":
        return 1.0, 1.0, 1.0
    m = re.fullmatch(r"#([0-9a-f]{3}|[0-9a-f]{6})", c)
    if m:
        h = m.group(1)
        h = "".join(ch * 2 for ch in h) if len(h) == 3 else h
        return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    m = re.fullmatch(r"rgba?\((\d+),\s*(\d+),\s*(\d+).*\)", c)
    return tuple(int(v) / 255 for v in m.groups()) if m else None


def is_light_svg(content: bytes) -> bool:
    """Made for a dark header: a near-white fill and no dark one (white wordmark, often with a coloured mark)
    would vanish on a white fiche, so the logo gets a dark backdrop. The root <svg> tag is ignored: its fill is
    only the default normalize_svg sets."""
    text = content.decode("utf-8", "ignore")
    text = text.replace(_first(r"<svg\b[^>]*>", text) or "", "", 1)
    text = re.sub(r"<(clipPath|mask)\b.*?</\1>", "", text, flags=re.I | re.S)   # geometry, never painted
    colours = [_rgb(c) for c in re.findall(
        r"""(?:fill|stroke|stop-color)\s*[:=]\s*["']?\s*(#[0-9a-f]{3,6}\b|white\b|rgba?\([^)]*\))""", text, re.I)]
    colours = [c for c in colours if c]
    white = any(min(c) > 0.85 for c in colours)
    dark = any(0.2126 * r + 0.7152 * g + 0.0722 * b < 0.25 for r, g, b in colours)
    return white and not dark


def aspect(content: bytes, ext: str) -> float | None:
    """Width / height of the artwork: the SVG viewBox (else width/height), a raster's opaque bounding box."""
    if ext == "svg":
        root = _first(r"<svg\b[^>]*>", content.decode("utf-8", "ignore")) or ""
        box = _attr(root, "viewBox") or _attr(root, "viewbox")
        try:
            if box:
                _x, _y, w, h = (float(v) for v in re.split(r"[\s,]+", box.strip()))
            else:
                w, h = (float(re.match(r"[\d.]+", _attr(root, k) or "").group(0)) for k in ("width", "height"))
            return w / h if h else None
        except (ValueError, AttributeError):
            return None
    try:
        from PIL import Image
        image = Image.open(io.BytesIO(content))
        image.load()
    except Exception:
        return None
    box = image.convert("RGBA").getchannel("A").getbbox() or (0, 0, *image.size)
    w, h = box[2] - box[0], box[3] - box[1]
    return w / h if h >= MIN_RASTER_HEIGHT else None


def backdrop(content: bytes, ext: str) -> str | None:
    """"dark" when the artwork is light (made for a dark header) and needs a dark backdrop on a white fiche."""
    if ext == "svg":
        return "dark" if is_light_svg(content) else None
    import favicon_tone
    return "dark" if favicon_tone.background_for_image(content) == "dark" else None


def detect(website: str, name: str) -> dict | None:
    """Homepage -> {"content", "ext", "bg"} for a legible wordmark, else None. Light fetch only.
    shortcut: no Playwright render -- JS-only sites (about 4 % more logos on the 100-fund board) are missed."""
    import main
    headers = {"User-Agent": main._FULL_BROWSER_UA}
    try:
        page, _ct, final_url = main._safe_httpx_download(website, max_bytes=_PAGE_MAX_BYTES, timeout=15, headers=headers)
    except Exception:
        return None
    cand = find_logo(page.decode("utf-8", "ignore"), final_url, name)
    if cand is None:
        return None
    if cand["kind"] == "svg":
        content, ext = normalize_svg(cand["content"]), "svg"
        if not main._is_safe_svg(content):
            return None
    else:
        try:
            content, ct, _ = main._safe_httpx_download(cand["url"], timeout=15, headers=headers)
        except Exception:
            return None
        ext = main._classify_downloaded_image(content, ct)
        if not ext or ext == "ico" or len(content) <= 100:
            return None
        if ext == "svg":
            content = normalize_svg(content)
    ratio = aspect(content, ext)
    if ratio is None or ratio < MIN_ASPECT:
        return None
    return {"content": content, "ext": ext, "bg": backdrop(content, ext)}


def _backfill(apply: bool, limit: int | None, workers: int) -> None:
    """Enriched funds with a website and no logo. Dry-run: detection only, writes nothing (no R2, no DB)."""
    from concurrent.futures import ThreadPoolExecutor
    import investors
    from storage import _client, select_all
    db = _client()
    rows = select_all(lambda: db.table("investors").select("id, name, slug, website, type, logo_url")
                      .not_.is_("enriched_at", "null").not_.is_("website", "null").is_("logo_url", "null"), ("id",))
    rows = [r for r in rows if r.get("slug") and r.get("type") != "angel"][:limit]
    print(f"[investor_logo] {len(rows)} funds to scan ({'APPLY' if apply else 'dry-run'})", flush=True)
    found = written = 0
    with ThreadPoolExecutor(workers) as pool:
        for row, logo in zip(rows, pool.map(lambda r: detect(r["website"], r["name"]), rows)):
            if logo is None:
                continue
            found += 1
            line = f"{row['id']}\t{row['slug']}\t{logo['ext']}\t{logo['bg'] or ''}"
            if apply:
                url = investors.save_logo_file(row["slug"], logo["content"], logo["ext"])
                # is_(logo_url, null): a logo uploaded by hand meanwhile wins
                done = db.table("investors").update({"logo_url": url, "logo_bg": logo["bg"]}) \
                    .eq("id", row["id"]).is_("logo_url", "null").execute().data
                written += bool(done)
                line += "\twritten" if done else "\tskipped (logo set meanwhile)"
            print(line, flush=True)
    print(f"[investor_logo] done: scanned={len(rows)} found={found} written={written}", flush=True)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Backfill investor logos from their homepage header (no LLM).")
    ap.add_argument("--apply", action="store_true", help="upload to R2 and write investors.logo_url (default: dry-run)")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    if args.limit is not None and args.limit < 1 or not 1 <= args.workers <= 16:
        ap.error("--limit >= 1, 1 <= --workers <= 16")
    _backfill(args.apply, args.limit, args.workers)
