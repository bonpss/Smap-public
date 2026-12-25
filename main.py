import sys
import os
import hashlib
import re
import json
import asyncio
import threading
from urllib.parse import urlparse, urljoin
from html import unescape as _html_unescape
from playwright.async_api import async_playwright
import boto3
from botocore.exceptions import ClientError
import html2text
import httpx
import trafilatura
from extractor import extract, IdentityUnverified, OWNER_ARTICLE_INPUT, _SHARED_HOSTS
from storage import save_startup, normalize_domain, INTERACTIVE_REQUEST, CURRENT_API_CALL_CONTEXT, _client as _db_client, owner_linked_news_items, \
    waiting_news_candidate
from competitor import compare_links, save_links
import favicon_tone
import net_security
import acquired_site
import linkup_fetch
from dataclasses import dataclass
from typing import Callable
from net_security import UnsafeURLError


class RedirectLimitURLError(UnsafeURLError):
    """A safe redirect chain exceeded the bounded fetch hop budget."""


LOGO_EXTENSIONS = ("svg", "png", "jpg", "jpeg", "webp", "ico")

# Favicons/logos live in Cloudflare R2 by default (assets/logos/ is
# gitignored, so a locally-saved file never reaches the VPS -- this is what
# broke flaticon_url/logo_url for anything ingested outside the VPS). Set
# LOGO_STORAGE=local to write to local disk instead, for offline debugging
# only; production/VPS ingestion must never set this.
LOGO_STORAGE = os.environ.get("LOGO_STORAGE", "r2")

# Path-traversal defense-in-depth for the one place a file path is built out
# of app-controlled-but-externally-derived data (slugify(normalize_domain(url))):
# normalize_domain() shouldn't ever produce a slash/dot-dot, but this is
# checked explicitly at the point the filename is actually constructed
# rather than trusted implicitly from an upstream guarantee two functions
# away. Only lowercase alnum, dot, underscore, hyphen -- deliberately
# stricter than what a domain could theoretically contain, since this only
# ever needs to match slugify()'s own output.
_SAFE_ASSET_SLUG_RE = re.compile(r"^[a-z0-9._-]+$")


def _validate_asset_slug(slug: str) -> None:
    if not slug or ".." in slug or not _SAFE_ASSET_SLUG_RE.match(slug):
        raise ValueError(f"Unsafe asset filename slug: {slug!r}")


_ENRICHMENT_ERROR_LIMIT = 240
_ERROR_URL_RE = re.compile(r"(?i)\b(?:https?|ftp)://[^\s'\"<>]+")
_ERROR_SECRET_RE = re.compile(
    r"(?i)(?:['\"]?authorization['\"]?(?:\s+header)?\s*[:=]\s*['\"]?(?:bearer\s+)?[^'\"}\),\s]+)"
    r"|\bauthorization(?:\s+header)?\s+bearer\s+\S+"
    r"|['\"]?bearer['\"]?\s*[:=]\s*['\"]?[^'\"}\]),\s]+"
    r"|(?:['\"]?(?:api[_ -]?key|token|password|secret|cookie)['\"]?\s*[:=]\s*['\"]?[^'\"}\),\s]+)"
)

_AUTHORIZATION_KEY_RE = re.compile(r"(?i)['\"]?authorization['\"]?(?:\s+header)?\s*[:=]")


def _redact_authorization_values(message: str) -> str:
    """Replace each Authorization value wholesale, including nested map values."""
    def value_end(start: int) -> int:
        while start < len(message) and message[start].isspace():
            start += 1
        if start >= len(message):
            return start
        if message[start] in "'\"":
            quote = message[start]
            start += 1
            while start < len(message):
                if message[start] == "\\":
                    start += 2
                elif message[start] == quote:
                    return start + 1
                else:
                    start += 1
            return start
        if message[start] in "[{":
            stack = [message[start]]
            start += 1
            quote = None
            while start < len(message) and stack:
                char = message[start]
                if quote:
                    if char == "\\":
                        start += 2
                        continue
                    if char == quote:
                        quote = None
                elif char in "'\"":
                    quote = char
                elif char in "[{":
                    stack.append(char)
                elif char in "]}" and ((char == "]" and stack[-1] == "[") or
                                        (char == "}" and stack[-1] == "{")):
                    stack.pop()
                start += 1
            return start
        while start < len(message) and message[start] not in ",;)}]\n":
            start += 1
        return start

    redacted = []
    cursor = 0
    for match in _AUTHORIZATION_KEY_RE.finditer(message):
        if match.start() < cursor:
            continue
        end = value_end(match.end())
        value_start = match.end()
        while value_start < end and message[value_start].isspace():
            value_start += 1
        redacted.append(message[cursor:value_start])
        redacted.append("[redacted-secret]")
        cursor = end
    redacted.append(message[cursor:])
    return "".join(redacted)


def _safe_enrichment_error(error: Exception) -> str:
    """Keep provider diagnostics useful without serializing credentials or long URLs."""
    message = _redact_authorization_values(str(error))
    message = _ERROR_URL_RE.sub("[redacted-url]", message)
    message = _ERROR_SECRET_RE.sub("[redacted-secret]", message)
    message = " ".join(message.split())
    return f"{type(error).__name__}: {message}"[:_ENRICHMENT_ERROR_LIMIT]

# One asyncio.Lock per normalized domain, serializing concurrent ingest() calls for
# the same company so they can't interleave their check-then-write DB sequences
# (storage.save_startup, storage.save_relationships/competitor.compare). Does NOT
# serialize two different companies racing on a shared competitor relationship --
# scoped to same-domain only, a DB-level constraint would be needed for the rest.
# setdefault() on a plain dict with no `await` in between is atomic on the
# single-threaded event loop, so no extra guard lock is needed here (unlike
# competitor.py's _mistral_lock, which guards against races from worker *threads*).
# Grows by one entry per distinct domain ever ingested, never evicted -- accepted
# tradeoff for a solo tool's data volumes.
_domain_locks: dict[str, asyncio.Lock] = {}


def slugify(name: str) -> str:
    return name.lower().replace(" ", "_").replace("/", "_")


# Desktop-Chrome identity used only by _fetch_light's first two httpx attempts.
# Playwright keeps its installed Chromium's native UA: pinning Chrome/124 there
# caused some servers to close the connection with ERR_HTTP2_PROTOCOL_ERROR.
_FULL_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


def _attr(tag: str, name: str) -> str | None:
    """Extract an attribute's value from a single HTML tag string, e.g.
    _attr('<a href="x">', 'href') -> 'x'. Shared by every regex-based HTML
    scraper below so the attribute-value pattern lives in one place.

    The negative lookbehind requires a word/hyphen/colon boundary before the
    attribute name -- without it, _attr(tag, "src") would match inside
    "data-src=" too (a real risk now that _fetch_light scans raw, un-rendered
    HTML, where lazy-load attributes like data-src/data-original are common
    and haven't yet been swapped into the real src the way they are after a
    Playwright render), and _attr(tag, "href") would match inside a namespaced
    "xlink:href=" (e.g. an inline SVG sprite link) and return that instead of
    None.
    """
    match = re.search(rf'(?<![\w:-]){name}\s*=\s*["\']([^"\']*)["\']', tag, re.I)
    return match.group(1) if match else None


# Any LinkedIn organisation page referenced in the raw HTML: in an <a href>, but also inside inline JS/JSON
# (Next.js/Framer payloads escape slashes as "\/"), JSON-LD sameAs, or a data-* attribute. /showcase/ and /school/
# count too (a product line or a university spin-off links those instead of /company/).
_LINKEDIN_ORG_RE = re.compile(
    r"(?:[a-z]{2,3}\.|www\.)?linkedin\.com\\?/(company|showcase|school)\\?/([A-Za-z0-9%_.\-]+)", re.I)
# Template placeholders and share widgets that look like a company slug but name nobody.
_LINKEDIN_JUNK_SLUGS = frozenset({"linkedin", "company", "companies", "share", "sharing", "your-company",
                                  "yourcompany", "example", "username", "undefined", "null"})
# A slug found only in scripts/JSON (no <a href>) can be a partner's, investor's or customer's page, so it is
# kept only when it resembles the startup's own domain or name.
_LINKEDIN_LOOSE_MIN_SCORE = 0.6
_DOMAIN_AFFIXES = re.compile(r"^(get|try|use|join|hello|meet|with|go)|(hq|app|labs?|inc|ai|io|official)$")


def _linkedin_norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _linkedin_slug_score(slug: str, base_url: str, name: str | None = None) -> float:
    """How much a LinkedIn slug looks like the startup's own page, 0..1: 1 when one contains the other
    (wearerunwise ~ runwise, bluecore-energy-hq ~ bluecore), else difflib's ratio. Compared against the
    domain's main label with and without marketing affixes (getchip -> chip) and against the name."""
    from difflib import SequenceMatcher
    s = _linkedin_norm(slug)
    if not s or s.isdigit():
        return 0.0
    host = (urlparse(base_url).hostname or "").lower()
    labels = [l for l in host.split(".") if l not in ("www", "")]
    label = labels[0] if len(labels) > 1 else (labels[0] if labels else "")
    targets = {_linkedin_norm(label), _linkedin_norm(_DOMAIN_AFFIXES.sub("", label)), _linkedin_norm(name or "")}
    best = 0.0
    for t in targets:
        if len(t) < 3:
            continue
        if t in s or (len(s) >= 4 and s in t):
            return 1.0
        best = max(best, SequenceMatcher(None, s, t).ratio())
    return best


def _linkedin_url_from_html(html: str, base_url: str, name: str | None = None) -> str | None:
    """The startup's own LinkedIn page referenced in its raw HTML, as https://www.linkedin.com/<kind>/<slug>
    (locale subdomain, trailing /posts/, /jobs/, query string etc. dropped).

    Candidates linked from an <a href> are trusted as before; when there are several (an old name, a parent
    group, a numeric id next to the slug), the one closest to the domain/name wins, ties to the first in page
    order. Candidates seen only elsewhere in the HTML (inline JS, JSON-LD, data attributes -- JS-rendered
    footers) are used only when they resemble the domain/name.

    Used for both scrape paths so extractor.py never has to find this in the
    markdown text -- it's deterministic, so there's no reason to spend Step 1
    prompt tokens asking the LLM to search for it (see extractor.py's
    linkedin_url parameter).
    """
    anchored: list[str] = []
    for tag in re.findall(r"<a[^>]+>", html, re.I):
        href = _attr(tag, "href")
        if href and "linkedin.com/" in href.lower():
            for kind, slug in _LINKEDIN_ORG_RE.findall(urljoin(base_url, _html_unescape(href))):
                url = _linkedin_candidate(kind, slug)
                if url and url not in anchored:
                    anchored.append(url)
    loose: list[str] = []
    for kind, slug in _LINKEDIN_ORG_RE.findall(html):
        url = _linkedin_candidate(kind, slug)
        if url and url not in anchored and url not in loose:
            loose.append(url)

    def score(url: str) -> float:
        return _linkedin_slug_score(url.rsplit("/", 1)[1], base_url, name)

    if anchored:
        return max(anchored, key=lambda u: (score(u), -anchored.index(u)))
    loose = [u for u in loose if score(u) >= _LINKEDIN_LOOSE_MIN_SCORE]
    if loose:
        return max(loose, key=lambda u: (score(u), -loose.index(u)))
    return None


def _linkedin_candidate(kind: str, slug: str) -> str | None:
    slug = slug.strip(".-_")
    if "%" in slug:
        from urllib.parse import unquote
        slug = unquote(slug)
        if not re.fullmatch(r"[\w.\-]+", slug):
            return None
    if not slug or slug.lower() in _LINKEDIN_JUNK_SLUGS or len(slug) > 100:
        return None
    return f"https://www.linkedin.com/{kind.lower()}/{slug}"


