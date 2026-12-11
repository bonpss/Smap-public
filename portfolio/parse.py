"""Deterministic HTML/JSON-LD portfolio entry parser; never executes JavaScript."""
from __future__ import annotations

import json
import re
import html as html_lib
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from funding.homonyms import registrable, norm_name
from net_security import validate_outbound_url, UnsafeURLError

_SOCIAL = {"linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com", "tiktok.com"}
_BAD_TEXT = {"learn more", "read more", "view", "website", "linkedin", "twitter", "x", "instagram", "facebook"}
_CTA_TEXT = {"view profile", "visit website", "view website", "learn more", "read more", "view more"}
_NAME_TOKENS = {"name", "company", "startup", "title", "organization", "organisation", "brand"}
_NON_NAME_TOKENS = {"category", "categories", "sector", "stage", "strategy", "type", "label"}
_BOUNDARY_TOKENS = {"metadata", "meta", "cta", "action"}
_SEMANTIC_METADATA_TOKENS = _NON_NAME_TOKENS | _BOUNDARY_TOKENS
# A news/press/blog block links articles about a company, never its own site, even inside a
# portfolio detail page whose body/card classes say "portfolio"/"company" (related-news > news-item).
_NEWS_TOKENS = {"news", "press", "blog"}
_PORTFOLIO_PATHS = frozenset({"portfolio", "companies", "our-companies", "investments", "venture", "partners"})
_NAVIGATION_PATHS = frozenset({"about", "blog", "contact", "get-investment", "investors", "list", "news",
                               "people", "perspectives"})
_VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"})


def _tokens(*values: str | None) -> set[str]:
    """Class/id/data-attr tokens used for structural card detection.

    CSS-module build tools (Next.js, etc.) mangle class names like
    ``styles.portfolioCard`` into ``style_portfolioCard__hash`` with no
    separator between the original words. Casefolding before splitting on
    non-alphanumerics glues them into one unmatched blob (``portfoliocard``),
    so split camelCase boundaries first (srone.com, 2026-12-05: 64 real
    portfolio cards parsed to 0 candidates for exactly this reason).
    """
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", " ".join(v or "" for v in values))
    return set(re.findall(r"[a-z0-9]+", text.casefold()))


def _clean(text: str) -> str:
    return " ".join((text or "").split())


def _canonical(url: str, base: str) -> str | None:
    try:
        if not isinstance(url, str) or re.search(r"[\x00-\x20\x7f]", url):
            return None
        p = urlsplit(urljoin(base, url))
        if p.scheme not in {"http", "https"} or not p.hostname or p.username or p.password:
            return None
        host = p.hostname.casefold()
        port = p.port
        if (p.scheme, port) in {("http", 80), ("https", 443)}: port = None
        return urlunsplit((p.scheme, host if port is None else f"{host}:{port}", p.path or "/", p.query, ""))
    except (ValueError, TypeError):
        return None


def _is_social(url: str) -> bool:
    return registrable(urlsplit(url).hostname or "") in _SOCIAL


def _has_literal_dot_segment(url: str) -> bool:
    path = urlsplit(url.strip()).path
    segments = [segment.casefold() for segment in path.replace("\\", "/").split("/") if segment]
    # Only reject traversal that starts from a portfolio collection route. A
    # relative ``../acme`` link may intentionally point to a holding at the
    # site root; external URLs are also allowed to retain their own paths.
    return bool(segments and segments[0] in _PORTFOLIO_PATHS
                and any(segment in {".", ".."} for segment in segments[1:]))


