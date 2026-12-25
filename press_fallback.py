"""A startup whose website refuses the scraper, built from press articles about it instead (Julien, 2026-10-15).

main.ingest() calls the isolated build_press_input_isolated() only when scrape() raised main.ScrapeBlocked -- the site answered 401/403/429
to both the light fetch (after its retries, the last one as an honest client) and the browser. Everything else (an
unsafe URL, a DNS failure, a page with nothing to extract) fails exactly as before.

Where the articles come from, free sources only:
  (a) the app's own daily watch (news_items), searched by the domain and its stem;
  (b) Google News RSS, searched for the exact domain in quotes, then the quoted stem, in two editions -- French and
      US English, French first for a .fr domain (French press covers French startups; the English "wavo" search was
      a microphone and a rap album). Results are deduplicated across editions.
Each candidate is read through news_facts' PageReader -- plain HTTP with the SSRF guard and the size ceiling, a
headless Chromium for a Google News relay link or a Cloudflare challenge (relay_reader.py).

Reading order (the read budget is small): first the articles whose TITLE makes the company its subject -- the
stem as a whole word at the start of the title or followed by an action verb ("Wavo lève 10 millions",
"Trent AI raises") --, then the other titles naming it, then what only the domain search returned. Unread: a
stem-search result or a watch row whose title does not name the company as a whole word ("entrepreneuriat"), and
an obvious product/music title ("Joby Wavo Pod review") the domain search did not return.

Identity rule -- an article is kept when:
  (a) it cites the EXACT domain, written in its text ("trent.ai") or linked (https://trent.ai/...); no model call;
  (b) otherwise, when its title names the company (stem as a whole word), Jev answers ONE closed question --
      "is this article about the company whose website is <domain>?" -- from the title, the publisher, an excerpt
      around the name, and the site's own <title> + meta description (read as an honest client; "(unreadable)"
      when the site refuses that too). Kept at JEV_MIN or above; at most MAX_JEV_CALLS questions per ingestion.
French press rarely writes or links the domain (Maddyness on Wavo, 2026-10-13), which is what (b) is for.

Julien's decisions: one article is enough; the fiche is shown normally (no badge, no migration); the site is never
re-scraped automatically later. The provenance rides in ingestion_queue.result ("source": "press", "press_urls",
and "press_evidence": which rule kept each article).

Nothing here imports funding/ (its requirements are not prod's). The Jev question is the only model call besides
the normal extraction main._ingest_sync runs on the markdown built here; pipeline_v3 and typesafe_sdk are imported
lazily, on the first question.
"""
import asyncio
import html as html_lib
import multiprocessing
import os
import re
import signal
import time
import weakref
from urllib.parse import quote, urljoin, urlsplit

import linkup_search
import net_security
import news
import news_facts
import storage
from funding.sources import gn_decode

# Articles kept, pages read, and how long the whole search may take. The isolated press worker is killed at this
# deadline, including a synchronous Chromium bootstrap/read that cannot be cancelled as a thread. Discovery also
# checks this absolute deadline before starting research, reads or Jev questions.
MAX_ARTICLES = 3
MAX_READS = 8
DEADLINE_S = 180
BROWSER_BUDGET_S = 120
# Jev's identity question (rule b). 0.7 is site_finder.JEV_MIN, the bar the app already uses for "this site is
# that company's" with the site's own title in the state; here the user typed the domain himself and the
# extracted name must still match the stem afterwards (name_matches_domain), so the stricter 0.9 of an
# unattended auto-add is not needed. At most MAX_JEV_CALLS questions per ingestion: MAX_ARTICLES plus one miss.
JEV_MIN = 0.7
MAX_JEV_CALLS = 4
JEV_EXCERPT_CHARS = 700
# A read that is a block page served with 200 (Akamai's "Access Denied" on lesechos.fr through the browser,
# 2026-10-15): a short text carrying one of these is not an article. Same markers as main.BLOCKING_MARKERS.
BLOCK_PAGE_MAX_CHARS = 1500
_BLOCK_MARKERS = ("access denied", "you don't have permission", "verify you are human", "checking your browser",
                  "are you a robot", "unusual traffic", "enable javascript", "captcha")
# The site's own page, read once for Jev's state (honest UA, see main._HONEST_UA).
SITE_TIMEOUT_S = 15
SITE_MAX_BYTES = 2 * 1024 * 1024
# Characters of one article's text, and of the whole press section, sent to the extraction.
ARTICLE_CHARS = 5000
TOTAL_CHARS = 12000
# A stored watch article: how many to consider.
NEWS_ITEMS_LIMIT = 20
# Google News results considered per query.
GNEWS_PER_QUERY = 8
_GNEWS_RSS = "https://news.google.com/rss/search?q={q}&{edition}"
GNEWS_EDITIONS = {"fr": "hl=fr&gl=FR&ceid=FR:fr", "en": "hl=en-US&gl=US&ceid=US:en"}
# Last resort, when Google News leaves nothing readable: a plain web search. Google News RSS answers 0 item for
# "catchandrelease.com" and 11 off-topic ones for "catchandrelease" (fishing, immigration), while a web search on
# the domain in natural language returns the real press -- TechCrunch, martech.org -- which only ever writes
# "Catch+Release" (catchandrelease.com, 2026-11-25).
_WEB_SEARCH_QUERY = "{domain} news funding article"
# Top-level domains whose press is French first.
FRENCH_TLDS = {"fr"}