def _page_title_from_html(html: str) -> str | None:
    """Extract the page's <title> text (e.g. "Anemo Labs - Digitizing Smell").

    Minimalist landing pages (Framer/Webflow templates especially) often never
    spell out the company name anywhere in the visible body copy -- it only
    lives in the browser tab title and in the logo image, which is unreadable
    text. Without this, extractor.py's Step 1 has no textual signal at all for
    `name` and correctly returns null (confirmed on anemolabs.com: good body
    text, but zero occurrences of "Anemo Labs"). Prepended to the scraped text
    in both scrape paths so the LLM gets the same hint regardless of which one
    ran.
    """
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    if not m:
        return None
    title = _html_unescape(m.group(1)).strip()
    return title or None


def _og_site_name_from_html(html: str) -> str | None:
    """Extract the official Open Graph site name, regardless of meta attribute order."""
    for tag in re.findall(r"<meta\b[^>]*>", html, re.I):
        prop = _attr(tag, "property") or _attr(tag, "name")
        if prop and prop.strip().casefold() == "og:site_name":
            value = _attr(tag, "content")
            if value:
                value = _html_unescape(value).strip()
                if value:
                    return value
    return None


def _with_page_metadata(text: str, html: str) -> str:
    """Prepend deterministic title/site metadata shared by every scrape parser."""
    metadata = []
    title = _page_title_from_html(html)
    if title:
        metadata.append(f"PAGE TITLE: {title}")
    site_name = _og_site_name_from_html(html)
    if site_name:
        metadata.append(f"PAGE OG SITE NAME: {site_name}")
    return "\n\n".join([*metadata, text]) if metadata else text


def _favicon_url_from_html(html: str, base_url: str) -> str | None:
    """Find the favicon URL declared in the page's <link rel> tags.

    Prefers apple-touch-icon (usually larger) over plain icons.
    """
    candidates = []
    for tag in re.findall(r"<link[^>]+>", html, re.I):
        rel, href = _attr(tag, "rel"), _attr(tag, "href")
        if rel and href and "icon" in rel.lower():
            candidates.append((rel.lower(), href))
    if not candidates:
        return None
    for rel, href in candidates:
        if "apple-touch-icon" in rel:
            return urljoin(base_url, href)
    return urljoin(base_url, candidates[0][1])


def _logo_candidates_from_html(html: str, base_url: str) -> list[dict]:
    """Collect likely logo URLs from raw HTML, in priority order.

    Returns a small list of {url, hint} dicts for the LLM to choose from —
    <img> tags mentioning "logo", then icon links, then og:image.
    """
    candidates: list[dict] = []
    seen: set[str] = set()

    def add(url: str, hint: str) -> None:
        full = urljoin(base_url, url)
        # http(s) only: fetch_and_save_real_logo can't download anything else,
        # and an inline data: URI can be huge -- staplit.com's 59k-char base64
        # <img> logo (2026-09-28) made Step 1 copy it into logo_url token by
        # token, past the 120s timeout on every retry, freezing the queue.
        if urlparse(full).scheme not in ("http", "https"):
            return
        if full not in seen:
            seen.add(full)
            candidates.append({"url": full, "hint": hint})

    img_count = 0
    for tag in re.findall(r"<img[^>]+>", html, re.I):
        if img_count >= 5 or not re.search(r"logo", tag, re.I):
            continue
        src, alt = _attr(tag, "src"), _attr(tag, "alt")
        if src:
            add(src, f"img alt='{alt or ''}'")
            img_count += 1

    for tag in re.findall(r"<link[^>]+>", html, re.I):
        rel, href = _attr(tag, "rel"), _attr(tag, "href")
        if rel and href and "icon" in rel.lower():
            add(href, rel.lower())

    for tag in re.findall(r"<meta[^>]+og:image[^>]+>", html, re.I):
        content = _attr(tag, "content")
        if content:
            add(content, "og:image")

    return candidates[:8]


# Max redirect hops the safe-download helpers below will follow before
# giving up -- generous enough for a normal www-canonicalization/HTTPS-upgrade
# chain, but bounded so a malicious/misconfigured site can't wedge this in an
# infinite-redirect loop.
_MAX_REDIRECTS = 5

# Hard cap on any single favicon/logo download, enforced while streaming (not
# after the fact on a fully-buffered response) -- a malicious or
# misconfigured server can otherwise serve an arbitrarily large body at a
# URL that passed every other check, exhausting memory/disk for what's
# ultimately discarded as "too big to be a favicon" anyway.
_MAX_ASSET_BYTES = 512 * 1024  # 512 KiB

# Only these response Content-Types are ever trusted for a saved asset --
# the remote URL's own path/extension is NEVER consulted (a malicious site
# fully controls that string). image/gif is deliberately excluded even
# though browsers render it -- it's not in this project's LOGO_EXTENSIONS
# allowlist and animated GIFs have their own historical parser bugs.
_CONTENT_TYPE_TO_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/x-icon": "ico",
    "image/vnd.microsoft.icon": "ico",
    "image/svg+xml": "svg",
}

# Reverse of _CONTENT_TYPE_TO_EXT -- used to set the Content-Type an R2
# upload is served back with, since R2/S3 doesn't infer it from the key.
_EXT_TO_CONTENT_TYPE = {ext: mime for mime, ext in _CONTENT_TYPE_TO_EXT.items()}

# Regex byte-patterns that make a downloaded SVG unsafe to save/serve, even
# behind this project's /assets nosniff+sandboxed-CSP headers (defense in
# depth, not a substitute for those headers): inline scripts, on*= event
# handlers, <foreignObject> (can embed arbitrary HTML/JS inside an SVG),
# javascript: URIs, external DTD/entity declarations (XXE), any http(s)/
# protocol-relative href or xlink:href (a self-contained favicon never needs
# one -- only local #fragment references do), and @import (external
# stylesheet loading). Deliberately broad/allowlist-flavored: a legitimate
# favicon SVG is simple, self-contained vector art, so refusing anything
# that even looks like it might reach outside the file is the safe default,
# not an overreach.
_SVG_DANGEROUS_PATTERNS = (
    re.compile(rb"<\s*script", re.I),
    re.compile(rb"\bon[a-zA-Z]+\s*=", re.I),
    re.compile(rb"<\s*foreignObject", re.I),
    re.compile(rb"javascript\s*:", re.I),
    re.compile(rb"<!ENTITY", re.I),
    re.compile(rb"<!DOCTYPE[^>]*(SYSTEM|PUBLIC)", re.I),
    re.compile(rb"\bhref\s*=\s*[\"']\s*(https?:)?//", re.I),  # matches xlink:href too (word boundary after ':')
    re.compile(rb"@import", re.I),
)


def _is_safe_svg(content: bytes) -> bool:
    """True if `content` looks like a real, self-contained SVG document with
    none of _SVG_DANGEROUS_PATTERNS present. Not a full XML parse (this
    project has no XML dependency and a regex scan is sufficient for an
    allowlist-style "refuse anything suspicious" check) -- just requires an
    <svg ...> tag to appear near the start of the document, matching how a
    real favicon SVG looks (optionally preceded by an XML declaration/
    comments/whitespace), and none of the dangerous patterns anywhere.
    """
    head = content[:512].lstrip()
    if b"<svg" not in head[:256] and not head.startswith((b"<?xml", b"<!--")):
        return False
    if b"<svg" not in content:
        return False
    return not any(p.search(content) for p in _SVG_DANGEROUS_PATTERNS)


def _magic_bytes_match(ext: str, content: bytes) -> bool:
    if ext == "png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == "jpg":
        return content.startswith(b"\xff\xd8\xff")
    if ext == "webp":
        return content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    if ext == "ico":
        return content[:4] == b"\x00\x00\x01\x00"
    if ext == "svg":
        return _is_safe_svg(content)
    return False


def _classify_downloaded_image(content: bytes, content_type_header: str | None) -> str | None:
    """Returns a trusted extension (png/jpg/webp/ico/svg) for `content`, or
    None if it can't be trusted enough to save. Two independent signals must
    both agree: the response's own Content-Type header says what kind of
    file this claims to be (never the remote URL's path, which the old
    version of this code trusted and which a malicious/compromised site
    fully controls), AND the actual bytes' magic number -- or, for SVG, the
    strict content scan above -- confirm it. Either one alone isn't enough:
    a header with no matching bytes is a lie, and bytes with no recognized
    Content-Type are simply not saved as anything (this app never needs to
    guess a file's type from its content alone).
    """
    if not content_type_header:
        return None
    mime = content_type_header.split(";", 1)[0].strip().lower()
    ext = _CONTENT_TYPE_TO_EXT.get(mime)
    if ext is None:
        return None
    if not _magic_bytes_match(ext, content):
        return None
    return ext


def _safe_httpx_download(url: str, max_bytes: int = _MAX_ASSET_BYTES, **kwargs) -> tuple[bytes, str | None, str]:
    """Download `url`'s body for saving as a favicon/logo asset: per-hop SSRF
    re-validation (same as the old _safe_httpx_get, now removed since this
    replaced its only callers) plus a streaming size cap that aborts the
    download the moment it exceeds `max_bytes`, instead of buffering the
    full response via response.content the way httpx normally would.

    Returns (content, content_type_header, final_url) -- final_url is the
    post-redirect URL (needed by fetch_and_save_favicon to resolve a
    relative favicon href against the page's actual location, same as the
    old code used response.url for). content_type_header is returned raw;
    callers must run it through _classify_downloaded_image before trusting
    it for anything.

    Raises net_security.UnsafeURLError (unsafe/redirected-to-unsafe URL, or
    too many redirects), ValueError (body exceeds max_bytes), or
    httpx.HTTPStatusError (non-2xx final response) -- every caller already
    wraps this in a blanket `except Exception: pass`, matching the existing
    "logo/favicon not found" failure mode for any of these.
    """
    current = url
    with httpx.Client() as client:
        for _ in range(_MAX_REDIRECTS + 1):
            net_security.assert_safe_url(current)
            with client.stream("GET", current, follow_redirects=False, **kwargs) as resp:
                location = resp.headers.get("location") if resp.is_redirect else None
                if location:
                    current = urljoin(str(resp.url), location)
                    continue
                resp.raise_for_status()
                content_type = resp.headers.get("content-type")
                content = bytearray()
                for chunk in resp.iter_bytes():
                    content.extend(chunk)
                    if len(content) > max_bytes:
                        raise ValueError(f"Response for {url!r} exceeds the {max_bytes}-byte limit.")
                return bytes(content), content_type, str(resp.url)
    raise UnsafeURLError(f"Too many redirects for {url!r}.")


_r2 = None
_r2_lock = threading.Lock()


def _r2_client():
    """Lazily create and cache a single R2 (S3-compatible) client. Same
    lazy-init-with-lock pattern as storage.py::_client() for the Supabase
    client -- one place this is constructed, imported everywhere, instead of
    inlined per caller.
    """
    global _r2
    if _r2 is None:
        with _r2_lock:
            if _r2 is None:
                _r2 = boto3.client(
                    "s3",
                    endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
                    aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
                    aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
                    region_name="auto",
                )
    return _r2


def _r2_object_exists(key: str) -> bool:
    try:
        _r2_client().head_object(Bucket=os.environ["R2_BUCKET_NAME"], Key=key)
        return True
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey"):
            return False
        raise


def _r2_upload(key: str, content: bytes, content_type: str | None) -> str:
    extra = {"ContentType": content_type} if content_type else {}
    _r2_client().put_object(Bucket=os.environ["R2_BUCKET_NAME"], Key=key, Body=content, **extra)
    return f"{os.environ['R2_PUBLIC_URL']}/{key}"