class _Links(HTMLParser):
    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.links: list[dict] = []
        self.stack: list[dict] = []
        self.block: list[dict[str, str]] = []
        self.jsonld: list[str] = []
        self.in_jsonld = False
        self.ancestors: list[tuple[str, dict]] = []
        self._base_seen = False
        self.name_stack: list[dict] = []

    @staticmethod
    def _structural_flags(tag: str, attrs: dict) -> tuple[bool, bool]:
        """Return (is_chrome, is_portfolio_item) from DOM semantics only."""
        role = (attrs.get("role") or "").casefold()
        # A custom element's tag name is authored semantics like a class
        # (plugandplaytechcenter.com: <pnp-startup-swipper-card class="block shrink-0">).
        tokens = _tokens(attrs.get("class"), attrs.get("id"), attrs.get("data-framer-name"),
                         tag if "-" in tag else None)
        chrome_roles = {"navigation", "contentinfo", "banner"}
        chrome_tokens = {"nav", "navbar", "navigation", "menu", "footer", "header", "breadcrumb", "cookie",
                         "category", "categories", "filter", "filters", "sector", "stage",
                         "pagination", "pager", "paginator"}
        pagination_tokens = {"pagination", "pager", "paginator", "breadcrumb"}
        item_tokens = {"card", "cell", "company", "startup", "investment", "portfolio", "holding"}
        # "company"/"startup"/"investment"/"holding" are unambiguous card signals; "card"/
        # "cell"/"portfolio" are generic enough that a real filter-nav element can also use
        # them (see the "portfolio-categories" sidebar fixture), so only the former override
        # a category/filter token collision. A filterable grid item commonly also carries its
        # own taxonomy as plain classes (e.g. "category-fintech region-brazil") alongside a
        # real "company" token (kaszek.com/companies/, 2026-12-01) -- without this, every such
        # card is wrongly dropped as "category" chrome.
        strong_item_tokens = {"company", "startup", "investment", "holding"}
        item_hits = set(tokens) & item_tokens
        # Webflow's own CMS-collection-item markup (role="listitem" paired with its
        # generated "w-dyn-item" class) identifies one real card regardless of whatever
        # custom naming the site's class authors chose (alphastar.capital: cards are
        # "ventures_list-item", an unrelated/unlisted word, but every one sits inside this
        # Webflow-generated wrapper) -- unlike a custom word, this combo is Webflow's own
        # reserved markup and never collides with filter-nav/chrome.
        is_webflow_cms_item = role == "listitem" and "w-dyn-item" in (attrs.get("class") or "").casefold()
        exclusion_hit = set(tokens) & {"category", "categories", "filter", "filters", "sector", "stage"}
        # Squarespace wraps the ENTIRE page body in a single <article id="page-regions"
        # data-regions-source="collection">, not a listing card -- the bare-tag "article"
        # rule must not swallow it, or every anchor on the page inherits the whole page's
        # text as its "scope" and the name resolver picks up the hero tagline (ggf.vc).
        is_page_wrapper = bool(attrs.get("data-regions-source"))
        is_item = (tag in {"article", "li"} and not is_page_wrapper or bool(item_hits) or is_webflow_cms_item) and not (
            bool(exclusion_hit) and not (bool(item_hits & strong_item_tokens) or is_webflow_cms_item)
        )
        # A token such as ``card-header`` or ``card-menu`` describes the card,
        # not site chrome. Explicit item semantics take priority over a token
        # collision; real chrome tags/roles remain authoritative.
        is_chrome = tag in {"nav", "header", "footer"} or role in chrome_roles
        is_chrome |= bool(set(tokens) & chrome_tokens) and not is_item
        is_chrome |= bool(set(tokens) & pagination_tokens) and not is_item
        return is_chrome, is_item

    def _link_is_candidate(self) -> bool:
        flags = [self._structural_flags(tag, attrs) for tag, attrs in self.ancestors]
        if not flags or not any(item for _, item in flags):
            return False
        if not any(chrome for chrome, _ in flags):
            return True
        # Webflow collection cards may live inside a filter form whose id is
        # chrome-like; an explicit listitem card still provides the boundary.
        explicit_listitem = any((attrs.get("role") or "").casefold() == "listitem" and item
                                for (_, attrs), (_, item) in zip(self.ancestors, flags))
        hard_chrome = any(chrome and (tag in {"nav", "header", "footer"}
                                     or (attrs.get("role") or "").casefold() in {"navigation", "contentinfo", "banner"})
                          for (tag, attrs), (chrome, _) in zip(self.ancestors, flags))
        return explicit_listitem and not hard_chrome

    def _link_is_explicitly_structured(self, tag: str, attrs: dict) -> bool:
        item_tokens = {"card", "cell", "company", "startup", "portfolio", "holding"}
        candidates = self.ancestors + [(tag, attrs)]
        for candidate_tag, candidate_attrs in candidates:
            tokens = _tokens(candidate_attrs.get("class"), candidate_attrs.get("id"),
                             candidate_attrs.get("data-framer-name"),
                             candidate_tag if "-" in candidate_tag else None)
            if tokens & item_tokens:
                return True
        return False

    def _flush_anchor(self, index: int) -> None:
        item = self.stack.pop(index)
        item["text"] = _clean(" ".join(item["text"]))
        item["name"] = self._name_from_nodes(item)
        scope = item.get("scope")
        item["context"] = _clean(item["text"] if item.get("framer_cell") else (scope["text"] if scope else item["text"]))
        self.links.append(item)

    @staticmethod
    def _name_from_nodes(item: dict) -> str:
        """Prefer a semantically named descendant over concatenated card text.

        Portfolio builders commonly put a taxonomy label and the company title
        in sibling spans inside one link. This uses those DOM semantics rather
        than a blacklist of words, so a real company named e.g. ``Capital`` is
        unaffected when it occupies the title element.
        """
        candidates = []
        boundaries = []
        if item.get("anchor_name_semantic"):
            return item["text"]
        for node in item.get("nodes", []):
            # The root anchor is the card container even when its class contains
            # ``company`` or ``name``. Only descendants can be explicit name nodes.
            if node["tag"] == "a":
                continue
            tokens = _tokens(node["attrs"].get("class"), node["attrs"].get("id"))
            text = _clean(node["text"])
            if tokens & _BOUNDARY_TOKENS and text:
                boundaries.append(text)
            if node["tag"] not in {"h1", "h2", "h3"} and (tokens & _NON_NAME_TOKENS or not tokens & _NAME_TOKENS):
                continue
            if text:
                candidates.append((len(tokens & _NAME_TOKENS), node["depth"], text))
        if candidates:
            name = max(candidates, key=lambda x: (x[0], x[1]))[2]
        else:
            name = ""
        if item.get("framer_cell") and name:
            return name
        # Some card builders put the identity in a sibling heading or image alt
        # and make the anchor text a CTA/description. Prefer that card-local
        # structural evidence over concatenated metadata, never page-wide text.
        scopes = item.get("scopes", [])
        scope_candidates = [candidate for scope in scopes
                            for candidate in scope.get("name_candidates", []) if candidate]
        text = _clean(" ".join(item.get("name_parts", []))) or item["text"]
        if scope_candidates and (not name or name.casefold() in _BAD_TEXT | _CTA_TEXT
                                 or any(candidate.casefold() in text.casefold() for candidate in scope_candidates)):
            return scope_candidates[0]
        if name:
            return name
        # Utility-class cards stack title, metadata and a hover overlay as sibling
        # children of the anchor; the first visible text-bearing child is the title.
        # A lone text-bearing wrapper (Webflow: a > div.slide-data > title + description)
        # is descended into, level by level, until the title has siblings.
        visible, skip_below = [], None
        for node in item.get("nodes", []):
            if skip_below is not None and node["depth"] > skip_below:
                continue
            skip_below = None
            if (node["attrs"].get("aria-hidden") == "true"
                    or _tokens(node["attrs"].get("class"), node["attrs"].get("id")) & _SEMANTIC_METADATA_TOKENS):
                skip_below = node["depth"]
            elif _clean(node["text"]):
                visible.append(node)
        if not item.get("direct_text"):
            for depth in sorted({node["depth"] for node in visible}):
                level = [_clean(node["text"]) for node in visible if node["depth"] == depth]
                if len(level) > 1:
                    return level[0]
        # Direct text outside semantically marked descendants is the fallback
        # for root-card anchors that do not expose a company-name element.
        plain_text = text
        text = plain_text or item["text"]
        # Some builders use an item anchor with plain name text followed by
        # semantic metadata and/or a CTA instead of a named element. Cut at the
        # first boundary while preserving legitimate company names.
        lowered = text.casefold()
        cut_at = [lowered.find(boundary.casefold()) for boundary in boundaries
                   if lowered.find(boundary.casefold()) >= 0]
        cut_at.extend(lowered.find(cta) for cta in _CTA_TEXT if lowered.find(cta) > 0)
        return text[:min(cut_at)].rstrip() if cut_at else text

    def _close_node_stacks(self, tag: str) -> None:
        for anchor in self.stack:
            matching = next((i for i in range(len(anchor["node_stack"]) - 1, -1, -1)
                             if anchor["node_stack"][i]["tag"] == tag), None)
            if matching is not None:
                del anchor["node_stack"][matching:]

    def _close_anchors_at_or_below(self, depth: int) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index]["depth"] >= depth:
                self._flush_anchor(index)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        base_href = a.get("href")
        if tag == "base" and base_href and not self._base_seen:
            resolved = _canonical(base_href, self.base)
            if resolved:
                self.base = resolved
                self._base_seen = True
        if tag == "script" and (a.get("type") or "").split(";", 1)[0].strip().lower() == "application/ld+json": self.in_jsonld = True
        if tag == "a":
            # HTML does not permit nested anchors. Treat a new anchor as the
            # implicit close of any malformed predecessor, preserving both
            # links instead of assigning the later label to the first URL.
            while self.stack:
                self._flush_anchor(len(self.stack) - 1)
            scope = next((block for block in reversed(self.block) if block["item"]), None)
            anchor_tokens = _tokens(a.get("class"), a.get("id"))
            framer_cell = "cell" in _tokens(a.get("data-framer-name"))
            self.stack.append({"href": _canonical(a.get("href") or "", self.base), "raw_href": a.get("href") or "", "text": [], "context": [],
                               "block_level": len(self.block), "candidate":
                               (self._link_is_candidate() or self._structural_flags(tag, a)[1]
                                # Squarespace's own markup for a clickable image tile (logo-wall
                                # portfolio grids, e.g. ggf.vc): no item-class ancestor exists, but
                                # this attribute is unambiguous evidence the image is a link, not chrome.
                                or "data-sqsp-image-block-link" in a)
                               # html/body theme-config classes (Squarespace stuffs global style
                               # toggles like "tweak-blog-..." there) are not a real news/press
                               # container boundary; only local ancestors count.
                               and not any(_tokens(at.get("class"), at.get("id")) & _NEWS_TOKENS
                                   for t, at in self.ancestors + [(tag, a)] if t not in {"html", "body"}),
                               "depth": len(self.ancestors), "scope": scope,
                               "scopes": [scope] if scope else [], "nodes": [], "node_stack": [],
                               "name_parts": [], "structured": self._link_is_explicitly_structured(tag, a),
                               "framer_cell": framer_cell,
                               "anchor_name_semantic": bool(anchor_tokens & _NAME_TOKENS
                                                               and "card" not in anchor_tokens
                                                               and not anchor_tokens & _NON_NAME_TOKENS)})
        self.ancestors.append((tag, a))
        if tag != "a":
            tokens = _tokens(a.get("class"), a.get("id"))
            if (tag in {"h1", "h2", "h3"}
                    or (tokens & _NAME_TOKENS and not tokens & _NON_NAME_TOKENS)):
                self.name_stack.append({"text": "", "depth": len(self.ancestors)})
        if self.stack:
            for anchor in self.stack:
                node = {"tag": tag, "attrs": a, "text": "", "depth": len(self.ancestors),
                        "child": len(anchor["node_stack"]) == 1}
                anchor["nodes"].append(node)
                if tag not in _VOID_TAGS:  # never closed, so they would swallow later siblings
                    anchor["node_stack"].append(node)
        if tag in {"article", "li", "section", "div"}:
            is_chrome, is_item = self._structural_flags(tag, a)
            self.block.append({"text": "", "tag": tag, "attrs": a, "item": is_item and not is_chrome,
                                "name_candidates": []})
            if self.block[-1]["item"]:
                for anchor in self.stack:
                    anchor["scopes"].append(self.block[-1])
        # logo-only cards (gigascale.com: empty anchor + sibling <img alt="Estes Energy">) name the company in alt
        if tag == "img" and _clean(a.get("alt") or ""):
            # Pick the outermost item block, matching the same block an anchor's
            # own scope resolved to when it opened (reversed() would instead pick
            # an inner wrapper div that only looks item-like due to a generic
            # token like "portfolio" in its own class, e.g. "portfolioContent").
            item_block = next((block for block in self.block if block["item"]), None)
            if item_block is not None:
                item_block["name_candidates"].append(re.sub(r"\s+(?:company\s+)?logo$", "", _clean(a["alt"]), flags=re.I))
    def handle_data(self, data):
        if self.in_jsonld: self.jsonld.append(data); return
        for node in self.name_stack:
            node["text"] += " " + data
        for anchor in self.stack:
            anchor["text"].append(data)
            anchor["direct_text"] = anchor.get("direct_text") or (len(anchor["node_stack"]) == 1 and bool(data.strip()))
            tokens = set()
            for node in anchor["node_stack"]:
                tokens.update(_tokens(node["attrs"].get("class"), node["attrs"].get("id")))
            if not tokens & _SEMANTIC_METADATA_TOKENS:
                anchor["name_parts"].append(data)
        for anchor in self.stack:
            for node in anchor["node_stack"]: node["text"] += " " + data
        item_block = next((block for block in reversed(self.block) if block["item"]), None)
        if item_block is not None:
            item_block["text"] += " " + data
    def handle_endtag(self, tag):
        if tag == "script" and self.in_jsonld: self.in_jsonld = False
        if tag == "a" and self.stack:
            self._flush_anchor(len(self.stack) - 1)
        self._close_node_stacks(tag)
        if not self.ancestors:
            return
        matching = next((i for i in range(len(self.ancestors) - 1, -1, -1)
                         if self.ancestors[i][0] == tag), None)
        if matching is None:
            return
        self._close_anchors_at_or_below(matching)
        removed = self.ancestors[matching:]
        # Name-tagged descendants (e.g. a sibling heading carrying a
        # ``name``/``company`` class) are attached to the nearest enclosing
        # item-level block regardless of which anchor, if any, they sit in.
        # This lets an anchor whose own text is a bare CTA phrase recover the
        # real name from elsewhere in the same card.
        closing = [node for node in self.name_stack if node["depth"] >= matching + 1]
        if closing:
            item_block = next((block for block in reversed(self.block) if block["item"]), None)
            if item_block is not None:
                for node in closing:
                    text = _clean(node["text"])
                    if text:
                        item_block["name_candidates"].append(text)
            self.name_stack = [node for node in self.name_stack if node["depth"] < matching + 1]
        for removed_tag, _ in reversed(removed):
            if removed_tag in {"article", "li", "section", "div"} and self.block:
                context = _clean(self.block[-1]["text"])
                for item in self.links:
                    if item.get("scope") is self.block[-1]:
                        if not item.get("framer_cell"):
                            item["context"] = context
                        lowered = (item.get("name") or "").casefold()
                        if ((not lowered or lowered in _CTA_TEXT or lowered in _BAD_TEXT) and item.get("href")
                                and _same_site_html_link_allowed(item["href"], self.base, structured=False,
                                                                  raw_url=item.get("raw_href", ""))):
                            fallback = next((c for c in self.block[-1]["name_candidates"] if c), None)
                            if fallback:
                                item["name"] = fallback
                self.block.pop()
        del self.ancestors[matching:]

    def close(self):
        self._close_anchors_at_or_below(-1)
        super().close()

