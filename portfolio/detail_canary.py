"""Read-only, bounded enrichment of an explicit portfolio-canary sample."""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

import net_security
from funding.homonyms import registrable

@dataclass(frozen=True)
class DetailLimits:
    max_pages: int = 10
    max_bytes: int = 512 * 1024
    max_redirects: int = 4
    max_requests: int = 10
    dns_timeout: float = 2.0

_SOCIAL = {"linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com", "tiktok.com"}
_BAD_WORDS = {
    "team", "news", "strategy", "contact", "about-fund", "investments",
    "navigation", "nav", "social", "asset",
}
_WEBSITE_LABEL = re.compile(r"^(?:(?:official|company|our|visit|view)\s+)*(?:website|site)$", re.I)
# Keep this deliberately narrower than a general URL parser: visible text must be
# a hostname (not a URL, path, or arbitrary external-link copy).
_DOMAIN_LIKE_TEXT = re.compile(
    r"^(?:www\.)?(?:[^\W_](?:[\w-]{0,61}[^\W_])?\.)+[^\W_]{2,63}\.?$", re.I
)
_ABSOLUTE_URL_TEXT = re.compile(r"https?://[^\s]+$", re.I)
_LABELED_WEBSITE = re.compile(
    r"^(?:(?:official|company|our|visit|view)\s+)*(?:website|site)\s+"
    r"(?:www\.)?(?:[^\W_](?:[\w-]{0,61}[^\W_])?\.)+[^\W_]{2,63}\.?$", re.I
)
_MAX_WEBSITE_VALIDATIONS = 32


class DetailError(ValueError):
    pass


def _idna_hostname(host: str) -> str:
    host = host.rstrip(".").casefold()
    if not host or ":" in host:  # IPv6 literals are not IDNA hostnames.
        return host
    try:
        return host.encode("idna").decode("ascii").casefold()
    except UnicodeError as exc:
        raise ValueError("unsafe URL") from exc