def _save_asset(slug: str, suffix: str, content: bytes, ext: str) -> str:
    """Persist a validated favicon/logo image under slug{suffix}.ext and
    return its servable URL. Writes to R2 by default; LOGO_STORAGE=local
    writes to local disk instead (offline debugging only -- see
    fetch_and_save_favicon's docstring for why R2 is the default).
    """
    if LOGO_STORAGE == "local":
        os.makedirs("assets/logos", exist_ok=True)
        path = f"assets/logos/{slug}{suffix}.{ext}"
        with open(path, "wb") as f:
            f.write(content)
        return f"/{path}"
    key = f"logos/{slug}{suffix}.{ext}"
    return _r2_upload(key, content, _EXT_TO_CONTENT_TYPE.get(ext))


def _existing_asset_url(slug: str, suffix: str = "") -> str | None:
    """Return the URL of an already-saved favicon/logo for slug{suffix}, if
    one exists -- checking each of LOGO_EXTENSIONS in turn, against R2 (or
    local disk under LOGO_STORAGE=local). Centralizes the "don't re-fetch if
    we already have it" check that main.ingest() and reprocess_list.process()
    each used to implement inline against os.path.exists(), so both callers
    share one implementation instead of drifting.
    """
    if LOGO_STORAGE == "local":
        for ext in LOGO_EXTENSIONS:
            path = f"assets/logos/{slug}{suffix}.{ext}"
            if os.path.exists(path):
                return f"/{path}"
        return None
    for ext in LOGO_EXTENSIONS:
        key = f"logos/{slug}{suffix}.{ext}"
        if _r2_object_exists(key):
            return f"{os.environ['R2_PUBLIC_URL']}/{key}"
    return None


def _download_icon(icon_url: str, **kwargs) -> tuple[bytes, str] | None:
    """Download one candidate favicon if it is a real image: SSRF-safe streaming download,
    Content-Type + magic-bytes check, and the >68-byte floor (an empty/1x1 answer).
    Any failure (unsafe URL, non-2xx -- which is how Google and DuckDuckGo answer an unknown
    domain, with their default globe as a 404 body --, too big, not an image) -> None, so
    the caller moves on to the next source."""
    try:
        content, content_type, _final_url = _safe_httpx_download(icon_url, **kwargs)
        ext = _classify_downloaded_image(content, content_type)
        if ext and len(content) > 68:
            return content, ext
    except Exception:
        pass
    return None


def _try_icon(slug: str, icon_url: str, branch: str, **kwargs) -> str | None:
    """_download_icon, then save it under slug -> its URL, else None."""
    icon = _download_icon(icon_url, **kwargs)
    if not icon:
        return None
    try:
        saved = _save_asset(slug, "", *icon)
    except Exception:
        return None
    print(f"[favicon] {branch}: {icon_url}")
    return saved


def _site_declared_icon(website: str) -> tuple[str, dict] | None:
    """(icon URL declared in the site's own HTML, headers that got the page), else None. A WAF that refuses
    our Chrome UA (403/429) may serve the page to an honest client (_HONEST_UA, see _fetch_light)."""
    try:
        page_headers = {"User-Agent": _FULL_BROWSER_UA}
        try:
            page_content, page_content_type, page_final_url = _safe_httpx_download(
                website, timeout=10, headers=page_headers
            )
        except httpx.HTTPStatusError as refused:
            if refused.response is None or refused.response.status_code not in (403, 429):
                raise
            page_headers = _LIGHT_HEADERS_HONEST
            page_content, page_content_type, page_final_url = _safe_httpx_download(
                website, timeout=10, headers=page_headers
            )
        page_mime = (page_content_type or "").split(";", 1)[0].strip().lower()
        if page_mime in ("text/html", "application/xhtml+xml"):
            icon_url = _favicon_url_from_html(page_content.decode("utf-8", errors="replace"), page_final_url)
            if icon_url:
                return icon_url, page_headers
    except Exception:
        pass
    return None


def fetch_and_save_favicon(domain: str, website: str) -> str | None:
    """Download the site favicon — used for graph circles (flaticon_url).

    Sources, first success wins:
      1. Google's favicon service (128px);
      2. the favicon declared in the site's own HTML (the page read again as an honest client,
         _HONEST_UA, when the browser UA gets 403/429 -- wavo.fr, 2026-10-15);
      3. <site>/favicon.ico fetched directly -- works when the HTML page itself is refused
         (anti-bot 403/429 on the page, not on the static icon: trent.ai, 2026-10-15);
      4. DuckDuckGo's icon service, which has its own crawl of the site.
    Unknown domains get a 404 (with a default globe body) from both Google and DuckDuckGo,
    which _safe_httpx_download's raise_for_status rejects -- the globe is never saved.

    Keyed by normalized domain, not the startup's display name -- two
    startups can share a name (e.g. "Corma" at corma.io and corma.ai), which
    used to make them silently overwrite each other's logo file on disk.

    The saved extension/filename is entirely app-controlled: extension comes
    from _classify_downloaded_image (Content-Type + magic bytes, never the
    remote URL), and slug is validated by _validate_asset_slug before it's
    ever used to build a path.
    """
    if not website:
        return None

    slug = slugify(domain)
    _validate_asset_slug(slug)
    browser_headers = {"User-Agent": _FULL_BROWSER_UA}

    saved = _try_icon(slug, f"https://www.google.com/s2/favicons?domain={domain}&sz=128", "google", timeout=5)
    if saved:
        return saved

    declared = _site_declared_icon(website)
    if declared:
        saved = _try_icon(slug, declared[0], "html", timeout=10, headers=declared[1])
        if saved:
            return saved

    # The page may be refused while its static files are not.
    if urlparse(website).scheme in ("http", "https") and urlparse(website).hostname:
        saved = _try_icon(slug, urljoin(website, "/favicon.ico"), "favicon.ico", timeout=10, headers=browser_headers)
        if saved:
            return saved

    return _try_icon(slug, f"https://icons.duckduckgo.com/ip3/{domain}.ico", "duckduckgo", timeout=5)


def refresh_favicon(domain: str, website: str, current_url: str | None) -> dict | None:
    """Owner reroll: re-read the favicon NOW, bypassing the saved asset that ingestion reuses forever.
    The site's own declared icon comes first (Google's s2 cache lags a favicon change by days). Same image as
    current_url -> {"flaticon_url": current_url}; a new one is saved under a content-hashed key (a rewrite of
    logos/<slug>.png would stay stale in R2/browser caches) -> {"flaticon_url", "favicon_bg"}."""
    if not website:
        return None
    slug = slugify(domain)
    _validate_asset_slug(slug)
    headers = {"User-Agent": _FULL_BROWSER_UA}
    declared = _site_declared_icon(website)
    sources = [declared] if declared else []
    if urlparse(website).scheme in ("http", "https") and urlparse(website).hostname:
        sources.append((urljoin(website, "/favicon.ico"), headers))
    sources += [(f"https://www.google.com/s2/favicons?domain={domain}&sz=128", None),
                (f"https://icons.duckduckgo.com/ip3/{domain}.ico", None)]
    for icon_url, icon_headers in sources:
        icon = _download_icon(icon_url, timeout=10, **({"headers": icon_headers} if icon_headers else {}))
        if icon:
            break
    else:
        return None
    content, ext = icon
    current = _download_icon(current_url, timeout=10) if current_url else None
    if current and current[0] == content:
        return None
    import favicon_tone
    url = _save_asset(slug, "-" + hashlib.sha256(content).hexdigest()[:12], content, ext)
    return {"flaticon_url": url, "favicon_bg": favicon_tone.background_for_image(content)}


def fetch_and_save_favicon_from_url(domain: str, icon_url: str | None) -> str | None:
    """Save the favicon at a known URL (an archived icon of a site that now redirects elsewhere -- see
    acquired_site): unlike fetch_and_save_favicon, never asks Google's s2 service, which would answer with the
    icon of the site the domain redirects to today. Same validation and keying as fetch_and_save_favicon."""
    if not icon_url or not acquired_site.is_archived_asset(icon_url, domain):
        return None
    slug = slugify(domain)
    _validate_asset_slug(slug)
    try:
        content, content_type, final_url = _safe_httpx_download(icon_url, timeout=15)
        if not acquired_site.is_archived_asset(final_url, domain):
            return None
        ext = _classify_downloaded_image(content, content_type)
        if ext and len(content) > 68:
            return _save_asset(slug, "", content, ext)
    except Exception:
        pass
    return None


def fetch_and_save_real_logo(domain: str, logo_url: str, *, archived: bool = False) -> str | None:
    """Download the actual logo found by the LLM — used for market maps (logo_url).

    Keyed by normalized domain -- see fetch_and_save_favicon's docstring.
    Extension/filename handling: see that function's docstring too.
    """
    if not logo_url or (archived and not acquired_site.is_archived_asset(logo_url, domain)):
        return None

    slug = slugify(domain)
    _validate_asset_slug(slug)

    try:
        content, content_type, final_url = _safe_httpx_download(logo_url, timeout=10)
        if archived and not acquired_site.is_archived_asset(final_url, domain):
            return None
        ext = _classify_downloaded_image(content, content_type)
        if ext and len(content) > 100:
            return _save_asset(slug, "_logo", content, ext)
    except Exception:
        pass

    return None


# Below this, a light fetch is considered empty/blocked (anti-bot interstitial,
# JS-only content) and we fall back to Playwright instead of trusting it.
_LIGHT_FETCH_MIN_CHARS = 200

# Phrases indicating the page is a bot-block/consent-wall rather than real content.
# Shared with diagnose_scraping.py's characterize() (imported from here, not
# duplicated) so the two heuristics can't silently drift apart.
BLOCKING_MARKERS = (
    "enable javascript",
    "verify you are human",
    "checking your browser",
    "captcha",
    "access denied",
    "are you a robot",
    "unusual traffic",
)

# JS-off help pages and client-side crash screens served instead of the site (databento.com,
# phonic.ai, 2026-11-12). Only a shell page under _SHELL_PAGE_MAX_CHARS (see _is_shell_page), so
# a dev-tool startup whose real homepage talks about JavaScript is never rejected.
_SHELL_PAGE_MARKERS = (
    "javascript:enabled",
    "javascript preference",
    "please enable javascript",
    "application error: a client-side exception has occurred",
)
_SHELL_PAGE_MAX_CHARS = 2000


def _is_shell_page(text: str) -> bool:
    """Too short to be a page, or a short page carrying a JS-wall/crash marker."""
    if len(text) < _LIGHT_FETCH_MIN_CHARS:
        return True
    lowered = text.lower()
    return len(text) < _SHELL_PAGE_MAX_CHARS and any(m in lowered for m in _SHELL_PAGE_MARKERS)


_META_DESCRIPTION_RES = (
    re.compile(r"<meta\b[^>]*\b(?:name|property)\s*=\s*[\"'](?:og:)?description[\"'][^>]*?\bcontent\s*=\s*"
               r"(?:\"([^\"]*)\"|'([^']*)')", re.I),
    re.compile(r"<meta\b[^>]*?\bcontent\s*=\s*(?:\"([^\"]*)\"|'([^']*)')[^>]*\b(?:name|property)\s*=\s*"
               r"[\"'](?:og:)?description[\"']", re.I),
)