# A title that makes the company its subject: the stem first, or followed within a few words by one of these.
_ACTION_WORDS = (
    "lève", "leve", "levée", "boucle", "annonce", "lance", "obtient", "sécurise", "finalise", "réalise", "recrute",
    "rachète", "s'offre", "s’offre", "ouvre", "signe", "devient", "accélère", "mise", "veut", "dévoile",
    "raises", "raised", "secures", "closes", "lands", "launches", "announces", "unveils", "acquires", "bags",
    "nabs", "gets", "emerges", "expands", "debuts", "partners", "hires", "snags", "übernimmt",
)
_ACTION_RE = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in _ACTION_WORDS) + r")(?!\w)", re.I)
_ACTION_WINDOW_WORDS = 5
# Titles that are about a product of another brand or a music release, not a company: not read, never asked.
_NOISE_TITLE_RE = re.compile(r"(?<!\w)(?:review|reviews|unboxing|hands-on|lyrics|album|microphone|mic|"
                             r"official video|clip officiel)(?!\w)", re.I)

_LINK_RE = re.compile(r"<a\b[^>]*?href=[\"']([^\"'>]+)[\"']", re.I)
_TAG_RE = re.compile(r"<(script|style)\b.*?</\1>|<[^>]+>", re.I | re.S)
_WS_RE = re.compile(r"\s+")


class PressNotFound(ValueError):
    """No article citing the domain: the add fails, with a message that says why."""


class PressFallbackError(RuntimeError):
    """The isolated press worker could not complete before its hard deadline."""


_PRESS_SLOTS = weakref.WeakKeyDictionary()


def _press_slot() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    slot = _PRESS_SLOTS.get(loop)
    if slot is None:
        slot = asyncio.Semaphore(1)
        _PRESS_SLOTS[loop] = slot
    return slot


def stem_of(domain: str) -> str:
    """trent.ai -> trent ; app.foo.co.uk -> foo. The label people would write the company's name with."""
    labels = [l for l in (domain or "").lower().split(".") if l and l != "www"]
    if len(labels) >= 3 and labels[-2] in ("co", "com", "org", "net", "ac", "gov") and len(labels[-1]) == 2:
        return labels[-3]
    return labels[-2] if len(labels) >= 2 else (labels[0] if labels else "")


def _word_re(term: str) -> re.Pattern:
    # A brand concatenates what the domain spells "and": Catch+Release / Catch&Release ~ catchandrelease.
    # Only an "and" glued between two characters is widened, so "catch and release" (the fishing phrase)
    # and "catch-and-release" still do NOT match -- only the brand's own styling does.
    pattern = re.sub(r"(?<=[a-z0-9])and(?=[a-z0-9])", "(?:and|[+&])", re.escape(term.lower()))
    return re.compile(r"(?<![a-z0-9])" + pattern + r"(?![a-z0-9])", re.I)


def _domain_re(domain: str) -> re.Pattern:
    # "trent.ai" as a written token: not inside "notrent.ai", not "trent.aim", not "trent.ai.example.com"
    return re.compile(r"(?<![\w.-])(?:www\.)?" + re.escape(domain.lower()) + r"(?![\w-]|\.[a-z0-9])", re.I)