def _url(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("unsafe URL")
    parsed = urlsplit(value.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("unsafe URL")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("unsafe URL") from exc
    scheme = parsed.scheme.lower()
    if (scheme, port) in {("http", 80), ("https", 443)}:
        port = None
    host = _idna_hostname(parsed.hostname)
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    return urlunsplit((scheme, netloc, parsed.path or "/", parsed.query, ""))


def _same_site(a: str, b: str) -> bool:
    def host(value: str):
        parsed = urlsplit(value)
        name = _idna_hostname(parsed.hostname or "")
        return name[4:] if name.startswith("www.") else name
    return host(a) == host(b) and bool(host(a))


def _same_detail_origin(a: str, b: str) -> bool:
    """Whether a detail response stayed on the exact canonical origin.

    Detail redirects deliberately do not treat ``www.`` and bare hosts as
    interchangeable. Scheme and effective port are part of the origin too.
    ``_url`` has already normalized default ports before this is called.
    """
    left, right = urlsplit(a), urlsplit(b)
    return (
        left.scheme.casefold() == right.scheme.casefold()
        and (left.hostname or "").casefold() == (right.hostname or "").casefold()
        and left.port == right.port
        and bool(left.hostname)
        and bool(right.hostname)
    )


def _registrable_host(url: str) -> str:
    return registrable(_normalized_hostname(urlsplit(url).hostname or ""))


def _normalized_hostname(host: str) -> str:
    host = _idna_hostname(host)
    return host[4:] if host.startswith("www.") else host


def _visible_domain_matches_href(visible: str, target: str) -> bool:
    """Require a visible domain claim to equal the href's normalized host.

    The only equivalence allowed here is the explicit presentation-only
    ``www.`` normalization in ``_normalized_hostname``.  Registrable-domain
    comparison is intentionally not used: incomplete PSL data must never make
    unrelated tenants or subdomains look like the claimed host.
    """
    visible_host = _normalized_hostname(visible)
    target_host = _normalized_hostname(urlsplit(target).hostname or "")
    return visible_host == target_host


def _allowed_website(url: str, detail_url: str, context: str) -> bool:
    # Exclude only this detail host (including its explicit www/bare alias).
    # A partial PSL result such as ``github.io`` or ``blogspot.com`` must not
    # make unrelated hosted tenants look like the detail site.
    if _same_site(url, detail_url) or _registrable_host(url) in _SOCIAL:
        return False
    segments = {part.casefold() for part in urlsplit(url).path.replace("\\", "/").split("/") if part}
    context_words = set(re.findall(r"[a-z0-9]+", context.casefold()))
    return not segments.intersection(_BAD_WORDS) and not context_words.intersection(_BAD_WORDS)


def _strip_decorations(text: str) -> str:
    """Drop edge arrow/symbol glyphs (e.g. ``example.com ↗``); letters and digits are never stripped."""
    def decorative(char: str) -> bool:
        return char.isspace() or char in "\ufe0e\ufe0f" or unicodedata.category(char) in {"Sm", "So", "Pi", "Pf"}
    start, end = 0, len(text)
    while start < end and decorative(text[start]):
        start += 1
    while end > start and decorative(text[end - 1]):
        end -= 1
    return text[start:end]


def _context_attr(value: object) -> str:
    return value if isinstance(value, str) else ""


class _WebsiteLinks(HTMLParser):
    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.ancestors: list[tuple[str, dict[str, str]]] = []
        self.active: dict | None = None
        self.links: list[tuple[str, str, str, str]] = []  # href, text, context, anchor's own class/id

    def _context_ancestors(self):
        boundary = max((index for index, (tag, _) in enumerate(self.ancestors)
                        if tag in {"main", "article"}), default=0)
        return self.ancestors[boundary:]

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and self.active is None:
            # Ignore page chrome inherited by the content, but keep local guards.
            context = []
            for ancestor_tag, ancestor_attrs in self._context_ancestors():
                context.extend([ancestor_tag, _context_attr(ancestor_attrs.get("class")),
                                _context_attr(ancestor_attrs.get("id"))])
            self.active = {"href": attrs.get("href", ""), "text": [], "context": context,
                           "own": (_context_attr(attrs.get("class")) + " " + _context_attr(attrs.get("id"))).split()}
        elif self.active is not None:
            self.active["context"].extend((_context_attr(attrs.get("class")) + " " +
                                            _context_attr(attrs.get("id"))).split())
        self.ancestors.append((tag, attrs))

    def handle_data(self, data):
        if self.active is not None:
            self.active["text"].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.active is not None:
            text = " ".join(" ".join(self.active["text"]).split())
            context = " ".join(self.active["context"] + [x[0] for x in self._context_ancestors()])
            self.links.append((self.active["href"], text, context, " ".join(self.active["own"])))
            self.active = None
        matching = next((i for i in range(len(self.ancestors) - 1, -1, -1)
                         if self.ancestors[i][0] == tag), None)
        if matching is not None:
            self.ancestors = self.ancestors[:matching]


def extract_external_website(html: bytes | str, detail_url: str, *, dns_timeout: float | None = None,
                               known_name: str | None = None) -> str | None:
    """Return one conservative external Website anchor, or None.

    ``known_name`` is the candidate's own name, already extracted from the
    fund's listing page by the caller (see ``ingest_runner._resolve_internal_
    candidates``) -- never derived from this page. It unlocks exactly one
    narrow fallback below; omitting it (the default) preserves this
    function's original behavior byte-for-byte.
    """
    base = _url(detail_url)
    parser = _WebsiteLinks(base)
    parser.feed(html.decode("utf-8", "replace") if isinstance(html, bytes) else html)
    validations = 0
    name_words = (set(re.findall(r"[a-z0-9]+", known_name.casefold())) if known_name else set())
    named_candidate = None
    for raw_href, text, context, own in parser.links:
        domain_text = None
        if _DOMAIN_LIKE_TEXT.fullmatch(_strip_decorations(text)):
            domain_text = _strip_decorations(text)
        elif _LABELED_WEBSITE.fullmatch(text):
            domain_text = text.rsplit(None, 1)[-1]
        elif _ABSOLUTE_URL_TEXT.fullmatch(text):
            try:
                visible_url = urlsplit(text)
                if visible_url.path not in {"", "/"} or visible_url.query or visible_url.fragment:
                    continue
                _url(text)
                domain_text = visible_url.hostname
            except (TypeError, UnicodeError, ValueError):
                continue
        elif not _WEBSITE_LABEL.fullmatch(text):
            # No text cue at all (e.g. a CTA button reading "Discover Acme", not
            # "Website"/a bare domain) -- stays untrusted UNLESS the text names the
            # already-known candidate by name (a real "Discover <OurPortfolioCo>"
            # CTA, not a generic "Read more"/news-article link, which never happens
            # to repeat the exact company name verbatim). One such hit is still not
            # returned immediately: a page can have several name-bearing links
            # (e.g. duplicated "Discover X" + a social share also mentioning X), so
            # only act once no labeled match exists anywhere and at most one such
            # name-bearing candidate was found (ambiguity keeps the None result).
            if name_words and name_words <= set(re.findall(r"[a-z0-9]+", text.casefold())):
                try:
                    target = _url(urljoin(base, raw_href))
                except ValueError:
                    continue
                if _allowed_website(target, base, f"{context} {own}"):
                    if named_candidate is not None and named_candidate != target:
                        named_candidate = False  # more than one distinct hit: stay ambiguous
                    elif named_candidate is None:
                        named_candidate = target
            continue
        try:
            target = _url(urljoin(base, raw_href))
        except ValueError:
            continue
        if domain_text is not None and not _visible_domain_matches_href(domain_text, target):
            continue
        # A link whose visible text is its own verified hostname is not menu chrome, whatever
        # its styling class says (plugandplaytechcenter.com: <a class="nav-link">https://www.airalo.com</a>).
        if _allowed_website(target, base, context if domain_text is not None else f"{context} {own}"):
            if validations >= _MAX_WEBSITE_VALIDATIONS:
                break
            validations += 1
            try:
                # This performs both syntax validation and DNS resolution. It
                # validates only accepted Website candidates; it never fetches
                # the linked site, so detail fetches remain the sole HTTP I/O.
                if dns_timeout is None:
                    net_security.assert_safe_url(target)
                else:
                    net_security.assert_safe_url_with_timeout(target, dns_timeout=dns_timeout)
            except Exception:
                continue
            return target
    if named_candidate:
        try:
            if dns_timeout is None:
                net_security.assert_safe_url(named_candidate)
            else:
                net_security.assert_safe_url_with_timeout(named_candidate, dns_timeout=dns_timeout)
            return named_candidate
        except Exception:
            return None
    return None


def _default_fetch(url: str, limits: DetailLimits) -> dict:
    from portfolio.crawl import fund_page_get
    response = fund_page_get(url, max_bytes=limits.max_bytes, timeout=15, max_redirects=limits.max_redirects)
    return {"status": response.status_code, "body": response.content, "url": response.url,
            "redirects": getattr(response, "redirects", 0)}


def _load(path: str | Path, max_input_bytes: int) -> dict:
    with Path(path).open("rb") as handle:
        raw = handle.read(max_input_bytes + 1)
    if len(raw) > max_input_bytes:
        raise DetailError("input exceeds max-input-bytes")
    try:
        value = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise DetailError("invalid portfolio-canary JSON") from exc
    if not isinstance(value, dict) or not isinstance(value.get("funds"), list):
        raise DetailError("portfolio-canary JSON must contain funds list")
    return value


def _atomic_json(path: Path, value: dict, max_bytes: int) -> None:
    payload = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
    if len(payload) > max_bytes:
        raise DetailError("report exceeds max-artifact-bytes")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def run(input_path: str | Path, output_path: str | Path, *, max_candidates: int = 10,
        max_requests: int | None = None, max_input_bytes: int = 1 * 1024 * 1024,
        max_artifact_bytes: int = 5 * 1024 * 1024, limits: DetailLimits | None = None,
        fetch=None) -> dict:
    if max_candidates < 0 or max_input_bytes <= 0 or max_artifact_bytes <= 0:
        raise ValueError("detail limits are invalid")
    input_path = Path(input_path)
    output_path = Path(output_path)
    if input_path.resolve(strict=False) == output_path.resolve(strict=False):
        raise DetailError("input and output paths must differ")
    limits = limits or DetailLimits()
    request_budget = limits.max_requests if max_requests is None else max_requests
    if min(limits.max_pages, limits.max_bytes, limits.max_redirects, request_budget) < 0:
        raise ValueError("detail limits must be non-negative")
    data = _load(input_path, max_input_bytes)
    selected = []
    for fund in data["funds"]:
        if not isinstance(fund, dict) or not isinstance(fund.get("candidates", []), list):
            continue
        for candidate in fund.get("candidates", []):
            if len(selected) >= max_candidates:
                break
            if (isinstance(candidate, dict) and isinstance(candidate.get("startup_url"), str)
                    and candidate.get("url_only") is not True):
                selected.append((fund, copy.deepcopy(candidate)))
        if len(selected) >= max_candidates:
            break
    results = []
    remaining_pages, remaining_bytes = limits.max_pages, limits.max_bytes
    remaining_requests, remaining_redirects = request_budget, limits.max_redirects
    redirects_used = 0
    redirect_budget_failed = False
    fetch = fetch or _default_fetch
    for fund, candidate in selected:
        detail_url = candidate["startup_url"]
        result = {"candidate": candidate, "detail_url": detail_url,
                  "external_website": None, "redirects": 0, "errors": []}
        # A zero configured redirect limit still permits a request with no
        # redirects. A fetch that fails after consuming redirects exhausts the
        # shared budget for later candidates, even if its counter overshot the
        # configured cap while discovering the limit.
        if (min(remaining_pages, remaining_bytes, remaining_requests) <= 0
                or redirect_budget_failed):
            result["errors"] = [{"error": "BudgetExhausted"}]
            results.append(result)
            continue
        safe_detail = None
        raw = None
        stage = "url"
        try:
            safe_detail = _url(detail_url)
            net_security.validate_outbound_url(safe_detail)
            request_limits = DetailLimits(max_pages=min(1, remaining_pages),
                                           max_bytes=remaining_bytes,
                                           max_redirects=remaining_redirects, max_requests=1)
            remaining_requests -= 1
            remaining_pages -= 1
            stage = "fetch"
            raw = fetch(safe_detail, request_limits)
            redirects = raw.get("redirects", raw.get("redirect_count", 0))
            if isinstance(redirects, bool) or not isinstance(redirects, int) or redirects < 0:
                raise ValueError("invalid redirect count")
            if redirects > remaining_redirects:
                raise net_security.UnsafeURLError("redirect budget exhausted", redirects=redirects)
            result["redirects"] = redirects
            remaining_redirects -= redirects
            redirects_used += redirects
            body = raw.get("body", b"")
            if isinstance(body, str): body = body.encode()
            if not isinstance(body, (bytes, bytearray)) or len(body) > remaining_bytes:
                remaining_bytes = 0
                result["errors"] = [{"error": "ByteBudgetExceeded"}]
            else:
                remaining_bytes -= len(body)
                stage = "redirect"
                final = _url(raw.get("url") or safe_detail)
                net_security.validate_outbound_url(final)
                if not _same_detail_origin(final, safe_detail):
                    result["errors"] = [{"error": "UnsafeRedirect"}]
                elif int(raw.get("status", 0)) != 200:
                    result["errors"] = [{"error": "HTTPStatus", "status": int(raw.get("status", 0))}]
                else:
                    result["external_website"] = extract_external_website(
                        bytes(body), final, dns_timeout=limits.dns_timeout,
                        known_name=candidate.get("name") if isinstance(candidate.get("name"), str) else None
                    )
        except Exception as exc:
            redirects = getattr(exc, "redirects", 0)
            if isinstance(redirects, int) and not isinstance(redirects, bool) and redirects >= 0:
                result["redirects"] = redirects
                remaining_redirects -= redirects
                redirects_used += redirects
                if redirects > 0:
                    redirect_budget_failed = True
            unsafe_error = getattr(net_security, "UnsafeURLError", ValueError)
            if isinstance(exc, unsafe_error):
                error = "UnsafeRedirect" if stage == "redirect" or redirects > 0 else "UnsafeURL"
            elif isinstance(exc, ValueError) and stage == "url":
                error = "UnsafeURL"
            elif isinstance(exc, ValueError) and stage == "redirect":
                error = "UnsafeRedirect"
            else:
                error = type(exc).__name__
            result["errors"] = [{"error": error}]
        results.append(result)
    report = {"schema_version": 1, "summary": {"selected": len(selected),
              "requests": request_budget - remaining_requests, "bytes": limits.max_bytes - remaining_bytes,
              "redirects": redirects_used,
              "successful": sum(bool(x["external_website"]) for x in results),
              "errors": sum(bool(x["errors"]) for x in results)}, "results": results}
    _atomic_json(output_path, report, max_artifact_bytes)
    return report


def build_parser():
    parser = argparse.ArgumentParser(description="Bounded read-only portfolio detail enrichment canary")
    parser.add_argument("--input", required=True, help="portfolio-canary JSON")
    parser.add_argument("--output", required=True, help="separate local JSON report")
    parser.add_argument("--max-candidates", type=int, default=10)
    parser.add_argument("--max-pages", type=int, default=10)
    parser.add_argument("--max-bytes", type=int, default=512 * 1024)
    parser.add_argument("--max-requests", type=int, default=10)
    parser.add_argument("--max-redirects", type=int, default=4)
    parser.add_argument("--max-input-bytes", type=int, default=1 * 1024 * 1024)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        report = run(args.input, args.output, max_candidates=args.max_candidates,
                     max_requests=args.max_requests, max_input_bytes=args.max_input_bytes,
                     limits=DetailLimits(args.max_pages, args.max_bytes, args.max_redirects, args.max_requests))
    except (DetailError, ValueError, OSError) as exc:
        print(f"detail-canary: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report["summary"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