def _thin_page_rescue(text: str, html: str) -> str | None:
    """A rendered page under the length floor (a video landing: 1x.tech, 174 chars) plus the company's own meta
    description, when that clears the floor. None for a JS wall, crash, block or checkpoint page, or no description.
    Rendered pages only (browser, Linkup renderJs): a thin light fetch must still go on to the browser render."""
    lowered = text.lower()
    if (len(text) >= _LIGHT_FETCH_MIN_CHARS or any(m in lowered for m in (*BLOCKING_MARKERS, *_SHELL_PAGE_MARKERS))
            or (_page_title_from_html(html) or "").strip().casefold() == "vercel security checkpoint"):
        return None
    m = next((m for r in _META_DESCRIPTION_RES if (m := r.search(html))), None)
    desc = _html_unescape(m.group(1) or m.group(2) or "").strip() if m else ""
    rescued = f"{text.strip()}\n\n{desc}".strip()
    return rescued if desc and len(rescued) >= _LIGHT_FETCH_MIN_CHARS else None


# Unrendered Vue/Angular/Handlebars ({{ }}) or Jinja/Django ({% %}) template syntax
# surviving into the extracted text -- confirmed via alqem.ai: trafilatura can pull
# 900+ chars of surrounding static text past _LIGHT_FETCH_MIN_CHARS while the actual
# client-side-rendered content (including the company's own name) never scrapes,
# leaving the extractor working from real but incomplete/misleading text.
_TEMPLATE_PLACEHOLDER_RE = re.compile(r"\{\{[^}]+\}\}|\{%[^%]+%\}")

# Above this ratio of short (<40 char), boilerplate-looking lines, the extracted
# text is treated as nav/footer noise rather than substantive content.
_NOISE_RATIO_THRESHOLD = 0.85