def page_links(html: bytes, page_url: str) -> list[str]:
    parser = _Links(page_url)
    parser.feed(html.decode("utf-8", "replace"))
    parser.close()
    return sorted({x["href"] for x in parser.links if x.get("href")})


_ROLE_KEYS = {"author", "publisher", "funder", "funding", "sponsor", "contributor"}
_FUND_TYPES = {"fund", "investmentfund", "venturefund", "privateequityfirm", "investmentcompany"}
_FUND_NAME = re.compile(r"\b(?:fund|funds|venture|ventures|capital|partner|partners|investment|investments)\b", re.I)


def _json_nodes(value, role=False):
    if isinstance(value, dict):
        yield value, role
        for key, child in value.items():
            yield from _json_nodes(child, role or key.casefold() in _ROLE_KEYS)
    elif isinstance(value, list):
        for child in value: yield from _json_nodes(child, role)


def _same_site_host(a: str, b: str) -> bool:
    """Treat HTTP/HTTPS and explicit www/bare aliases as the same site."""
    def key(url: str):
        parsed = urlsplit(url)
        scheme = parsed.scheme.casefold()
        if scheme not in {"http", "https"}:
            return None
        host = (parsed.hostname or "").casefold()
        if not host:
            return None
        if host.startswith("www."):
            host = host[4:]
        port = parsed.port
        if (scheme, port) in {("http", 80), ("https", 443)}:
            port = None
        return host, port
    try:
        return key(a) == key(b)
    except ValueError:
        return False