def host_of(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower().removeprefix("www.")


def _is_domain_host(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _plain_text(html: str) -> str:
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", html or ""))


def cites_domain(html: str, base_url: str, domain: str) -> str | None:
    """How the page cites `domain` -- "lien" (an <a href> to it), "texte" (written out), or None."""
    for href in _LINK_RE.findall(html or ""):
        if _is_domain_host(host_of(urljoin(base_url, href.strip())), domain):
            return "lien"
    if _domain_re(domain).search(_plain_text(html)):
        return "texte"
    return None


# ------------------------------------------------------------------ candidates

def _watch_candidates(domain: str, stem: str, lookup) -> tuple[list[dict], list[dict]]:
    """news_items rows -> (candidates, rejected). A row is a candidate when its title/summary names the domain or
    the stem as a whole word; a stem found only inside another word ("entrepreneuriat") is rejected unread."""
    try:
        rows = lookup([domain, stem] if len(stem) >= 3 else [domain], limit=NEWS_ITEMS_LIMIT)
    except Exception as e:
        print(f"[press fallback] watch lookup failed: {type(e).__name__}: {e}")
        return [], []
    candidates, rejected = [], []
    for row in rows:
        blob = f"{row.get('title') or ''} {row.get('summary') or ''}"
        entry = {"url": row.get("url"), "title": row.get("title"), "origin": "veille",
                 "published_at": row.get("published_at"), "query": "watch"}
        if _domain_re(domain).search(blob) or (len(stem) >= 3 and _word_re(stem).search(blob)):
            candidates.append(entry)
        else:
            rejected.append({**entry, "reason": f"« {stem} » seulement à l'intérieur d'un autre mot"})
    return candidates, rejected


def editions_for(domain: str) -> list[str]:
    """Google News editions to search, the domain's own press first: ["fr", "en"] for a .fr, else ["en", "fr"]."""
    tld = (domain or "").lower().rsplit(".", 1)[-1]
    return ["fr", "en"] if tld in FRENCH_TLDS else ["en", "fr"]


def _gnews_search(query: str, edition: str = "en") -> list[dict]:
    raw = news.fetch_feed(_GNEWS_RSS.format(q=quote(query), edition=GNEWS_EDITIONS[edition]))
    out = []
    for item in news.parse_feed(raw)[:GNEWS_PER_QUERY]:
        cleaned = news.clean_relay_entry(item)
        if cleaned:
            out.append({"url": cleaned["url"], "title": cleaned["title"], "origin": f"google news {edition} {query}",
                        "published_at": cleaned["published_at"].isoformat() if cleaned.get("published_at") else None})
    return out


def _gnews_candidates(domain: str, stem: str, search, *, clock=time.monotonic, deadline=None) -> list[dict]:
    """Every (edition, query) pair, the domain's own edition first; each result tagged with the query kind that
    found it ("domain" or "stem") -- a stem result is only worth reading when its title names the company."""
    queries = [("domain", f'"{domain}"')] + ([("stem", f'"{stem}"')] if len(stem) >= 3 else [])
    found = []
    for edition in editions_for(domain):
        for kind, q in queries:
            if deadline is not None and clock() >= deadline:
                return found
            try:
                hits = search(q, edition)
            except Exception as e:
                print(f"[press fallback] Google News {edition} {q} failed: {type(e).__name__}: {e}")
                continue
            found.extend({**h, "query": kind, "edition": edition} for h in hits)
    return found


def _websearch_candidates(domain: str, websearch, *, clock=time.monotonic, deadline=None) -> list[dict]:
    """One plain web search on the domain, each result tagged "stem": worth a read only when its title names the
    company, like a Google News stem result. The site's own pages are dropped here, they would waste a read."""
    if not linkup_search.enabled() or (deadline is not None and clock() >= deadline):
        return []
    query = _WEB_SEARCH_QUERY.format(domain=domain)
    try:
        results = websearch(stem_of(domain), query=query) or []
    except Exception as e:
        print(f"[press fallback] web search {query} failed: {type(e).__name__}: {e}")
        return []
    return [{"url": r.get("url"), "title": r.get("name") or r.get("title"), "origin": f"linkup search {query}",
             "published_at": None, "query": "stem"}
            for r in results if r.get("url") and not _is_domain_host(host_of(r["url"]), domain)]


def _dedupe(candidates: list[dict]) -> list[dict]:
    """First occurrence wins (watch, then the first edition's domain query...), except that a result the domain
    query found keeps that tag whichever edition saw it first: it is the one that may be read untitled."""
    seen_urls, seen_titles, out = {}, {}, []
    for c in candidates:
        title_key = _WS_RE.sub(" ", (c.get("title") or "").lower()).strip()
        if not c.get("url"):
            continue
        first = seen_urls.get(c["url"]) or (seen_titles.get(title_key) if title_key else None)
        if first is not None:
            if c.get("query") == "domain" and first.get("query") == "stem":
                first["query"] = "domain"
            continue
        c = dict(c)
        seen_urls[c["url"]] = c
        if title_key:
            seen_titles[title_key] = c
        out.append(c)
    return out


# ------------------------------------------------------------------ ranking

def _names_company(title: str | None, domain: str, stem: str) -> bool:
    title = title or ""
    return bool(_domain_re(domain).search(title) or (len(stem) >= 3 and _word_re(stem).search(title)))


def is_noise_title(title: str | None) -> bool:
    """A product review, a music release: the name is someone else's product, not a company in the news."""
    return bool(_NOISE_TITLE_RE.search(title or ""))


def is_subject_title(title: str | None, domain: str, stem: str) -> bool:
    """The title makes the company its subject: the domain in it, or the stem as a whole word either opening the
    title (after a "Rubrique :" prefix at most) or followed within _ACTION_WINDOW_WORDS words by an action verb
    ("Wavo lève 10 millions", "Fintech : Wavo, la pépite lyonnaise, boucle", "Trent AI raises $13M")."""
    title = (title or "").strip()
    if not title or is_noise_title(title):
        return False
    if _domain_re(domain).search(title):
        return True
    if len(stem) < 3:
        return False
    for m in _word_re(stem).finditer(title):
        before = title[:m.start()]
        after = re.findall(r"[\w'’-]+", title[m.end():])[:_ACTION_WINDOW_WORDS]
        if any(_ACTION_RE.fullmatch(w) for w in after):
            return True
        # Opening the title, unless a capitalised word follows at once: "Trent Alexander-Arnold", "Wavo Pod" are
        # someone's full name or another brand's product line, not the company.
        opens = not before.strip() or re.fullmatch(r"[^:|–—-]{0,30}\s*[:|–—-]\s*", before)
        glued = re.match(r"\s+([A-ZÀ-Ý])", title[m.end():])
        if opens and not glued:
            return True
    return False


def rank(candidate: dict, domain: str, stem: str) -> int:
    """0: the title makes the company its subject; 1: the title names it; 2: found by the domain search (or the
    watch) without the title naming it. Lower is read first; the sort is stable, so within a rank the watch comes
    first, then the domain's own edition."""
    title = candidate.get("title")
    if is_subject_title(title, domain, stem):
        return 0
    if _names_company(title, domain, stem):
        return 1
    return 2


def _unread_reason(candidate: dict, domain: str, stem: str) -> str | None:
    """Why a candidate is not worth a read at all, or None. Only a domain-search result can be kept without its
    title naming the company (it may cite the domain in a roundup); anything else needs the name in its title to
    reach the Jev rule, and the domain citation it could carry would have surfaced through the domain search."""
    if is_noise_title(candidate.get("title")):
        return "titre de test produit ou de musique, pas une entreprise"
    if candidate.get("query") in ("domain", "watch"):
        return None
    if not _names_company(candidate.get("title"), domain, stem):
        return f"le titre ne nomme pas « {stem} »"
    return None


def _focus(text: str, domain: str, stem: str) -> str:
    """A roundup ("10 European startups fighting...") cites the domain in one paragraph among ten companies':
    keep only the paragraphs naming the domain or the stem, with the one before and after, so the extraction
    reads about this company and not the nine others. The whole text if nothing matches (the citation was a link)."""
    paragraphs = [p for p in text.split("\n") if p.strip()]
    hits = {i for i, p in enumerate(paragraphs)
            if _domain_re(domain).search(p) or (len(stem) >= 3 and _word_re(stem).search(p))}
    if not hits:
        return text
    keep = sorted({j for i in hits for j in (i - 1, i, i + 1) if 0 <= j < len(paragraphs)})
    return "\n".join(paragraphs[j] for j in keep)


def is_block_page(text: str) -> bool:
    """A short extracted text that is an anti-bot or access-denied page rather than the article."""
    low = (text or "").lower()
    return len(low) <= BLOCK_PAGE_MAX_CHARS and any(m in low for m in _BLOCK_MARKERS)


# ------------------------------------------------------------------ Jev (rule b)

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_META_RES = (
    re.compile(r"<meta[^>]+name=[\"']description[\"'][^>]+content=[\"']([^\"']{0,500})", re.I),
    re.compile(r"<meta[^>]+content=[\"']([^\"']{0,500})[\"'][^>]+name=[\"']description[\"']", re.I),
    re.compile(r"<meta[^>]+property=[\"']og:description[\"'][^>]+content=[\"']([^\"']{0,500})", re.I),
)


def _clean(text: str, limit: int) -> str:
    return _WS_RE.sub(" ", html_lib.unescape(_TAG_RE.sub(" ", text or ""))).strip()[:limit]


def site_identity(url: str) -> dict:
    """The site's own <title> and meta description, read once with the honest UA (main._HONEST_UA): the page
    that refused the browser UA may still answer it. {"title": "", "description": ""} when it refuses that too."""
    from main import _HONEST_UA
    try:
        resp = net_security.safe_get(url, max_bytes=SITE_MAX_BYTES, timeout=SITE_TIMEOUT_S,
                                     headers={"User-Agent": _HONEST_UA})
        if resp.status_code != 200:
            return {"title": "", "description": "", "status": resp.status_code}
        page = resp.content.decode(resp.encoding or "utf-8", "replace")
    except Exception as e:
        return {"title": "", "description": "", "status": f"ERR:{type(e).__name__}"}
    title = _TITLE_RE.search(page)
    meta = next((m for m in (r.search(page) for r in _META_RES) if m), None)
    return {"title": _clean(title.group(1), 200) if title else "",
            "description": _clean(meta.group(1), 300) if meta else "", "status": 200}


def excerpt(text: str, domain: str, stem: str, limit: int = JEV_EXCERPT_CHARS) -> str:
    """About `limit` characters of the article around the first mention of the name (the opening when absent)."""
    text = _WS_RE.sub(" ", text or "").strip()
    m = _domain_re(domain).search(text) or (_word_re(stem).search(text) if len(stem) >= 3 else None)
    start = max(0, (m.start() if m else 0) - limit // 3)
    piece = text[start:start + limit]
    return ("…" if start else "") + piece + ("…" if start + limit < len(text) else "")


def jev_state(domain: str, site: dict, title: str, publisher: str, extract: str) -> str:
    return (
        f"Website: {domain}\n"
        f"That site's own title: {site.get('title') or '(unreadable)'}\n"
        f"That site's own description: {site.get('description') or '(unreadable)'}\n"
        f"Article title: {title or '(no title)'}\n"
        f"Publisher: {publisher or 'unknown'}\n"
        f"Excerpt of the article around the name: {extract or '(none)'}"
    )


_QUESTION_CACHE = {}


def _question():
    """Built on first use: importing this module (main.ingest does, on a blocked site only) costs no SDK import."""
    if "q" not in _QUESTION_CACHE:
        from typesafe_sdk import Noul
        _QUESTION_CACHE["q"] = Noul(
            instructions="Is this press article about the company whose website is the Website given above?",
            criteria={
                "true": ("The article's subject (or one of the few companies it covers) is the company behind the "
                         "Website: it bears the name the domain spells, and what the article says it does fits "
                         "what the site says about itself -- or, when the site is unreadable, nothing in the "
                         "article contradicts that domain (same name, plausible country and business)."),
                "false": ("The article is about something else that shares the name: another company, a product "
                          "of another brand, a person, a place, a song or an album; or the business it describes "
                          "contradicts what the site says about itself; or the name only appears in passing."),
            })
    return _QUESTION_CACHE["q"]


def jev_confirm(state: str) -> float:
    """Jev's 0-1 answer to the closed question. pipeline_v3 imported lazily: it pulls the v3 taxonomy in."""
    from pipeline_v3 import _jev_ask
    return _jev_ask(state, {"q": _question()}, "press_fallback_jev")["q"].noul


# ------------------------------------------------------------------ discovery

def discover_articles(url: str, domain: str, *, lookup=None, search=None, websearch=None, reader=None, ask=None,
                      site=None, deadline_s=DEADLINE_S, clock=time.monotonic) -> dict:
    """-> {"kept": [{url, final_url, title, text, cited_by, kept_by, jev_score?, origin}],
           "rejected": [{url, title, reason}], "jev_calls": n, "jev_asked": [state, ...]}.

    `lookup` (news_items search), `search` (one Google News query + edition -> candidates), `websearch` (a
    linkup_search.search-like web search, the last resort), `reader` (a PageReader-like callable url ->
    {"status", "html", "final_url"?}), `ask` (Jev state -> 0-1) and `site` (url -> {"title", "description"}) are
    injected by the tests; by default they are storage.find_news_items_mentioning, Google News RSS,
    linkup_search.search, news_facts' reader with a bounded browser budget, jev_confirm and site_identity."""
    lookup = lookup or storage.find_news_items_mentioning
    search = search or _gnews_search
    websearch = websearch or linkup_search.search
    ask = ask or jev_confirm
    site = site or site_identity
    stem = stem_of(domain)
    started = clock()
    deadline = started + deadline_s

    def reject_unread(candidates, reason="non lu (plafond de lectures ou de temps atteint)"):
        rejected.extend({**c, "reason": reason} for c in candidates)

    watch, rejected = _watch_candidates(domain, stem, lookup)
    if clock() >= deadline:
        reject_unread(watch)
        return {"kept": [], "rejected": rejected, "jev_calls": 0, "jev_asked": [],
                "reads": 0, "elapsed_s": round(clock() - started, 1), "browser_error": None}
    candidates = []
    gnews = _gnews_candidates(domain, stem, search, clock=clock, deadline=deadline)
    all_candidates = _dedupe(watch + gnews)
    if clock() >= deadline:
        reject_unread(all_candidates)
        return {"kept": [], "rejected": rejected, "jev_calls": 0, "jev_asked": [],
                "reads": 0, "elapsed_s": round(clock() - started, 1), "browser_error": None}
    for c in all_candidates:
        why = _unread_reason(c, domain, stem)
        if why:
            rejected.append({**c, "reason": why})
        else:
            candidates.append(c)
    # Last resort only: a web search is tried when the watch and Google News left nothing worth a read at all
    # (catchandrelease.com -- its press writes "Catch+Release", which the RSS queries never surface). Domains
    # that already work are untouched. all_candidates is deduped and keeps its order, so the tail of this dedupe
    # is what the search added.
    if not candidates:
        for c in _dedupe(all_candidates + _websearch_candidates(domain, websearch, clock=clock,
                                                                deadline=deadline))[len(all_candidates):]:
            why = _unread_reason(c, domain, stem)
            if why:
                rejected.append({**c, "reason": why})
            else:
                candidates.append(c)
    # Articles whose title makes the company its subject first: they are about it, a roundup only mentions it.
    candidates.sort(key=lambda c: rank(c, domain, stem))

    own_reader = None
    if reader is None:
        own_reader = reader = news_facts.page_reader(budget_s=BROWSER_BUDGET_S, label="press fallback")
    kept, reads, jev_asked, site_said = [], 0, [], None
    browser_error = None
    try:
        for c in candidates:
            if len(kept) >= MAX_ARTICLES:
                break
            if reads >= MAX_READS or clock() >= deadline:
                rejected.append({**c, "reason": "non lu (plafond de lectures ou de temps atteint)"})
                continue
            reads += 1
            page = reader(c["url"])
            status = page.get("status")
            if isinstance(status, str) and status.startswith(("ERR:no_browser", "ERR:browser_timeout")):
                browser_error = status
            if clock() >= deadline:
                rejected.append({**c, "reason": "non lu (plafond de lectures ou de temps atteint)"})
                continue
            final_url = page.get("final_url") or c["url"]
            if page.get("status") != 200 or not page.get("html"):
                rejected.append({**c, "reason": f"illisible ({page.get('status')})"})
                continue
            if _is_domain_host(host_of(final_url), domain):
                rejected.append({**c, "reason": "page du site lui-même, pas un article de presse"})
                continue
            how = cites_domain(page["html"], final_url, domain)
            if not how and not _names_company(c.get("title"), domain, stem):
                rejected.append({**c, "reason": f"ne cite pas {domain} (ni lien, ni texte) et le titre ne nomme "
                                                f"pas l'entreprise"})
                continue
            article = news_facts.article_of(page, c["url"])
            text = (article.get("text") or "").strip()
            if not text:
                rejected.append({**c, "reason": "aucun texte d'article extrait"})
                continue
            if is_block_page(text):
                rejected.append({**c, "reason": "page de blocage (accès refusé), pas l'article"})
                continue
            entry = {**c, "final_url": article.get("final_url") or final_url, "cited_by": how}
            if how:
                entry["kept_by"] = "domaine"
            else:
                # rule (b): the title names the company, Jev says whether it is the domain's company
                if len(jev_asked) >= MAX_JEV_CALLS or clock() >= deadline:
                    rejected.append({**c, "reason": f"ne cite pas {domain} ; plafond de questions Jev ou de "
                                                    f"temps atteint"})
                    continue
                if site_said is None:
                    site_said = site(url) or {}
                state = jev_state(domain, site_said, c.get("title"), host_of(entry["final_url"]),
                                  excerpt(text, domain, stem))
                jev_asked.append(state)
                try:
                    score = float(ask(state))
                except Exception as e:
                    print(f"[press fallback] Jev failed: {type(e).__name__}: {e}")
                    rejected.append({**c, "reason": f"ne cite pas {domain} ; Jev indisponible ({type(e).__name__})"})
                    continue
                if score < JEV_MIN:
                    rejected.append({**c, "reason": f"ne cite pas {domain} ; Jev {score:.2f} < {JEV_MIN} : pas "
                                                    f"l'entreprise de {domain}", "jev_score": round(score, 3)})
                    continue
                entry.update(kept_by="jev", jev_score=round(score, 3))
            if not _names_company(c.get("title"), domain, stem):
                text = _focus(text, domain, stem)
            kept.append({**entry, "text": text, "page_text": _plain_text(page["html"])})
    finally:
        if own_reader is not None:
            own_reader.close()
    return {"kept": kept, "rejected": rejected, "jev_calls": len(jev_asked), "jev_asked": jev_asked,
            "reads": reads, "elapsed_s": round(clock() - started, 1), "browser_error": browser_error}


# ------------------------------------------------------------------ extraction input

def build_markdown(url: str, domain: str, articles: list[dict]) -> str:
    """The extractor's input: a prefix pinning the subject to the domain, then each article's text under its title
    and source, cut to ARTICLE_CHARS each and TOTAL_CHARS in all."""
    parts = [
        f"PRESS COVERAGE of the company whose website is {url} (domain {domain}). The website itself could not be "
        f"read, so these are press articles about it (each cites {domain} or was checked to be about it).\n"
        f"Describe ONLY that company -- the one whose website is {domain}. Do not describe its investors, customers, "
        f"partners, or any other company these articles mention. Its website is {url}."
    ]
    budget = TOTAL_CHARS
    for i, a in enumerate(articles, 1):
        if budget <= 0:
            break
        text = a["text"][:min(ARTICLE_CHARS, budget)]
        budget -= len(text)
        parts.append(f"## Article {i}: {a.get('title') or ''}\nSource: {a.get('final_url') or a['url']}\n\n{text}")
    return "\n\n".join(parts)


def _norm(text: str) -> str:
    # "&"/"+" spell "and" in a brand, so Catch+Release normalizes onto the catchandrelease stem.
    return re.sub(r"[^a-z0-9]", "", re.sub(r"[&+](?=\w)", "and", (text or "").lower()))


# How close to a written-out domain the extracted name has to stand: "Trent AI (trent.ai)", "trent.ai, the
# platform from Trent" -- the company's own name next to its address, not an investor two sentences away.
NAME_NEAR_DOMAIN_CHARS = 60


def name_matches_domain(name: str, domain: str, articles: list[dict]) -> bool:
    """The extracted name is the domain's company, not an investor or another company the article mentions.

    True when (1) the name and the domain stem contain one another ("Trent AI" ~ trent, "Wavo" ~ wavo), or (2) in
    one of the kept articles the name stands within NAME_NEAR_DOMAIN_CHARS characters of a written-out domain.
    Otherwise the extraction described someone else and the add fails rather than saving a wrong fiche under this
    domain. An article kept on Jev's word (rule b) never writes the domain, so for it only (1) can hold: the name
    must match the stem -- Jev confirmed the article is about the domain's company, the stem confirms the
    extraction described that company and not an investor the article also names."""
    n, stem = _norm(name), _norm(stem_of(domain))
    if not n:
        return False
    if len(stem) >= 3 and len(n) >= 3 and (stem in n or n in stem):
        return True
    name_re = re.compile(r"(?<!\w)" + re.escape(name.strip()) + r"(?!\w)", re.I)
    dom_re = _domain_re(domain)
    for a in articles:
        if a.get("kept_by") == "jev":
            continue
        text = a.get("page_text") or a.get("text") or ""
        for m in dom_re.finditer(text):
            window = text[max(0, m.start() - NAME_NEAR_DOMAIN_CHARS):m.end() + NAME_NEAR_DOMAIN_CHARS]
            if name_re.search(window):
                return True
    return False


def evidence_of(article: dict) -> dict:
    """Which rule kept one article, for ingestion_queue.result["press_evidence"]."""
    if article.get("kept_by") == "owner":
        return {"url": article["final_url"], "rule": "owner"}
    if article.get("kept_by") == "jev":
        return {"url": article["final_url"], "rule": "jev", "jev_score": article.get("jev_score")}
    return {"url": article["final_url"], "rule": "domaine", "cited_by": article.get("cited_by")}


def is_named_subject(title: str | None, name: str | None) -> bool:
    """`name` followed within a few words by an action verb in `title` ("startup Vigilant Works secures ..."): the
    company the article is about, never its investor ("... investment from Backswing Ventures")."""
    # shortcut: "Fund X announces investment in Y" still passes for X; widen the verb cues if that ever shows up.
    name = (name or "").strip()
    if len(_norm(name)) < 3 or not title or is_noise_title(title):
        return False
    for m in _word_re(name).finditer(title):
        after = re.findall(r"[\w'’-]+", title[m.end():])[:_ACTION_WINDOW_WORDS]
        if any(_ACTION_RE.fullmatch(w) for w in after):
            return True
    return False


def _owner_article_validator(articles: list[dict]):
    def validate(data: dict) -> None:
        name = data.get("name") or ""
        if not any(is_named_subject(a.get("title"), name) for a in articles):
            raise ValueError(f"« {name} » n'est pas le sujet du titre de l'article d'où ce site a été ajouté : "
                             f"fiche non créée.")
    return validate


def _linked_payload(url: str, domain: str, linked: list[dict], *, reader=None) -> dict:
    """The owner's own /review articles about this site (storage.owner_linked_news_items) as the press input: his
    pairing is the identity evidence, so no domain citation or Jev check; _owner_article_validator then requires the
    extracted name to be a title's subject."""
    own_reader = None
    if reader is None:
        own_reader = reader = news_facts.page_reader(budget_s=BROWSER_BUDGET_S, label="press fallback")
    kept = []
    try:
        for row in linked[:MAX_ARTICLES]:
            # The feed keeps Google News relay links; the browser's relay resolution is flaky (ERR:relay_unresolved
            # on vg.works, 2026-11-16), so decode to the publisher first and keep the relay read as the fallback.
            target = (gn_decode(row["url"]) if host_of(row["url"]) == "news.google.com" else None) or row["url"]
            article = news_facts.article_of(reader(target), target)
            text = (article.get("text") or "").strip()
            if text and not is_block_page(text):
                kept.append({"url": row["url"], "title": row.get("title"), "final_url": article["final_url"],
                             "text": text, "kept_by": "owner"})
            else:
                print(f"[press fallback] article lié illisible ({article.get('status')}): {row['url']}")
    finally:
        if own_reader is not None:
            own_reader.close()
    if not kept:
        raise PressNotFound(f"L'article d'où {domain} a été ajouté n'a pas pu être lu.")
    return {"markdown": build_markdown(url, domain, kept), "urls": [a["final_url"] for a in kept],
            "evidence": [evidence_of(a) for a in kept], "rejected": [], "_articles": kept}


def _press_input_payload(url: str, domain: str, status: int, linked: list[dict] | None = None,
                         **discover_kw) -> dict:
    """Build the pickleable part of the press input; the validator is restored in the caller process."""
    if linked:
        return _linked_payload(url, domain, linked, **discover_kw)
    found = discover_articles(url, domain, **discover_kw)
    for r in found["rejected"]:
        print(f"[press fallback] rejeté: {r.get('url')} -- {r['reason']}")
    articles = found["kept"]
    print(f"[press fallback] {found.get('reads', 0)} article(s) lu(s), {found.get('jev_calls', 0)} question(s) Jev, "
          f"{found.get('elapsed_s')} s")
    if not articles:
        message = (f"Ce site a bloqué le scraping (HTTP {status}) et aucun article de presse sur {domain} "
                   f"n'a été trouvé : aucun ne cite ce domaine ni n'a pu être confirmé comme parlant "
                   f"de cette entreprise.")
        if found.get("browser_error"):
            message += f" [{found['browser_error']}]"
        raise PressNotFound(message)
    for a in articles:
        rule = f"jev {a.get('jev_score')}" if a.get("kept_by") == "jev" else a["cited_by"]
        print(f"[press fallback] gardé ({rule}): {a['final_url']}")

    return {"markdown": build_markdown(url, domain, articles),
            "urls": [a["final_url"] for a in articles],
            "evidence": [evidence_of(a) for a in articles],
            "rejected": found["rejected"], "_articles": articles}


def _validator(domain: str, status: int, articles: list[dict]):
    if any(a.get("kept_by") == "owner" for a in articles):
        return _owner_article_validator(articles)

    def validate(data: dict) -> None:
        name = data.get("name") or ""
        if not name_matches_domain(name, domain, articles):
            raise ValueError(f"Ce site a bloqué le scraping (HTTP {status}) ; les articles de presse trouvés "
                             f"décrivent « {name} », qui ne correspond pas à {domain}.")
    return validate


def build_press_input(url: str, domain: str, status: int, **discover_kw) -> dict:
    """-> {"markdown", "urls", "evidence", "validate", "rejected"} for main.ingest, or PressNotFound when no article
    qualifies. `validate(data)` raises ValueError when the extracted name fails name_matches_domain."""
    payload = _press_input_payload(url, domain, status, **discover_kw)
    articles = payload.pop("_articles")
    payload["validate"] = _validator(domain, status, articles)
    return payload


def _press_worker(conn, url: str, domain: str, status: int, linked: list[dict] | None = None) -> None:
    """Run all press I/O in a killable process, including Chromium bootstrap and reads."""
    process_group_ready = False
    if os.name == "posix":
        try:
            os.setsid()
            process_group_ready = True
        except OSError:
            pass
    try:
        conn.send(("ready", process_group_ready))
        conn.send(("ok", _press_input_payload(url, domain, status, linked)))
    except PressNotFound as e:
        conn.send(("not_found", str(e)))
    except BaseException as e:
        conn.send(("error", f"{type(e).__name__}: {e}"))
    finally:
        conn.close()


def _kill_press_process(process, process_group=False) -> None:
    """Best-effort cleanup even when only the worker's process-group identity remains."""
    if process_group and os.name == "posix":
        pid = getattr(process, "pid", None)
        if pid is not None:
            for signum in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(pid, signum)
                except (OSError, ProcessLookupError):
                    pass
                process.join(0.2)
        if process.is_alive():
            process.terminate()
            process.join(0.2)
        return
    if not process.is_alive():
        return
    process.terminate()
    process.join(0.2)
    if process.is_alive():
        process.terminate()
        process.join(0.2)


async def build_press_input_isolated(url: str, domain: str, status: int | None, *, timeout_s=DEADLINE_S,
                                     process_context=None, worker=None, linked: list[dict] | None = None) -> dict:
    """Build press input in one killable, single-slot process with an absolute deadline.

    The worker is spawned rather than run in ``asyncio.to_thread`` because Playwright's synchronous bootstrap and
    page reads cannot be cancelled safely from their calling thread. A process group contains Chromium descendants;
    all of it is terminated on the deadline, while a normal result is closed and the validator is reconstructed
    locally. ``process_context`` and ``worker`` are test seams only.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    slot = _press_slot()
    remaining = max(0.0, deadline - loop.time())
    try:
        await asyncio.wait_for(slot.acquire(), timeout=remaining)
    except asyncio.TimeoutError as e:
        raise PressFallbackError("ERR:browser_timeout") from e
    process = None
    process_started = False
    parent_conn = None
    child_conn = None
    process_group_ready = False
    try:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise PressFallbackError("ERR:browser_timeout")
        context = process_context or multiprocessing.get_context("spawn")
        parent_conn, child_conn = context.Pipe(duplex=False)
        process = context.Process(target=worker or _press_worker, args=(child_conn, url, domain, status, linked))
        process.start()
        process_started = True
        child_conn.close()
        while True:
            if parent_conn.poll():
                kind, value = parent_conn.recv()
                if kind == "ready":
                    process_group_ready = bool(value)
                    continue
                if kind == "ok":
                    articles = value.pop("_articles")
                    value["validate"] = _validator(domain, status, articles)
                    return value
                if kind == "not_found":
                    raise PressNotFound(value)
                raise PressFallbackError(value)
            if not process.is_alive():
                raise PressFallbackError("ERR:browser_timeout (press worker exited without a result)")
            remaining = deadline - loop.time()
            if remaining <= 0:
                _kill_press_process(process, process_group_ready)
                raise PressFallbackError("ERR:browser_timeout")
            await asyncio.sleep(min(0.05, remaining))
    finally:
        if parent_conn is not None:
            parent_conn.close()
        if child_conn is not None:
            child_conn.close()
        if process is not None:
            if process_started:
                if process.is_alive():
                    process.join(0.2)
                _kill_press_process(process, process_group_ready)
                process.join(0.2)
            try:
                process.close()
            except ValueError:
                pass
        slot.release()