def _noise_ratio(text: str) -> float:
    """Ratio of short (<40 char) non-blank lines in text -- shared by
    _parse_light_fetch's fallback check and diagnose_scraping.py's characterize(),
    so the two heuristics can't silently drift apart (same sharing pattern as
    BLOCKING_MARKERS above). Deliberately doesn't check for markdown-link-bracket
    lines (characterize()'s old inline version did) -- trafilatura.extract() never
    produces markdown link syntax, so that clause never fires against this fast
    path's output (same reason Story 5.3 flags it as unreachable there).

    Returns 0.0 for text with no non-blank lines (avoids a division by zero).
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return 0.0
    noisy = sum(1 for line in lines if len(line) < 40)
    return noisy / len(lines)


# ── Generic post-scrape text cleanup ────────────────────────────────────────
# Applied to the output of BOTH scrape paths (_parse_light_fetch's trafilatura
# text and _scrape_playwright's html2text output) so every site benefits
# regardless of which one ran -- these are markup/boilerplate patterns common
# to nearly all sites, not anything specific to one page. Purely about shrinking
# extractor.py's Step 1 input token count; none of this content ever helped
# name/country/description/sector extraction.

_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def _is_nav_dense_block(block: str) -> bool:
    """A paragraph block made up mostly of consecutive markdown links with
    little or no other text is a nav bar, footer link row, or social-icon row
    -- e.g. "[Home](/)[Products](/products)[Services](/services)" or
    "[](https://x.com/x)[](https://linkedin.com/company/x)". Requires >=3 link
    segments AND almost no leftover text, so a real sentence that happens to
    contain a couple of inline links is never caught by this.

    Checked per BLOCK (text between blank lines), not per physical line --
    html2text word-wraps long link rows (e.g. a 3-item legal-links footer row)
    across two physical lines, which would silently undercount a line-scoped
    link tally and let the row through.
    """
    links = _MD_LINK_RE.findall(block)
    if len(links) < 3:
        return False
    leftover = _MD_LINK_RE.sub("", block).strip()
    return len(leftover) < 10


# Exact-phrase boilerplate footer/legal lines seen on nearly every site. Matched
# only against a line's FULL (trimmed) content, never a substring -- so a
# genuine sentence that happens to mention "cookie" (e.g. a food-tech startup)
# is never dropped, only a standalone footer item that IS just that phrase.
_BOILERPLATE_LINE_PHRASES = {
    "privacy policy", "terms of service", "terms of use", "terms & conditions",
    "terms and conditions", "cookie policy", "cookie settings", "cookie preferences",
    "manage cookies", "accept cookies", "use of cookies", "all rights reserved",
}
_COPYRIGHT_LINE_RE = re.compile(r"^©\s?\d{0,4}.{0,60}all rights reserved\.?$", re.I)


def _is_boilerplate_line(line: str) -> bool:
    stripped = line.strip(" \t-|•.")
    if not stripped:
        return False
    if stripped.lower() in _BOILERPLATE_LINE_PHRASES:
        return True
    return bool(_COPYRIGHT_LINE_RE.match(stripped))


def _dedup_paragraphs(text: str) -> str:
    """Drop repeat occurrences of a paragraph/block that appears again later,
    byte-for-byte (modulo whitespace/case) -- e.g. the same mission statement or
    CTA block repeated in a hero section and again in the footer. Only applied
    above a length floor so short structural fragments that legitimately repeat
    (a lone "Learn More", a repeated price) are left alone; this only fires on
    a genuinely duplicated sentence-or-longer block.
    """
    blocks = re.split(r"\n\s*\n", text)
    seen: set[str] = set()
    kept: list[str] = []
    for block in blocks:
        key = re.sub(r"\s+", " ", block).strip().lower()
        if len(key) > 40:
            if key in seen:
                continue
            seen.add(key)
        kept.append(block)
    return "\n\n".join(kept)


def _clean_scraped_text(text: str) -> str:
    """Shrink scraped markdown before it reaches extractor.py's Step 1 prompt,
    without touching anything that could carry extraction signal. Order matters:
    nav-density is measured on the original `[text](url)` syntax at block
    granularity (a stripped block loses the density signal), link stripping
    must happen before the boilerplate/dedup passes (a boilerplate phrase can
    be wrapped in a link), and blank-line collapsing runs last since every
    prior pass can leave gaps.
    """
    blocks = [b for b in re.split(r"\n\s*\n", text) if not _is_nav_dense_block(b)]
    text = "\n\n".join(blocks)
    text = _MD_LINK_RE.sub(lambda m: m.group(1), text)
    lines = [line for line in text.split("\n") if not _is_boilerplate_line(line)]
    text = "\n".join(lines)
    text = _dedup_paragraphs(text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _parse_light_fetch(html: str, base_url: str) -> tuple[str, list[dict], str | None] | None:
    """CPU-bound parsing for _fetch_light: trafilatura extraction + the regex-based
    HTML scans. Run via asyncio.to_thread() -- trafilatura's lxml parse is
    synchronous and would otherwise block the event loop for its duration, same
    concern _ingest_sync's asyncio.to_thread wrapping already addresses one call
    later in the pipeline.

    Returns None (triggering the Playwright fallback in scrape()) if extraction
    raises, or the result is too short to be useful -- matches _fetch_light's own
    documented contract, which didn't previously catch a trafilatura exception.
    """
    if (_page_title_from_html(html) or "").strip().casefold() == "vercel security checkpoint":
        return None
    try:
        text = trafilatura.extract(html, include_comments=False, include_tables=True) or ""
    except Exception:
        return None
    if len(text) < _LIGHT_FETCH_MIN_CHARS:
        return None
    if _TEMPLATE_PLACEHOLDER_RE.search(text):
        print("[_fetch_light] Unresolved template syntax detected, falling back to Playwright")
        return None

    lowered = text.lower()
    if any(marker in lowered for marker in BLOCKING_MARKERS):
        print("[_fetch_light] Blocking-page marker detected, falling back to Playwright")
        return None
    if _is_shell_page(text):
        print("[_fetch_light] JavaScript-wall/crash page detected, falling back to Playwright")
        return None

    if _noise_ratio(text) > _NOISE_RATIO_THRESHOLD:
        print("[_fetch_light] High boilerplate/noise ratio detected, falling back to Playwright")
        return None

    # trafilatura strips link URLs, so the LinkedIn link has to be recovered from
    # the raw HTML rather than the extracted text -- returned separately (not
    # embedded in the text) since extractor.py takes it as a plain parameter
    # instead of asking the LLM to find it, now that every link is gone below.
    linkedin_url = _linkedin_url_from_html(html, base_url)
    text = _clean_scraped_text(text)
    text = _with_page_metadata(text, html)

    return text, _logo_candidates_from_html(html, base_url), linkedin_url


def _parse_archived_html(html: str, base_url: str) -> tuple[str, list[dict], str | None] | None:
    """Parser for an archived page (acquired_site.wayback_content): the light-fetch parser first, so an archive
    goes through the same cleaning, logo-candidate and LinkedIn detection as a live page; then, since there is
    no Playwright render to fall back on for an archive, html2text on the raw HTML (an old hand-made site that
    trafilatura finds too thin or too 'noisy'). None when neither yields readable text."""
    parsed = _parse_light_fetch(html, base_url)
    if parsed is not None:
        return parsed
    if (_page_title_from_html(html) or "").strip().casefold() == "vercel security checkpoint":
        return None
    try:
        converter = html2text.HTML2Text()
        converter.ignore_links = False
        converter.ignore_images = True
        text = _clean_scraped_text(converter.handle(html))
    except Exception:
        return None
    if _is_shell_page(text) or any(m in text.lower() for m in BLOCKING_MARKERS):
        return None
    text = _with_page_metadata(text, html)
    return text, _logo_candidates_from_html(html, base_url), _linkedin_url_from_html(html, base_url)


async def _safe_httpx_get_async(client: httpx.AsyncClient, url: str, **kwargs) -> httpx.Response:
    """Async counterpart to _safe_httpx_get -- same manual, per-hop
    SSRF re-validated redirect handling, for _fetch_light's async client.
    """
    current = url
    redirects = 0
    for _ in range(_MAX_REDIRECTS + 1):
        try:
            await asyncio.to_thread(net_security.assert_safe_url, current)
        except UnsafeURLError as exc:
            exc.redirects = redirects
            raise
        resp = await client.get(current, follow_redirects=False, **kwargs)
        if not resp.is_redirect:
            return resp
        location = resp.headers.get("location")
        if not location:
            return resp
        if redirects >= _MAX_REDIRECTS:
            raise RedirectLimitURLError(f"Too many redirects for {url!r}.", redirects=redirects)
        redirects += 1
        current = urljoin(str(resp.url), location)
    raise RedirectLimitURLError(f"Too many redirects for {url!r}.", redirects=redirects)


# A 403/429/503 on the light fetch is often transient: WordPress hosts (wpcloud, Batcache)
# rate-limit bursts with 429, some WAFs refuse one header set and not another (trent.ai from
# the VPS, 2026-10-15: curl got 200 most times, 429 once). So the light fetch tries again,
# a bounded number of times, before scrape() goes to Playwright.
_LIGHT_RETRY_STATUSES = (403, 429, 503)
# One wait before each retry (Retry-After overrides it when the server sends one).
_LIGHT_RETRY_BACKOFF_S = (2.0, 5.0)
# Ceiling on the total extra waiting: a Retry-After beyond what is left is not waited for.
_LIGHT_RETRY_MAX_WAIT_S = 15.0
_LIGHT_HEADERS = {
    "User-Agent": _FULL_BROWSER_UA,
    "Accept-Language": "en-US,en;q=0.9",
}
# The fuller header set a real Chrome sends on a top-level navigation; tried on the first
# retry, since a WAF that scores requests by their headers refuses the minimal set.
_LIGHT_HEADERS_ALT = {
    "User-Agent": _FULL_BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}
# An honest client that does not pretend to be a browser. Some WAFs (Cloudflare on wavo.fr from
# the VPS, 2026-10-15) refuse a Chrome UA that does not behave like Chrome -- no TLS/JS
# fingerprint to match it -- with 403, every time, yet serve the page to a plain named client:
# curl and python-httpx's default UA got 200 where our Chrome UA got 403. The same name
# site_finder already sends to startup home pages: one identity for "reading a startup's own
# site", no new fingerprint. A UA saying "crawler" or starting "Mozilla/5.0 (compatible; ...)"
# was still refused there, so keep it short and bot-named.
_HONEST_UA = "KinnSiteBot/1.0 (+https://kinn.local)"
_LIGHT_HEADERS_HONEST = {"User-Agent": _HONEST_UA}
# Attempt n uses _LIGHT_ATTEMPT_HEADERS[n]: first try, retry with the fuller browser headers, then
# the honest client (it used to repeat the first set; the honest UA also passed trent.ai's limiter).
_LIGHT_ATTEMPT_HEADERS = (_LIGHT_HEADERS, _LIGHT_HEADERS_ALT, _LIGHT_HEADERS_HONEST)
# Module-level so the tests replace it and never actually wait.
_sleep = asyncio.sleep


def _retry_after_s(resp: httpx.Response) -> float | None:
    """Retry-After in seconds (delta-seconds or HTTP-date form), or None when absent/unparseable."""
    value = (resp.headers.get("retry-after") or "").strip()
    if not value:
        return None
    if value.isdigit():
        return float(value)
    try:
        from email.utils import parsedate_to_datetime
        from datetime import datetime, timezone
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


async def _fetch_light(url: str) -> tuple[str, list[dict], str | None] | None:
    """Fast path for server-rendered pages: plain HTTP GET + trafilatura extraction,
    no browser. Returns None (triggering the Playwright fallback) on any HTTP error,
    extraction failure, or if the extracted text is too short to be useful.

    A 403/429/503 answer is retried up to twice (see _LIGHT_RETRY_*): after Retry-After
    or a short backoff, the first retry with a fuller browser header set, the second as an
    honest non-browser client (_HONEST_UA), the total extra wait capped at
    _LIGHT_RETRY_MAX_WAIT_S. A RemoteProtocolError is retried immediately with the next
    identity; other transport errors are not retried.

    A redirect to an unsafe address (net_security.UnsafeURLError) is NOT
    caught here -- it propagates out of scrape()/ingest() as a hard failure
    instead of silently falling back to Playwright, which would just repeat
    the same navigation (safely, thanks to _scrape_playwright's context.route
    guard, but pointlessly).
    """
    return (await _fetch_light_detailed(url))[0]


async def _fetch_light_detailed(url: str) -> tuple[tuple[str, list[dict], str | None] | None, str | None]:
    """Light fetch plus the final URL even when the destination returns HTTP error."""
    waited = 0.0
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            for attempt, headers in enumerate(_LIGHT_ATTEMPT_HEADERS):
                try:
                    resp = await _safe_httpx_get_async(client, url, headers=headers)
                except httpx.RemoteProtocolError:
                    if attempt == len(_LIGHT_ATTEMPT_HEADERS) - 1:
                        return None, None
                    continue
                # A redirected block is evidence of the move, not a reason to retry the acquirer.
                if acquired_site.registrable_domain(str(resp.url)) != acquired_site.registrable_domain(url):
                    break
                if resp.status_code not in _LIGHT_RETRY_STATUSES or attempt == len(_LIGHT_ATTEMPT_HEADERS) - 1:
                    break
                wait = _retry_after_s(resp)
                if wait is None:
                    wait = _LIGHT_RETRY_BACKOFF_S[min(attempt, len(_LIGHT_RETRY_BACKOFF_S) - 1)]
                if waited + wait > _LIGHT_RETRY_MAX_WAIT_S:
                    print(f"[_fetch_light] HTTP {resp.status_code}, Retry-After beyond the wait budget: giving up")
                    break
                print(f"[_fetch_light] HTTP {resp.status_code}, retrying in {wait:.1f}s")
                await _sleep(wait)
                waited += wait
    except httpx.HTTPError:
        return None, None
    final_url = str(resp.url)
    if not resp.is_success:  # what resp.raise_for_status() rejected before: any non-2xx
        return None, final_url
    return await asyncio.to_thread(_parse_light_fetch, resp.text, final_url), final_url


@dataclass
class ScrapeResult:
    """scrape_detailed()'s answer. markdown is None when the light fetch already showed a redirect off the
    submitted registrable domain and could not read it (Playwright is then left to ingest()), or when the
    rendered page was a block (`blocked` holds the error to raise if the redirect turns out to be harmless)."""
    markdown: str | None
    logo_candidates: list[dict]
    linkedin_url: str | None
    final_url: str | None
    blocked: Exception | None = None


async def scrape_detailed(url: str) -> ScrapeResult:
    """scrape() that also reports where the site's redirects ended (final_url), for ingest()'s acquired-site
    protection. Same order as scrape(): light fetch, then Playwright -- except that a light fetch which landed on
    another registrable domain without readable content returns at once (no browser render of a page that may
    not be the company's; ingest() renders it only if the move turns out to be the same brand)."""
    await asyncio.to_thread(net_security.assert_safe_url, url)
    light, light_final = await _fetch_light_detailed(url)
    if light is not None:
        return ScrapeResult(*light, final_url=light_final)
    if light_final and acquired_site.registrable_domain(light_final) != acquired_site.registrable_domain(url):
        return ScrapeResult(None, [], None, final_url=light_final)
    try:
        markdown, logos, linkedin, final_url = await _scrape_playwright_detailed(url)
    except ScrapeBlocked as e:
        return ScrapeResult(None, [], None, final_url=e.final_url, blocked=e)
    return ScrapeResult(markdown, logos, linkedin, final_url=final_url)


async def scrape(url: str) -> tuple[str, list[dict], str | None]:
    """Scrape a page. Tries a lightweight HTTP fetch first (fast, no browser) —
    works for server-rendered sites, which covers most cases. Falls back to
    Playwright only when the light fetch fails or comes back too short (JS-rendered
    content, anti-bot interstitial). Returns (markdown, logo_candidates, linkedin_url).

    Validated against net_security's SSRF guard up front (scheme, credentials,
    IP-literal/private-range checks, and a DNS resolution of the hostname) --
    both branches below still re-check every request they actually make
    (_fetch_light's redirects, _scrape_playwright's context.route guard for
    every navigation/redirect/subresource), since this initial check can't
    account for a redirect discovered mid-fetch or a DNS answer that changes
    between now and the moment of connection.
    """
    await asyncio.to_thread(net_security.assert_safe_url, url)
    light = await _fetch_light(url)
    if light is not None:
        return light
    return await _scrape_playwright(url)


async def _guard_playwright_route(route) -> None:
    """context.route handler applied to every request Playwright's browser
    context issues -- the top-level navigation, every redirect the browser
    follows internally, and every subresource (script/image/xhr/fetch) the
    rendered page loads. This is the layer that actually stops a page from
    steering the browser at an internal address after the initial scrape()
    check already passed: a malicious/compromised page can redirect its own
    navigation, or load an <img>/fetch() pointed at a private/loopback/
    link-local/CGNAT address, and neither is visible to scrape()'s one-time
    pre-check.

    Only http(s) requests are validated -- data:/blob:/about: etc. never hit
    the network and would otherwise be wrongly aborted (breaking inline
    images and other same-document resources). Any request whose host fails
    net_security.assert_safe_url() is aborted rather than allowed to
    continue.
    """
    request_url = route.request.url
    scheme = urlparse(request_url).scheme
    if scheme not in ("http", "https"):
        await route.continue_()
        return
    try:
        await asyncio.to_thread(net_security.assert_safe_url, request_url)
    except UnsafeURLError as e:
        print(f"[scrape] Blocked unsafe request during Playwright render: {request_url} ({e})")
        await route.abort()
        return
    await route.continue_()


# How long to let the browser work through a Vercel Security Checkpoint before
# giving up. The checkpoint's JS proof-of-work typically clears in a few seconds.
_VERCEL_CHALLENGE_TIMEOUT_MS = 20000


class ScrapeBlocked(ValueError):
    """The site answered the scraper with an auth/anti-bot/rate-limit status (401/403/429)
    instead of its page, after the light fetch had already failed. A ValueError with the
    exact message this has always carried, so every existing caller and the queue's
    error_message are unchanged; ingest() catches this class -- and only this one -- to
    fall back on press coverage (press_fallback.py)."""

    def __init__(self, status: int, final_url: str | None = None):
        self.status = status
        self.final_url = final_url
        super().__init__(f"Ce site a bloqué le scraping (HTTP {status}) au lieu de servir la page.")


class ScrapeEmpty(ValueError):
    """The browser render was still empty, a JS-wall or a client-side crash page: nothing to extract.
    Deliberately not a ScrapeBlocked -- the site did not refuse us, so ingest() fails instead of
    falling back on press coverage, as for any empty page."""

    def __init__(self, final_url: str | None = None):
        self.final_url = final_url
        super().__init__("Ce site s'est affiché vide ou a planté en JavaScript (page d'erreur ou "
                         "« activez JavaScript ») au lieu de servir la page.")


def _is_vercel_challenge(resp) -> bool:
    """A Vercel Security Checkpoint page: 403/429 + x-vercel-challenge-token.
    Unlike a plain WAF block, it's a JS challenge a real browser can solve --
    the page reloads itself with a clearance cookie (sentra.io from the VPS,
    2026-09-24: curl got the challenge, headless Chromium sometimes too)."""
    return (resp is not None and resp.status in (403, 429)
            and "x-vercel-challenge-token" in resp.headers)


async def _await_vercel_challenge(page, nav: dict):
    """Wait for the checkpoint to reload into the real page. Returns the latest
    main-frame response -- still the challenge one if it never cleared, so the
    caller's 401/403/429 bail-out reports the block as before."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _VERCEL_CHALLENGE_TIMEOUT_MS / 1000
    while _is_vercel_challenge(nav.get("resp")) and loop.time() < deadline:
        await page.wait_for_timeout(500)
    resp = nav.get("resp")
    print(f"[scrape] Vercel challenge {'cleared' if not _is_vercel_challenge(resp) else 'did not clear'}: {page.url}")
    return resp


async def _scrape_playwright(url: str) -> tuple[str, list[dict], str | None]:
    """Full browser render — fallback when _fetch_light isn't enough."""
    markdown, logo_candidates, linkedin_url, _final_url = await _scrape_playwright_detailed(url)
    return markdown, logo_candidates, linkedin_url


async def _scrape_playwright_detailed(url: str) -> tuple[str, list[dict], str | None, str]:
    """_scrape_playwright plus the URL the browser ended on (page.url: HTTP, meta-refresh and JS redirects
    included). A 401/403/429 raises ScrapeBlocked carrying that URL; an empty/JS-wall/crashed render raises
    ScrapeEmpty."""
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        ctx = await browser.new_context(
            locale="en-US",
            viewport={"width": 1280, "height": 800},
            ignore_https_errors=True,
        )
        await ctx.route("**/*", _guard_playwright_route)
        page = await ctx.new_page()
        # Latest main-frame document response, tracked from before goto() so a
        # challenge page reloading itself (see _await_vercel_challenge) can't
        # slip past between goto() returning and us starting to wait.
        nav = {}
        page.on("response", lambda r: nav.__setitem__("resp", r)
                if r.request.is_navigation_request() and r.frame == page.main_frame else None)
        try:
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            if url.startswith("https://") and "ERR_SSL_" in str(e):
                url = "http://" + url[len("https://"):]
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            else:
                raise
        if _is_vercel_challenge(resp):
            resp = await _await_vercel_challenge(page, nav)
        # 418: SiteGround's anti-bot answers Chromium with an empty 418 page (seen 2026-12-19).
        if resp is not None and resp.status in (401, 403, 418, 429):
            # Unlike _fetch_light (resp.raise_for_status()), page.goto() doesn't
            # raise on a non-2xx status -- it happily renders the WAF/anti-bot
            # block page's HTML (e.g. Cloudflare's generic "403 - Forbidden"),
            # which then sails through extraction as ordinary page content with
            # no company name in it, surfacing as the misleading "Could not
            # extract startup info from this page" (main.py's _ingest_sync)
            # instead of naming the real cause: the site blocked the scraper,
            # there was never anything to extract (confirmed on
            # impossible-objects.com, 2026-09-16 bug report). Bailing here
            # also skips the ~45s of wait_for_function/networkidle timeouts
            # below, which can't help since a block page never grows real
            # content. Limited to 401/403/429 (auth/block/rate-limit) rather
            # than every 4xx/5xx, since e.g. a transient 500 or a client-side
            # SPA that free-renders over a non-200 document response
            # shouldn't be misread the same way.
            blocked_at = page.url
            await browser.close()
            raise ScrapeBlocked(resp.status, final_url=blocked_at)
        try:
            await page.wait_for_function(
                "() => document.body && document.body.innerText.length > 200 && !document.body.innerText.includes('Checking your browser')",
                timeout=30000,
            )
        except Exception:
            pass
        try:
            await page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        await page.evaluate("""
            [
                '[id*="cookiebot" i]', '[class*="cookiebot" i]',
                '#onetrust-consent-sdk', '#onetrust-banner-sdk',
                '#sp-cc', '.cc-window', '#cookie-law-info-bar',
                '[id*="cookie-consent" i]', '[id*="gdpr" i]',
            ].forEach(sel => document.querySelectorAll(sel).forEach(el => el.remove()));
        """)
        html = await page.content()
        final_url = page.url
        await browser.close()

    converter = html2text.HTML2Text()
    converter.ignore_links = False
    converter.ignore_images = True
    text = _clean_scraped_text(converter.handle(html))
    if (_page_title_from_html(html) or "").strip().casefold() == "vercel security checkpoint":
        # A 200 checkpoint is still an access refusal, not an empty startup page.
        raise ScrapeBlocked(403, final_url=final_url)
    if _is_shell_page(text):
        text = _thin_page_rescue(text, html)
        if text is None:
            raise ScrapeEmpty(final_url)
    linkedin_url = _linkedin_url_from_html(html, final_url)
    text = _with_page_metadata(text, html)
    return text, _logo_candidates_from_html(html, final_url), linkedin_url, final_url


# ── Press/funding collection: marked as pending, never run here (2026-10-18) ──
#
# This used to call funding.hook.collect_for_startup() inline, in the ingestion
# worker's thread (Julien, 2026-10-04). It had to stop: funding/fetch.py backs
# off exponentially when Google News rate-limits the decoding of its redirect
# URLs, and that backoff outlives the ingestion. Production trace on "David
# Energy" (2026-10-17): pauses of 144s, then 300s, then 900s, while
# web/background.py's _INGEST_TIMEOUT_S (600s) was counting -- the row went to
# 'error' at 00:08 for a startup that had been correctly scraped, classified and
# linked at 23:58. ~71 startups out of 4207 ended up in that state: present in
# compspro, no round, no article, no funding_checks row. Adding a startup must
# not be able to fail because of a third party's rate limit.
#
# So the collection moved to web/background.py's _funding_worker, which walks
# the startups with no funding_checks row one at a time on its own clock. The
# ingestion only STAMPS the intent here, and the stamp is deliberately a plain
# dict with no import: funding/requirements.txt (requests, feedparser,
# trafilatura...) is absent from the root requirements.txt prod installs, so
# touching funding/ from main.py would crash the deploy.
#
# Still gated on FUNDING_ON_INGEST, which stays the single master switch for
# "this deployment collects press" (funding.hook.collect_for_startup checks it
# too and returns None otherwise). With the flag off the returned dict is
# byte-for-byte what it was before any of this existed.
FUNDING_QUEUED = {"status": "queued"}


def _with_funding(result: dict, data: dict) -> dict:
    """Mark the press of this startup as pending, for the queue row / UI to show.

    `data` is unused now that nothing is collected here; the parameter stays so the two call sites
    below keep reading as "the ingestion result, plus its press status" and so a future status that
    needs the extracted fields has somewhere to read them.
    """
    if os.environ.get("FUNDING_ON_INGEST") != "1":
        return result
    result["funding"] = dict(FUNDING_QUEUED)
    return result


# ── Sites that now live on another company's domain (acquired_site, 2026-10-10) ─────────────────────────

@dataclass
class IngestContent:
    """What _ingest_sync extracts from. source: 'live', 'linkup' (blocked site read through Linkup),
    'wayback:<timestamp>' or 'press:<n articles>'. archived:
    the text is not the live site's (Wayback or press), so neither Google's favicon of the domain nor an asset
    saved earlier under its slug can be trusted -- both may be the acquirer's. acquirer: the map's company the
    domain now redirects to, so a text that still turns out to describe it is refused. canonical: an existing
    same-brand destination row; when set, ingest() returns that row as an idempotent no-op before extraction.
    """
    markdown: str
    logo_candidates: list[dict]
    linkedin_url: str | None
    source: str = "live"
    archived: bool = False
    redirect: "acquired_site.RedirectCheck | None" = None
    deal_acquirer: dict | None = None
    validate: Callable[[dict], None] | None = None
    canonical: dict | None = None
    url: str | None = None              # a rebrand's live site, ingested instead of the submitted old domain
    former_name: dict | None = None     # {new, old, evidence_url}: saved as an alias of the fiche ingest() creates

    @property
    def acquirer(self) -> dict | None:
        return (self.redirect.acquirer if self.redirect and self.redirect.acquirer else None) or self.deal_acquirer


_NO_CLIENT = object()


def _deal_client():
    """The Supabase client for the deal lookups, or None when it can't be built (CLI without .env, tests)."""
    try:
        from storage import _client
        return _client()
    except Exception as e:
        print(f"[redirect] no database for the deal lookup ({type(e).__name__})", flush=True)
        return None


def _fallback_content(url: str, check, ingestion_queue_id: int | None = None, client=_NO_CLIENT,
                      archive_get=None) -> IngestContent:
    """Content for a site whose live page is not the company's (check: an off-domain redirect, None: a parked
    domain): the Wayback capture first, preferably from before the acquisition when its deal is known, then the
    deal's press. Raises ValueError with a French message when neither is available. Read-only on the DB."""
    domain = normalize_domain(url)
    client = _deal_client() if client is _NO_CLIENT else client
    deal = acquired_site.find_deal(client, domain, check.acquirer if check else None, ingestion_queue_id) \
        if client is not None else None
    if deal:
        print(f"[redirect] {domain}: deal found -- {deal.get('acquirer_name')} bought {deal.get('target_name')} "
              f"({deal.get('announced_date') or 'date unknown'})", flush=True)
    deal_acquirer = ({"name": deal.get("acquirer_name"), "domain": check.final_domain if check else domain}
                     if deal and deal.get("acquirer_name") else None)
    before = acquired_site.wayback_bound(deal.get("announced_date")) if deal else None
    note = (f"{domain} now redirects to {check.final_domain}; this is the company's own former site."
            if check else f"{domain} is now a parked domain; this is the company's own former site.")
    wayback_error = None
    acquirer_name = ((check.acquirer or {}).get("name") if check and check.acquirer
                     else deal.get("acquirer_name") if deal else None)
    kwargs = {"get": archive_get} if archive_get else {}
    try:
        found = acquired_site.wayback_content(domain, _parse_archived_html, before=before, note=note,
                                              acquirer_name=acquirer_name, **kwargs)
    except acquired_site.WaybackUnavailable as e:
        wayback_error, found = e, None
        print(f"[redirect] {domain}: Wayback unavailable ({e})", flush=True)
        if linkup_fetch.enabled():
            # web.archive.org 429s the VPS's whole ASN: pick the capture via archive.org, read it through Linkup.
            found = acquired_site.wayback_content_via_linkup(domain, _parse_archived_html, linkup_fetch.fetch_html,
                                                             before=before, note=note, acquirer_name=acquirer_name,
                                                             **kwargs)
    if found:
        print(f"[redirect] {domain}: using {found.source}", flush=True)
        return IngestContent(found.markdown, found.logo_candidates, found.linkedin_url, found.source, True,
                             check, deal_acquirer)
    if deal and client is not None:
        sources = acquired_site.deal_sources(client, deal["id"])
        markdown = acquired_site.press_markdown(deal, sources, domain, check.final_domain if check else domain)
        if markdown:
            print(f"[redirect] {domain}: using the deal's press ({len(sources)} sources)", flush=True)
            def validate_target(data):
                if not acquired_site._target_matches_domain(data.get("name"),
                                                            acquired_site._stem(acquired_site.registrable_domain(domain))):
                    raise ValueError(f"Le nom extrait « {data.get('name')} » ne correspond pas à {domain} ; "
                                     "aucune fiche créée à partir de la presse.")
            return IngestContent(markdown, [], None, f"press:{len(sources)}", True, check, deal_acquirer,
                                 validate_target)
    if check is None:
        raise ValueError(acquired_site.parked_failure_message(domain, wayback_error))
    message = acquired_site.failure_message(check, wayback_error)
    if client is not None and deal is None and acquired_site.forwardable(check) \
            and check.final_domain not in _SHARED_HOSTS:
        raise acquired_site.RebrandForward(message, check.final_url)   # the worker may queue the destination
    raise ValueError(message)


def _rebrand_content(url: str, check, landing: "ScrapeResult", client=_NO_CLIENT) -> IngestContent | None:
    """The submitted domain redirects to its own company under a new name: the landing page (the company's own)
    states the rename of the name its domain carries, and no acquisition deal names it as a target. -> the content
    to ingest instead of the acquired-site fallback, or None on any doubt (that fallback then runs as before).
    In the map: alias on the existing fiche and the same idempotent no-op as same_brand_in_map (the funding worker
    re-collects that fiche under the old name, catchup.published_ids). Not in the map: the live site is ingested."""
    if check.reason not in ("acquirer_in_map", "off_domain"):
        return None
    from funding import name_aliases     # homonyms-only imports: safe without funding/requirements.txt
    domain = normalize_domain(url)
    md = landing.markdown if landing else None
    check.landing_parked = acquired_site.is_parked_page(md)     # read by _fallback_content's forward
    hit, evidence = (md and name_aliases.rebrand_statement(md, domain)), check.final_url
    if not hit:
        hit, evidence = _rebrand_in_press(domain, check)
    if not hit:
        return None
    new, old = hit
    client = _deal_client() if client is _NO_CLIENT else client
    if client is None or acquired_site.find_deal(client, domain) is not None:   # any buyer: doubt
        return None
    print(f"[redirect] {domain}: renamed {old!r} -> {new!r} per {evidence}", flush=True)
    if check.acquirer is None:
        if not md:
            return None     # nothing live to ingest under the new name
        return IngestContent(md, landing.logo_candidates, landing.linkedin_url, url=check.final_url,
                             former_name={"new": new, "old": old, "evidence_url": evidence})
    if not acquired_site.same_company_name(new, check.acquirer.get("name")):
        return None
    try:
        name_aliases.save(check.acquirer, {old: evidence}, "redirect", client=client)
    except Exception as e:
        print(f"[redirect] {domain}: former name not saved ({type(e).__name__}: {e})", flush=True)
    return IngestContent("", [], None, redirect=check, canonical=check.acquirer)


def _rebrand_in_press(domain: str, check) -> tuple:
    """-> ((new, old), evidence url) when the press, Jev-confirmed (funding.rename_search), says the company the
    redirect lands on was formerly named after `domain`'s label, else (None, None). Renamed companies' own pages
    rarely name the old brand; the rebrand announcement does."""
    from funding.homonyms import domain_stem, norm_name
    stem = domain_stem(domain).replace("-", "")
    new = check.acquirer or {"name": domain_stem(check.final_domain).capitalize(), "domain": check.final_domain}
    if len(stem) <= 2 or not new.get("name"):
        return None, None
    try:
        from funding import rename_search
        found = rename_search.find(new)
    except Exception as e:
        print(f"[redirect] {domain}: former-name press search failed ({type(e).__name__}: {e})", flush=True)
        return None, None
    old = next((a for a in found if norm_name(a) == stem), None)
    return ((new["name"], old), found[old]) if old else (None, None)


async def _content_for_ingest(url: str, ingestion_queue_id: int | None = None) -> IngestContent:
    """The text ingest() extracts from: the live page as before, unless it lives on another company's domain now
    (acquired_site.check_redirect) or is a parked domain -- then the archive / press fallback."""
    page = await scrape_detailed(url)
    check = await asyncio.to_thread(acquired_site.check_redirect, url, page.final_url)
    if check and check.reason == "same_brand_in_map":
        # The destination is already the canonical same-brand fiche. Keep the
        # lookup result as data, not content: no fallback, extraction, save,
        # logo fetch or competitor scoring is part of this idempotent path.
        return IngestContent("", [], None, redirect=check, canonical=check.acquirer)
    if check and check.triggered:
        return (await asyncio.to_thread(_rebrand_content, url, check, page)
                or await asyncio.to_thread(_fallback_content, url, check, ingestion_queue_id))
    if page.markdown is None:
        if page.blocked is not None:
            raise page.blocked
        # The light fetch landed, unreadable, on a same-brand domain: render it as scrape() always did.
        markdown, logos, linkedin, final = await _scrape_playwright_detailed(url)
        rendered_check = await asyncio.to_thread(acquired_site.check_redirect, url, final)
        if rendered_check and rendered_check.reason == "same_brand_in_map":
            return IngestContent("", [], None, redirect=rendered_check, canonical=rendered_check.acquirer)
        page = ScrapeResult(markdown, logos, linkedin, final)
        if rendered_check and rendered_check.triggered:
            return (await asyncio.to_thread(_rebrand_content, url, rendered_check, page)
                    or await asyncio.to_thread(_fallback_content, url, rendered_check, ingestion_queue_id))
    if acquired_site.is_parked_page(page.markdown):
        print(f"[redirect] {url}: parked domain page, looking for the company's archived site", flush=True)
        return await asyncio.to_thread(_fallback_content, url, None, ingestion_queue_id)
    return IngestContent(page.markdown, page.logo_candidates, page.linkedin_url)


def _page_declared_url(html: str) -> str | None:
    """The page's own <link rel=canonical> or og:url, absolute http(s) only."""
    for tag in re.findall(r"<(?:link|meta)\b[^>]*>", html, re.I):
        rel = (_attr(tag, "rel") or "").casefold().split()
        prop = (_attr(tag, "property") or _attr(tag, "name") or "").strip().casefold()
        value = _attr(tag, "href") if "canonical" in rel else _attr(tag, "content") if prop == "og:url" else None
        value = _html_unescape(value or "").strip()
        if value.lower().startswith(("http://", "https://")):
            return value
    return None


def _linkup_content(url: str, ingestion_queue_id: int | None = None) -> IngestContent | None:
    """The blocked site's page read through Linkup (linkup_fetch), parsed like a light fetch so the identity guard
    sees the same 'PAGE TITLE:' line; None when disabled, failed or unreadable (the press fallback then runs).
    Its logo candidates may point at the blocking host: the logo download is best-effort in _ingest_sync.
    Linkup follows redirects without reporting where they ended, so the page's own canonical/og:url stands in for
    the final URL: an acquired startup's domain landing on its acquirer (highlight.run -> launchdarkly.com) gets the
    same acquired-site handling as on the live path instead of being saved under the acquirer's name."""
    html = linkup_fetch.fetch_html(url, render_js=True)
    parsed = _parse_light_fetch(html, url) if html else None
    if not parsed and html:
        converter = html2text.HTML2Text()
        converter.ignore_images = True
        rescued = _thin_page_rescue(_clean_scraped_text(converter.handle(html)), html)
        if rescued:
            parsed = (_with_page_metadata(rescued, html),
                      _logo_candidates_from_html(html, url), _linkedin_url_from_html(html, url))
    declared = _page_declared_url(html) if html else None
    if declared and acquired_site.registrable_domain(declared) not in _SHARED_HOSTS:
        check = acquired_site.check_redirect(url, declared)
        if check and check.reason == "same_brand_in_map":
            return IngestContent("", [], None, redirect=check, canonical=check.acquirer)
        if check and check.triggered:
            landing = ScrapeResult(*parsed, final_url=declared) if parsed else None
            return (_rebrand_content(url, check, landing)
                    or _fallback_content(url, check, ingestion_queue_id))
    if not parsed or acquired_site.is_parked_page(parsed[0]):
        return None
    print(f"[ingest] {url}: blocked site read through Linkup", flush=True)
    return IngestContent(*parsed, source="linkup")


def _archived_favicon_candidate(logo_candidates: list[dict]) -> str | None:
    """The archived page's own icon (apple-touch-icon first, as _favicon_url_from_html), for the graph circle."""
    icons = [c for c in logo_candidates if "icon" in (c.get("hint") or "")]
    for c in icons:
        if "apple-touch-icon" in c["hint"]:
            return c["url"]
    return icons[0]["url"] if icons else None


def _extract_ingest_payload(markdown: str, logo_candidates: list[dict], linkedin_url: str | None, url: str,
                            validate=None, archived: bool = False, acquirer: dict | None = None,
                            press_input: bool = False) -> tuple[dict, str | None]:
    if press_input and validate is None:
        raise ValueError("press input without its identity validator")
    data = extract(markdown, website=url, logo_candidates=logo_candidates, linkedin_url=linkedin_url,
                   press_input=press_input)
    if not data.get("name"):
        raise ValueError("Could not extract startup info from this page.")
    if acquirer and acquired_site.same_company_name(data["name"], acquirer.get("name")):
        raise ValueError(f"Le contenu trouvé pour {normalize_domain(url)} décrit {acquirer.get('name')}, déjà sur la "
                         f"carte ({acquirer.get('domain')}) : pas de doublon créé.")
    if validate is not None:
        validate(data)
    data.setdefault("sub_subsectors", [])
    data.pop("sector_confidences", None)
    data.pop("subsector_confidences", None)
    logo_url = data.pop("logo_url", None)
    if archived and logo_url not in {c.get("url") for c in logo_candidates}:
        logo_url = None
    return data, logo_url


def compute_ingest_candidates(markdown: str, logo_candidates: list[dict], linkedin_url: str | None, url: str,
                              validate=None, archived: bool = False, acquirer: dict | None = None,
                              press_input: bool = False, startup_id: str | None = None) -> tuple[dict, list[dict]]:
    """Extract and validate an ingest payload and score competitor proposals without persistence/assets."""
    data, logo_url = _extract_ingest_payload(markdown, logo_candidates, linkedin_url, url, validate, archived, acquirer, press_input)
    if startup_id:
        data["id"] = startup_id
    if logo_url:
        data["proposed_logo_url"] = logo_url
    return data, compare_links(data)


def _ingest_sync(markdown: str, logo_candidates: list[dict], linkedin_url: str | None, url: str, added_by_user_id: int | None = None,
                 validate=None, archived: bool = False, acquirer: dict | None = None, press_input: bool = False,
                 canonical: dict | None = None) -> dict:
    """Classify, save, fetch logos, and score competitors -- the fully synchronous
    part of ingest() (LLM calls, Supabase calls, file I/O). Run via
    asyncio.to_thread() from ingest() so it doesn't block the event loop: since
    Story 6.1, graph_app.py's background worker awaits ingest() (not /api/ingest
    itself, which only enqueues and returns immediately), and this pipeline can
    run for minutes under Mistral rate limiting (score_candidates' chunk pacing +
    widened retry backoff) -- without offloading to a thread, every other
    concurrent request (including other API routes, not just ingestion) would
    freeze for the whole duration.

    archived / acquirer: see IngestContent -- the text comes from an archive or the press because the site now
    redirects to another company's domain (or is parked). Then the favicon/logo come only from the archive's
    own (web.archive.org) URLs or are left empty, and a text that still names the acquirer is refused.
    """
    data, extracted_logo_url = _extract_ingest_payload(markdown, logo_candidates, linkedin_url, url,
                                                       validate, archived, acquirer, press_input)
    if canonical and data["name"] == canonical.get("name"):
        return {"name": canonical["name"], "domain": normalize_domain(canonical["domain"]), "id": canonical["id"],
                "action": "already_exists", "competitors_found": 0, "competitors_pending_review": 0}
    print(json.dumps(data, ensure_ascii=False, indent=2))

    # save_startup derives this same domain from website; validate the asset key before its write can persist a row.
    asset_domain = normalize_domain(data.get("website") or "")
    slug = slugify(asset_domain)
    if asset_domain:
        _validate_asset_slug(slug)

    action, row_id, domain = save_startup(data, added_by_user_id=added_by_user_id)
    if action == "already_exists":
        return {"name": data.get("name", "unknown"), "domain": domain, "id": row_id,
                "action": action, "competitors_found": 0, "competitors_pending_review": 0}
    data["id"] = row_id  # threaded through compare_links()/save_links() below
    name    = data.get("name", "unknown")
    website = data.get("website", "")
    print(f"Startup {action}: {name}")

    result = {
        "name": name, "domain": domain, "id": row_id, "action": action,
        "competitors_found": 0, "competitors_pending_review": 0,
    }
    enrichment_errors = []

    def record_enrichment_error(stage, error):
        safe_error = _safe_enrichment_error(error)
        enrichment_errors.append({"stage": stage, "error": safe_error})
        print(f"[ingest] fiche {action}, {stage} incomplet: {safe_error}", flush=True)

    # Saving compspro is the creation boundary. Everything below is best-effort enrichment: a provider or scorer
    # failure must not turn an already-created fiche into a retryable full-ingestion error.
    try:
        updates = {}
        if archived:
            # The domain's live site is another company's now: Google's s2 favicon of the domain and any asset saved
            # under its slug by an earlier ingestion of the redirected page may be the acquirer's. Only the archived
            # page's own icon/logo, else nothing -- written even when empty, to clear a wrong one.
            flaticon_url = fetch_and_save_favicon_from_url(domain, _archived_favicon_candidate(logo_candidates))
            logo_url = fetch_and_save_real_logo(domain, extracted_logo_url, archived=True)
            updates = {"flaticon_url": flaticon_url, "favicon_bg": None, "logo_url": logo_url}
        else:
            # Favicon — displayed in graph circles
            flaticon_url = _existing_asset_url(slug)
            if not flaticon_url:
                flaticon_url = fetch_and_save_favicon(domain, website)

            # Real logo — for market maps
            logo_url = _existing_asset_url(slug, "_logo")
            if not logo_url:
                logo_url = fetch_and_save_real_logo(domain, extracted_logo_url)

        if flaticon_url:
            updates["flaticon_url"] = flaticon_url
            # Backdrop the favicon needs on the dark UI (migration 024).
            favicon_bg = favicon_tone.background_for_url(flaticon_url)
            if favicon_bg:
                updates["favicon_bg"] = favicon_bg
        if logo_url:
            updates["logo_url"] = logo_url
        if updates:
            _db_client().table("compspro").update(updates).eq("id", row_id).execute()

        print(f"Favicon: {flaticon_url or 'not found'}")
        print(f"Logo:    {logo_url or 'not found'}")
    except Exception as error:
        record_enrichment_error("assets", error)

    # Competitor scoring: the multi-question `links` scorer (competitor.compare_links,
    # four questions in both directions, rule C). The single-question "noul" Jev
    # scorer it replaced was retired on 2026-10-25. The Mistral path
    # (compare/save_competitors/explore_transitive) stays in competitor.py for
    # backfill_competitors.py but is not called from here. No review queue and no
    # transitive pass: every pool candidate is assessed directly.
    try:
        results = compare_links(data)
        if not results:
            print("No candidates found in same subsectors.")
        for r in results:
            a = r["assessment"]
            print(f"  {r['name']} → {'concurrent' if r['link_type'] else 'aucun lien'} (problème {a.get('problem', 0):.2f}, "
                  f"techno {a.get('tech_race', 0):.2f}, périmètre {a.get('scope', 0):.2f})")
        result["competitors_found"] = len(save_links(data, results))
    except Exception as error:
        record_enrichment_error("concurrents", error)

    if enrichment_errors:
        fiche_label = "créée" if action in {"created", "saved"} else "existante"
        result["enrichment_status"] = f"Fiche {fiche_label}, enrichissement incomplet"
        result["enrichment_errors"] = enrichment_errors
    return _with_funding(result, data)


async def _content_with_fallback(url: str, ingestion_queue_id: int | None = None) -> tuple[IngestContent, dict | None, bool]:
    """`_content_for_ingest(url)` with the Linkup/press safety net ingest() has always used, extracted so any other
    caller (the startup reroll pipeline -- see startup_reroll.py's content_loader) gets the same resilience against
    a blocked (403/429/WAF), empty, or redirect-looping site instead of giving up on the first failure. Shares the
    caller's open Linkup budget (linkup_fetch.open_budget()) -- without one, the Linkup attempt silently no-ops and
    this falls straight through to the press branch, same as a disabled/exhausted budget.

    Returns (content, press, owner_article): press/owner_article are None/False on the plain live-page path, kept
    only so a caller mirroring ingest()'s own press["validate"]-over-content.validate priority still can.
    """
    press = None
    owner_article = False
    try:
        content = await _content_for_ingest(url, ingestion_queue_id)
    except RedirectLimitURLError as failed:
        # A safe redirect loop is terminal unless the owner supplied the identity evidence on /review.
        import press_fallback
        domain = normalize_domain(url)
        linked = []
        if ingestion_queue_id is not None:
            try:
                linked = await asyncio.to_thread(owner_linked_news_items, ingestion_queue_id)
            except Exception as e:
                print(f"[ingest] linked articles unavailable: {type(e).__name__}: {e}", flush=True)
        if not linked:
            raise
        print(f"[ingest] {failed} -- building from the {len(linked)} article(s) it was added from")
        press = await press_fallback.build_press_input_isolated(url, domain, None, linked=linked)
        owner_article = True
        content = IngestContent(press["markdown"], [], None, source=f"press:{len(press['urls'])}",
                                 validate=press.get("validate"))
    except (ScrapeBlocked, ScrapeEmpty) as failed:
        # A refusal gets one read through Linkup's network first (bounded by its own timeout; a cancelled
        # ingest abandons the thread like _fallback_content's); an empty page has nothing more to give.
        content = (await asyncio.to_thread(_linkup_content, url, ingestion_queue_id)
                   if isinstance(failed, ScrapeBlocked) else None)
        if content is None:
            # Then the press (press_fallback.py): first the articles the owner added this site from on /review
            # (his pairing is the identity evidence), else -- for a refusal only -- a press search as before.
            # Imported here: it is only ever needed on this path.
            import press_fallback
            domain = normalize_domain(url)
            linked = []
            if ingestion_queue_id is not None:
                try:
                    linked = await asyncio.to_thread(owner_linked_news_items, ingestion_queue_id)
                except Exception as e:   # no lookup: the add behaves as it did before this path existed
                    print(f"[ingest] linked articles unavailable: {type(e).__name__}: {e}", flush=True)
            if linked:
                print(f"[ingest] {failed} -- building from the {len(linked)} article(s) it was added from")
                try:
                    press = await press_fallback.build_press_input_isolated(
                        url, domain, getattr(failed, "status", None), linked=linked)
                    owner_article = True
                except press_fallback.PressNotFound as e:
                    print(f"[ingest] {e}", flush=True)
            if press is None:
                if isinstance(failed, ScrapeEmpty):
                    raise
                print(f"[ingest] {failed} -- falling back on press coverage")
                press = await press_fallback.build_press_input_isolated(url, domain, failed.status)
            # No logo candidates or LinkedIn: none of the articles' links is the startup's own.
            content = IngestContent(press["markdown"], [], None, source=f"press:{len(press['urls'])}",
                                     validate=press.get("validate"))
    return content, press, owner_article


async def content_for_reroll(url: str) -> IngestContent:
    """`content_loader` for startup_reroll.py's build_candidate(): same shape as `_content_for_ingest` (one arg,
    one IngestContent back) but goes through `_content_with_fallback` first, so a reroll on a blocked/empty/stealth
    site gets the Linkup/press safety net instead of failing outright on the first ScrapeBlocked/ScrapeEmpty. The
    caller must have a Linkup budget open (linkup_fetch.open_budget()) for the Linkup leg to actually fire."""
    content, _press, _owner_article = await _content_with_fallback(url)
    return content


async def _refuse_probable_duplicate(ingestion_queue_id: int, domain: str) -> None:
    """Before any extraction: the /review articles waiting on this row already name an existing fiche
    (match_candidate_id) and `domain` is new -> refuse, the owner answers « C'est elle » instead."""
    try:
        fiche = await asyncio.to_thread(waiting_news_candidate, ingestion_queue_id, domain)
    except Exception as e:
        # fail-open: a duplicate guard, not a security boundary -- a read failure must not block adds
        print(f"[ingest] duplicate guard skipped for row {ingestion_queue_id}: {type(e).__name__}: {e}", flush=True)
        return
    if fiche:
        raise ValueError(f"Doublon probable de {fiche.get('name')} ({fiche.get('domain')}) déjà sur la carte : "
                         "les articles en attente désignent cette fiche. Utilisez « C'est elle » dans /review.")


async def ingest(url: str, interactive: bool = True, added_by_user_id: int | None = None, ingestion_queue_id: int | None = None) -> dict:
    """Scrape, classify, save, fetch logos, and score competitors for one startup URL.

    Reused by both the CLI entrypoint below and the Story 6.1 background worker
    (graph_app.py's _ingestion_worker, itself triggered by the web search bar's
    "Add" action via /api/ingest -- no caller awaits ingest() directly anymore).
    Raises ValueError if no startup info could be extracted from the page.
    When the site blocks the scraper (ScrapeBlocked), or a safe redirect loop occurs for an owner-added queue item with
    linked review articles, the input is built from press articles instead (press_fallback.py), and the returned dict
    gains "source": "press", "press_urls" and "press_evidence".

    added_by_user_id is the users.id of whoever submitted this URL (threaded
    through from ingestion_queue.requested_by_user_id by the background
    worker) and is only ever written to compspro.added_by_user_id on a fresh
    insert -- see storage.save_startup. None for the CLI entrypoint below,
    which has no logged-in user.

    ingestion_queue_id (also threaded through from the background worker, None
    for the CLI entrypoint) sets CURRENT_API_CALL_CONTEXT for the duration of
    this ingest so every Mistral call underneath (extract/compare)
    logs its usage/cost against the right ingestion_queue row -- see
    storage.CURRENT_API_CALL_CONTEXT and storage.log_api_call.

    Sets INTERACTIVE_REQUEST for the duration of the write-sequence part so
    competitor.py/extractor.py use the tighter interactive retry/timeout budget,
    and serializes concurrent calls for the same domain via a per-domain lock --
    scrape() itself isn't locked, since it never touches the DB.

    interactive=True is this function's default, but no live caller uses it:
    the background worker passes interactive=False (no browser is waiting on
    it, so it can afford the more patient batch budget) and so does the CLI
    entrypoint below (one-off runs would rather retry longer against a slow
    Mistral response than give up after 3 attempts). The parameter/tight
    budget stay available for a future synchronous caller.
    """

    token = INTERACTIVE_REQUEST.set(interactive)
    cost_ctx_token = CURRENT_API_CALL_CONTEXT.set({"ingestion_queue_id": ingestion_queue_id, "label": url})
    linkup_token = linkup_fetch.open_budget()
    try:
        content, press, owner_article = await _content_with_fallback(url, ingestion_queue_id)
        if content.canonical is not None:
            canonical = content.canonical
            canonical_domain = normalize_domain(canonical.get("domain") or content.redirect.final_domain)
            return {
                "name": canonical["name"],
                "domain": canonical_domain,
                "id": canonical["id"],
                "action": "already_exists",
                "competitors_found": 0,
                "competitors_pending_review": 0,
            }
        url = content.url or url
        domain = normalize_domain(url)
        lock = _domain_locks.setdefault(domain, asyncio.Lock())
        async with lock:
            if ingestion_queue_id is not None:
                await _refuse_probable_duplicate(ingestion_queue_id, domain)
            sync_task = asyncio.create_task(asyncio.to_thread(
                _ingest_sync, content.markdown, content.logo_candidates,
                content.linkedin_url, url, added_by_user_id,
                press["validate"] if press else content.validate,
                archived=content.archived, acquirer=content.acquirer,
                press_input=OWNER_ARTICLE_INPUT if owner_article else press is not None,
                canonical=(content.redirect.acquirer if content.redirect else None),
            ))
            try:
                result = await asyncio.shield(sync_task)
            except IdentityUnverified:
                # The archived page may already carry the new brand: same forward as when no old content is readable.
                check = content.redirect
                if (check and content.source.startswith("wayback:") and content.deal_acquirer is None
                        and acquired_site.forwardable(check) and check.final_domain not in _SHARED_HOSTS):
                    raise acquired_site.RebrandForward(
                        f"Le site redirige vers {check.final_domain} et son ancienne page archivée ne permet pas de "
                        "vérifier l'identité de l'entreprise.", check.final_url)
                raise
            except asyncio.CancelledError:
                # to_thread cannot be killed; keep the domain lock until its DB writes finish.
                while not sync_task.done():
                    try:
                        await asyncio.shield(sync_task)
                    except asyncio.CancelledError:
                        continue
                    except BaseException:
                        break
                if sync_task.done():
                    try:
                        sync_task.result()
                    except BaseException:
                        pass
                raise
        if press:
            # Provenance in ingestion_queue.result (no migration): domain citation or Jev confirmation.
            result = {**result, "source": "press", "press_urls": press["urls"],
                      "press_evidence": press.get("evidence", [])}
        if content.source != "live":
            result["content_source"] = content.source
        if content.former_name and acquired_site.same_company_name(result.get("name"), content.former_name["new"]):
            try:
                from funding import name_aliases
                name_aliases.save(result, {content.former_name["old"]: content.former_name["evidence_url"]},
                                  "redirect")
            except Exception as e:
                print(f"[redirect] {domain}: former name not saved ({type(e).__name__}: {e})", flush=True)
        return result
    finally:
        INTERACTIVE_REQUEST.reset(token)
        CURRENT_API_CALL_CONTEXT.reset(cost_ctx_token)
        linkup_fetch.close_budget(linkup_token)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python main.py <url>", file=sys.stderr)
        sys.exit(1)

    try:
        cli_result = asyncio.run(ingest(sys.argv[1], interactive=False))
    except ValueError as e:
        print(f"{e} Skipping.", file=sys.stderr)
        sys.exit(0)
    # Same follow-up as the background worker: 'unknown' articles naming this startup (news_rematch.py).
    try:
        import news_rematch
        news_rematch.link_for_new_startup((cli_result or {}).get("id"))
    except Exception as e:
        print(f"[news rematch] skipped: {type(e).__name__}: {e}", file=sys.stderr)