def _same_site_html_link_allowed(url: str, page_url: str, *, structured: bool, raw_url: str = "") -> bool:
    """Fail closed for same-site links unless their path identifies a holding.

    A same-site link is ambiguous on portfolio pages: navigation and CTA links
    often sit inside markup that otherwise resembles a card.  Explicit card
    semantics may admit a site-specific detail path, but never a root page or
    known navigation path.  External card links remain valid candidates.
    """
    if not _same_site_host(url, page_url):
        return True
    if raw_url and _has_literal_dot_segment(raw_url):
        return False
    path = urlsplit(url).path
    for _ in range(8):
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    else:
        return False
    segments = [segment.casefold() for segment in path.replace("\\", "/").split("/") if segment]
    if any(segment in {".", ".."} for segment in segments):
        return False
    if not segments or segments[0] in _NAVIGATION_PATHS:
        return False
    if segments[0] in _PORTFOLIO_PATHS:
        return len(segments) >= 2
    return structured


def _json_entries(raw: str, page_url: str, site_url: str | None = None) -> list[dict]:
    site_url = site_url or page_url
    try: data = json.loads(raw)
    except (ValueError, TypeError): return []
    out = []
    for node, role in _json_nodes(data):
        if role:
            continue
        typ = node.get("@type", "")
        type_values = typ if isinstance(typ, (list, tuple)) else []
        types = {typ} if isinstance(typ, str) else {item for item in type_values if isinstance(item, str)}
        types = {item.rsplit("/", 1)[-1] for item in types}
        if not types & {"Organization", "Corporation", "Company", "Brand", "SoftwareApplication"}: continue
        name = _clean(str(node.get("name", "")))
        url = _canonical(node.get("url") or "", page_url)
        url_host = urlsplit(url).hostname if url else None
        if (types & _FUND_TYPES or _FUND_NAME.search(name) or re.search(r"\b(?:author|publisher)\b", name, re.I)
                or not url or not url_host or _same_site_host(url, site_url)):
            continue
        if name and len(name) <= 200 and name.casefold() not in _BAD_TEXT:
            out.append({"name": name, "startup_url": url, "evidence_quote": name, "context": name})
    return out


def parse_portfolio_page(html: str | bytes, page_url: str) -> list[dict]:
    """Return stable entries with ``name``, optional ``startup_url`` and source context."""
    parser = _Links(page_url)
    parser.feed(html.decode("utf-8", "replace") if isinstance(html, bytes) else html)
    parser.close()
    entries = []
    # FacetWP renders company identity in a JSON attribute, not in an anchor.
    if (urlsplit(page_url).hostname or "").removeprefix("www.") == "gaingels.com":
        for raw in re.findall(r'\bdata-company\s*=\s*([\'\"])(.*?)\1',
                              html.decode("utf-8", "replace") if isinstance(html, bytes) else html,
                              re.S | re.I):
            try:
                data = json.loads(html_lib.unescape(raw[1]))
                if not isinstance(data, dict):
                    continue
                name = data.get("title")
                website = data.get("website")
                if not isinstance(name, str) or not 0 < len(_clean(name)) <= 200 or not isinstance(website, str):
                    continue
                url = _canonical(website, page_url)
                if not url or _same_site_host(url, page_url) or _is_social(url):
                    continue
                validate_outbound_url(url)
                entries.append({"name": _clean(name), "startup_url": url,
                                "evidence_quote": _clean(name), "context": _clean(name)})
            except (ValueError, TypeError, UnsafeURLError):
                continue
    for item in parser.links:
        name = item.get("name") or item["text"]
        url = item.get("href")
        # HTML portfolio pages mix candidate cards with site chrome and taxonomy filters.
        # Keep only links with an item-like ancestor and reject chrome ancestors;
        # this is structural and deliberately does not blacklist company names.
        # CTA text is not identity evidence; only an empty link in a card is URL-only.
        url_only = not name
        raw_name = item["text"].casefold()
        if (not item.get("candidate") or not url or name.casefold() in _BAD_TEXT | _CTA_TEXT
                or (_same_site_host(url, page_url) and raw_name in _BAD_TEXT | _CTA_TEXT
                    and not (name.casefold() not in _BAD_TEXT | _CTA_TEXT
                             and _same_site_html_link_allowed(url, page_url, structured=False,
                                                               raw_url=item.get("raw_href", ""))))
                or (not url_only and len(name) > 200)
                or (url_only and _same_site_host(url, page_url))
                or (name and re.fullmatch(r"\d+", name) and _same_site_host(url, page_url)
                    and not (raw_name in _BAD_TEXT | _CTA_TEXT and raw_name != name.casefold()
                             and _same_site_html_link_allowed(url, page_url, structured=False,
                                                               raw_url=item.get("raw_href", ""))))
                or not _same_site_html_link_allowed(url, page_url, structured=item.get("structured", False),
                                                     raw_url=item.get("raw_href", ""))
                or _is_social(url)):
            continue
        # Ignore image/logo files and navigational links. A startup link is external or named like a company.
        path = urlsplit(url).path.casefold()
        if re.search(r"\.(?:svg|png|jpe?g|gif|webp|ico)(?:$|\?)", path): continue
        if name and registrable(urlsplit(url).hostname or "") == registrable(urlsplit(page_url).hostname or "") and name.casefold() in {"portfolio", "companies", "investments", "home"}: continue
        if url_only:
            try:
                validate_outbound_url(url)
            except (UnsafeURLError, ValueError):
                continue
            entries.append({"name": None, "url_only": True, "startup_url": url,
                            "evidence_quote": item["context"] or url, "context": item["context"] or url})
        else:
            entries.append({"name": name, "startup_url": url, "evidence_quote": item["context"] or name,
                            "context": item["context"] or name})
    entries.extend(x for raw in parser.jsonld for x in _json_entries(raw, parser.base, page_url))
    unique = {}
    for entry in entries:
        key = (entry.get("startup_url") or "", norm_name(entry.get("name") or ""))
        if key not in unique: unique[key] = entry
        else:
            # Prefer the richer citation, retaining first-seen order otherwise.
            if len(entry["evidence_quote"]) > len(unique[key]["evidence_quote"]): unique[key] = entry
    return sorted(unique.values(), key=lambda x: (norm_name(x.get("name") or ""), x.get("startup_url") or ""))
