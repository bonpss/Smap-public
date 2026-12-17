"""The site of a company /review names but the map does not have (migration 031).

The three paste-a-site queues on /review all hand the owner the same thing: a company
name with no host behind it. `review._add_form` says why -- "a headline names a company,
not a host" -- so the field is empty and finding the site is a trip out of the app.

The host is, however, almost always inside material the app already fetched. A funding
article links the company it is about; a deal counterparty comes with the sources that
reported it. This module looks there:

  1. fetch the article (the same SSRF guard and size ceiling as every other outbound
     fetch here -- see fetch_page). A Google News relay link (FinSMEs, which Cloudflare
     keeps from plain HTTP) and a page answering a Cloudflare challenge are read by a
     headless Chromium instead -- see PageReader;
  2. collect its outbound links and the domains its text writes out in full;
  3. drop what can never be the subject's own site: the publisher itself, any host
     `funding/whitelist.py` rates as a medium, social networks, code hosts, app stores
     and the usual infrastructure;
  4. score the rest against the name -- the host's stem equal to it, or a get/try prefix
     or an ai/io suffix away from it (`funding.homonyms`), the link's own text being the
     name, the domain written out in the body;
  5. put the best one to Jev as a single closed question. That is the step that matters:
     the deterministic score cannot tell the company from the fund that led its round,
     because "sequoiacap.com" linked under the text "Sequoia" scores exactly as well for
     an article about Sequoia's investment as the subject's own site does for the subject.

What comes out is a PROPOSAL (`site_candidates`, migration 031): the page pre-fills the
field, the owner still clicks "Ajouter", and the field stays editable -- UNLESS the site
is certain, in which case the pass queues the ingestion itself (Julien, 2026-10-09):

  * Jev answered >= AUTO_ADD_JEV_MIN, or
  * the article is a FinSMEs one and the link's own text IS the company's name
    (homonyms.norm_name on both sides). FinSMEs links the subject, and only the subject,
    under its own name in the body of every funding post; that rule needs no Jev call.

An automatic add goes through the same moves as the owner's click (auto_add): an
ingestion_queue row, the proposal recorded as used (evidence.auto = true, with the rule
and the queue row), the news row dismissed onto that queue row so the article follows
the startup it made, the deal counterparties queued (migration 034). A domain already in
compspro is never queued, nor a name that only ever appears as an ACQUIRER in the deal
counterparties queue (a listed group or a fund: certain of its site, not of it being a
startup). Below the bar, nothing changes: a proposal for the owner.
SITE_FINDER_AUTO_ADD=0 turns the automatic add off and leaves every find a proposal.
Nothing here writes to compspro: that remains the ingestion's job.

Off unless SITE_FINDER=1, and a separate decision from NEWS_FACTS: this one fetches
third-party pages and pays Jev (up to three confirmations per name; the Linkup
preflight reserves four provider attempts per confirmation), while the two switches next to it
classify and match. The pass rides on the feed refresher in graph_app, so
NEWS_REFRESH_INTERVAL_S=0 stops it too; `python site_finder.py --run` drains it by hand
whatever the flag is set to.
"""
import argparse
import ipaddress
import math
import os
import re
from urllib.parse import urljoin, urlsplit, urlunsplit


import linkup_search
import net_security
import pricing
import storage
from funding.homonyms import DOMAIN_RE, domain_stem, norm_name, registrable, _same_name_label
from funding.whitelist import reliability_of, tier_of

DEFAULT_LIMIT = 20
# Articles read per name before giving up. Three is what the queues actually carry: a
# news row has one, a counterparty's deal rarely more than a handful of sources, and the
# first one that names the company is usually enough.
MAX_ARTICLES_PER_NAME = 3
# A name searched without result is retried after this long -- a later article about the
# same company may link what the first one did not.
RETRY_NONE_AFTER_DAYS = 30

_FETCH_TIMEOUT_S = 20
_MAX_PAGE_BYTES = 4 * 1024 * 1024
_USER_AGENT = "KinnSiteBot/1.0 (+https://kinn.local)"

# Linkup's Jev pass uses a bounded copy of provider proof. Jev retries use
# build_retry(... stop_attempts=4), which means four total provider attempts.
_LINKUP_JEV_CONTEXT_MAX_CHARS = 1200
_JEV_STATE_MAX_CHARS = 2048
# pricing expects tokens, but the state cap is in Unicode characters. Count the
# worst-case UTF-8 bytes instead: one Unicode scalar is at most four bytes, and a
# byte-based tokenizer cannot produce more tokens than bytes. This overestimates
# adversarial Unicode input rather than underestimating it.
_JEV_STATE_MAX_UTF8_BYTES = _JEV_STATE_MAX_CHARS * 4
_JEV_MAX_ATTEMPTS = 4
_JEV_COST_MODEL = "jev-1.14.0"
_JEV_MAX_COST_USD = 0.01

# How sure the deterministic score has to be before a candidate is worth a Jev call, and
# how sure Jev has to be before the candidate is proposed. The floor keeps the cost tied
# to real candidates; the Jev threshold is what removes the investors and the partners.
SCORE_FLOOR = 0.6
JEV_MIN = 0.7
# How sure Jev has to be for the pass to queue the ingestion itself instead of proposing it.
AUTO_ADD_JEV_MIN = 0.9
# The publishers whose house style is to link the subject under its own name, and nothing else under it:
# an exact anchor there is the site, no Jev call needed (2026-10-09, five FinSMEs posts out of five).
EXACT_ANCHOR_PUBLISHERS = {"finsmes.com"}
# A publisher, by funding/whitelist.py's own scale: 3 is a general-interest medium, 4 a
# specialist one or a wire. An unrated host scores 2, which is where a startup nobody has
# classified yet sits -- so this excludes the press without excluding the subject.
MEDIA_RELIABILITY = 3

# Hosts that are never a company's own website, whatever they score. Social networks and
# code hosts come first because a funding article links them constantly, and a LinkedIn
# page is not something the ingestion pipeline can scrape into a startup.
NEVER_OWN_SITE = {
    "linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com",
    "tiktok.com", "threads.net", "bsky.app", "mastodon.social", "medium.com", "substack.com",
    "github.com", "gitlab.com", "huggingface.co", "notion.so", "notion.site", "docs.google.com",
    "drive.google.com", "google.com", "apple.com", "apps.apple.com", "play.google.com",
    "crunchbase.com", "pitchbook.com", "dealroom.co", "cbinsights.com", "wikipedia.org",
    "eventbrite.com", "lu.ma", "calendly.com", "mailchimp.com", "typeform.com", "wix.com",
    "amazon.com", "microsoft.com", "aws.amazon.com", "azure.com", "cloudflare.com",
}

_LINK_RE = re.compile(r"<a\b[^>]*?href=[\"']([^\"'>]+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def enabled() -> bool:
    return os.environ.get("SITE_FINDER") == "1"


def auto_add_enabled() -> bool:
    """Whether a certain site is queued for ingestion by the pass itself. On by default -- the pass only runs
    under SITE_FINDER=1, so that is "on when SITE_FINDER=1" -- and SITE_FINDER_AUTO_ADD=0 turns it off, which
    leaves every find a proposal on /review, as before."""
    return os.environ.get("SITE_FINDER_AUTO_ADD", "1").strip() != "0"


# ------------------------------------------------------------------ the page

def fetch_page(url: str) -> dict:
    """-> {"status", "html"}. Its own fetch rather than news_facts.fetch_article's, which
    returns the extracted TEXT: the links are the point here, and trafilatura strips them.
    The guard, the ceiling and the user agent are the same, for the same reason -- this
    runs in the web app on a URL that came out of a third-party feed.
    """
    try:
        net_security.assert_safe_url(url)
    except net_security.UnsafeURLError as e:
        return {"status": f"ERR:unsafe_url:{e}", "html": ""}
    try:
        # every redirect hop re-checked, the body streamed and cut at the ceiling (net_security.safe_get)
        response = net_security.safe_get(url, max_bytes=_MAX_PAGE_BYTES, timeout=_FETCH_TIMEOUT_S,
                                          headers={"User-Agent": _USER_AGENT})
        if response.status_code != 200:
            return {"status": response.status_code, "html": "", "final_url": getattr(response, "url", None) or url,
                    "challenge": is_challenge(response.status_code, response.content)}
        html = response.content.decode(response.encoding or "utf-8", "replace")
        final_url = getattr(response, "url", None) or url
    except net_security.UnsafeURLError as e:
        return {"status": f"ERR:unsafe_url:{e}", "html": ""}
    except Exception as e:
        return {"status": f"ERR:{type(e).__name__}", "html": ""}
    return {"status": 200, "html": html, "final_url": final_url}


# ------------------------------------------------------------------ the browser

# The relay/Cloudflare reading lives in relay_reader.py, shared with news_facts.py (which reads the same FinSMEs
# articles for their text). Re-exported here under the names this module has always had.
from relay_reader import (BROWSER_BUDGET_S, BROWSER_PAUSE_S, ChromiumReader as _ChromiumReader,  # noqa: E402,F401
                          PageReader as _PageReader, _BODY_SELECTORS, _GOOGLE_SOCS, _challenged, _on_google,
                          is_challenge)


class ChromiumReader(_ChromiumReader):
    label = "site finder"


class PageReader(_PageReader):
    """relay_reader.PageReader with this module's plain fetch (fetch_page, which keeps the links) as its default."""

    def __init__(self, plain=None, browser_factory=ChromiumReader, **kw):
        kw.setdefault("label", "site finder")
        super().__init__(plain or fetch_page, browser_factory=browser_factory, **kw)


_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_META_RE = re.compile(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']{0,400})', re.I)


def site_says(domain: str, fetch=None) -> dict:
    """What the candidate site says about itself: its <title> and its meta description.

    This is the evidence the first live run showed was missing. Asked to confirm a host from the article alone,
    Jev put all seven candidates between 0.56 and 0.72 -- it cannot see who owns a domain from a sentence that
    merely links it, so its answers meant "I cannot tell", not "this is wrong", and a threshold through that
    band was cutting noise (2026-10-08: innercrowd.io at 0.69 and healthleap.ai at 0.56 were both right, and
    both sites say the company's name in their own title). The home page answers the question that was actually
    being asked, costs no model call, and is the standard this app holds itself to: the company's website, not a
    model's impression of a link.

    -> {"status", "title", "description"}; empty strings when the page cannot be read (a security checkpoint, a
    403), in which case Jev gets the article's words alone, as before.
    """
    page = (fetch or fetch_page)(f"https://{domain}")
    if page["status"] != 200 or not page["html"]:
        return {"status": page["status"], "title": "", "description": ""}
    title = _TITLE_RE.search(page["html"])
    meta = _META_RE.search(page["html"])
    return {"status": 200,
            "title": _WS_RE.sub(" ", _TAG_RE.sub(" ", title.group(1))).strip()[:200] if title else "",
            "description": _WS_RE.sub(" ", meta.group(1)).strip()[:300] if meta else ""}


def host_of(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower().removeprefix("www.")


def text_of(html: str) -> str:
    """The page's words, tags removed. Crude on purpose: this is only used to see whether a
    domain is written out in the body, never shown to anyone and never sent to the model
    beyond the one sentence around the link."""
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", html or ""))


def links_in(html: str, base_url: str) -> list[dict]:
    """-> [{"url", "host", "anchor", "context"}] for every <a href> of the page, resolved
    against base_url. `context` is the words around the link, kept for the owner to read
    under the proposal and for the one Jev question."""
    plain = text_of(html)
    out = []
    for match in _LINK_RE.finditer(html or ""):
        href, inner = match.group(1).strip(), match.group(2)
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = urljoin(base_url, href)
        if not url.startswith(("http://", "https://")):
            continue
        anchor = _WS_RE.sub(" ", _TAG_RE.sub(" ", inner)).strip()
        context = ""
        if anchor:
            where = plain.find(anchor)
            if where >= 0:
                context = plain[max(0, where - 180):where + len(anchor) + 180].strip()
        out.append({"url": url, "host": host_of(url), "anchor": anchor[:200], "context": context[:400]})
    return out


# ------------------------------------------------------------------ scoring

def exclusion(host: str, article_host: str) -> str | None:
    """Why this host can never be the subject's own site, or None."""
    if not host:
        return "pas d'hôte"
    registrable_host = registrable(host)
    if host == article_host or host.endswith("." + article_host) or registrable_host == registrable(article_host):
        return "le média lui-même"
    if registrable_host in NEVER_OWN_SITE or any(host.endswith("." + d) for d in NEVER_OWN_SITE):
        return "réseau social ou plateforme"
    tier = tier_of(host)
    if tier == "blacklist":
        return "source blacklist"
    if tier == "headline_only":
        return "source headline_only"
    if reliability_of(host) >= MEDIA_RELIABILITY:
        return "média"
    return None


def name_score(name: str, host: str) -> float:
    """How much the host looks like the company's name. The variants are
    funding.homonyms' own (get/try/use prefixes, ai/io/labs suffixes): Flex is getflex.com
    and that is exactly the case the funding module was taught to handle."""
    n, stem = norm_name(name), domain_stem(host).replace("-", "")
    if not n or not stem:
        return 0.0
    if stem == n:
        return 1.0
    if _same_name_label(stem, n):
        return 0.9
    if n in stem and len(stem) <= len(n) + 6:
        return 0.5
    if stem in n and len(stem) >= 4:
        return 0.3
    return 0.0


def rank(name: str, links: list[dict], page_text: str, article_host: str) -> list[dict]:
    """The page's links, scored against the name, best first. Rejections are kept (with
    their reason) rather than dropped: that list is the evidence the owner reads when a
    proposal looks odd, and it is how the Pimento lesson was learnt -- trace every item's
    rejection reason before fixing the most visible symptom."""
    n = norm_name(name)
    written_out = {registrable(m.group(1)) for m in DOMAIN_RE.finditer((page_text or "").lower())}
    best, rejected = {}, []
    for link in links:
        why = exclusion(link["host"], article_host)
        if why:
            rejected.append({"host": link["host"], "why": why})
            continue
        score = name_score(name, link["host"])
        anchor = norm_name(link["anchor"])
        if anchor and anchor == n:
            score += 0.6
        elif anchor and n and n in anchor:
            score += 0.3
        if registrable(link["host"]) in written_out:
            score += 0.3
        key = registrable(link["host"])
        kept = best.get(key)
        if kept is None:
            best[key] = {**link, "domain": key, "score": round(score, 3), "seen": 1}
        else:
            kept["seen"] += 1
            if score > kept["score"]:
                best[key] = {**link, "domain": key, "score": round(score, 3), "seen": kept["seen"]}
    for cand in best.values():
        if cand["seen"] > 1:
            cand["score"] = round(cand["score"] + 0.1, 3)
    out = sorted(best.values(), key=lambda c: -c["score"])
    for cand in out:
        cand["rejected"] = rejected[:12]
    return out


# ------------------------------------------------------------------ Jev

_SITE_QUESTION_CACHE = {}


def _question():
    """Built on first use so importing this module costs nothing in the web app."""
    if "q" not in _SITE_QUESTION_CACHE:
        from typesafe_sdk import Noul
        _SITE_QUESTION_CACHE["q"] = Noul(
            instructions=("Is this website the official website of the company this article is about?"),
            criteria={
                "true": ("The site presents itself as that company -- its own name, or plainly its product -- "
                         "whatever wording the article's link used. A site whose own title or description "
                         "carries the company's name is that company's site."),
                "false": ("The site belongs to someone else mentioned in the article: an investor or fund in "
                          "the round, a partner, a customer, an acquirer, the publisher or another medium, or a "
                          "different company named in passing."),
            })
    return _SITE_QUESTION_CACHE["q"]


def confirm(name: str, candidate: dict, article_title: str, article_host: str, *, state_limit=None) -> float:
    """Jev's 0-1 answer on one candidate, given both sides: how the article linked the host, and what the host's
    own home page says it is. Imported lazily: pipeline_v3 pulls the whole v3 taxonomy in, which the web app has
    no reason to pay for on import."""
    from pipeline_v3 import _jev_ask
    state_limit = state_limit if state_limit is not None else candidate.get("_jev_state_limit")
    says = candidate.get("site") or {}
    state = (
        f"Company: {name}\n"
        f"Article: {article_title or '(no title)'} ({article_host or 'unknown publisher'})\n"
        f"Candidate website: {candidate['domain']}\n"
        f"That site's own title: {says.get('title') or '(unreadable)'}\n"
        f"That site's own description: {says.get('description') or '(none)'}\n"
        f"How the article linked it -- link text: {candidate.get('anchor') or '(none)'}\n"
        f"Context: {candidate.get('context') or '(none)'}"
    )
    if state_limit is not None:
        # Python slices Unicode code points, so the exact payload remains bounded by this cap.
        state = state[:state_limit]
    return _jev_ask(state, {"q": _question()}, "site_finder_jev")["q"].noul


def _bounded_linkup_candidate(candidate: dict) -> dict:
    """Bound only the copy sent to Jev; evidence keeps the provider proof verbatim."""
    site = candidate.get("site") or {}
    return {
        **candidate,
        "anchor": str(candidate.get("anchor") or "")[:_LINKUP_JEV_CONTEXT_MAX_CHARS],
        "context": str(candidate.get("context") or "")[:_LINKUP_JEV_CONTEXT_MAX_CHARS],
        "site": {
            **site,
            "title": str(site.get("title") or "")[:_LINKUP_JEV_CONTEXT_MAX_CHARS],
            "description": str(site.get("description") or "")[:_LINKUP_JEV_CONTEXT_MAX_CHARS],
        },
        "_jev_state_limit": _JEV_STATE_MAX_CHARS,
    }


def _linkup_confirm(name: str, candidate: dict, article_title: str, article_host: str) -> float:
    return confirm(name, _bounded_linkup_candidate(candidate), article_title, article_host)


# ------------------------------------------------------------------ one name

def exact_anchor(name: str, links: list[dict], article_host: str) -> dict | None:
    """The first link (in the page's order) whose own text IS the company's name, homonyms.norm_name on both
    sides, and whose host is not excluded -- or None. Only trusted on EXACT_ANCHOR_PUBLISHERS, where it is the
    house style: "PsiQuantum" -> psiquantum.com, "Hone" -> hone.com, "Gallatin AI" -> gallatin.ai."""
    n = norm_name(name)
    if not n:
        return None
    for link in links:
        if norm_name(link["anchor"]) == n and not exclusion(link["host"], article_host):
            return link
    return None


def _proposal(candidate: dict, source_url: str, relay_url: str | None, *, jev_score=None, jev_calls=0,
              rule=None, dry_run=False) -> dict:
    evidence = {"anchor": candidate.get("anchor"), "quote": candidate.get("context"), "from_url": source_url}
    if relay_url:
        evidence["relay_url"] = relay_url
    if candidate.get("site"):
        evidence["site_title"] = candidate["site"].get("title")
    if candidate.get("rejected") is not None and not dry_run:
        evidence["rejected"] = candidate["rejected"]
    if rule:
        evidence["rule"] = rule
    if dry_run:
        evidence["dry_run"] = True
    return {"state": "proposed", "domain": candidate["domain"], "url": f"https://{candidate['domain']}",
            "score": candidate["score"], "jev_score": jev_score, "jev_calls": jev_calls, "auto_rule": rule,
            "evidence": evidence}


def search(name: str, articles: list[dict], fetch=fetch_page, ask=confirm, dry_run: bool = False,
           max_jev_calls: int | None = None) -> dict:
    """Look for `name`'s site in up to MAX_ARTICLES_PER_NAME articles.

    -> a dict ready for storage.upsert_site_candidate (once `jev_calls` and `auto_rule` are popped): state
    'proposed' with the domain, or 'none' with what was looked at and why nothing came of it. `auto_rule` says
    why a proposal is certain enough to queue by itself -- "finsmes_anchor" or "jev" -- and is None for one the
    owner still has to confirm. `articles` carries {"url", "title"}; `fetch` and `ask` are injected so the tests
    never touch the network.

    A fetch may answer with a `final_url` (PageReader's browser, for a Google News relay link): the page's links
    are resolved against it, the publisher is recognised by it, and it is the article the evidence names.
    """
    looked, rejected, jev_calls, near_misses = [], [], 0, []
    for article in articles[:MAX_ARTICLES_PER_NAME]:
        page = fetch(article["url"])
        source_url = page.get("final_url") or article["url"]
        relay_url = article["url"] if source_url != article["url"] else None
        looked.append({"url": article["url"], "status": page["status"]}
                      | ({"final_url": source_url} if relay_url else {}))
        if page["status"] != 200 or not page["html"]:
            continue
        article_host = host_of(source_url)
        links = links_in(page["html"], source_url)
        candidates = rank(name, links, text_of(page["html"]), article_host)
        if candidates:
            rejected = candidates[0]["rejected"]
        # The exact-anchor rule first: certain without a model call, on the publishers whose style it is.
        if registrable(article_host) in EXACT_ANCHOR_PUBLISHERS:
            body_links = links_in(page["body_html"], source_url) if page.get("body_html") else links
            hit = exact_anchor(name, body_links, article_host)
            cand = hit and next((c for c in candidates if c["domain"] == registrable(hit["host"])), None)
            if cand:
                cand = {**cand, "anchor": hit["anchor"], "context": hit["context"] or cand.get("context")}
                return _proposal(cand, source_url, relay_url, jev_calls=jev_calls, rule="finsmes_anchor",
                                 dry_run=dry_run)
        for candidate in candidates:
            if candidate["score"] < SCORE_FLOOR:
                near_misses.append({"domain": candidate["domain"], "score": candidate["score"]})
                break   # sorted, so nothing below is worth a call either
            if max_jev_calls is not None and jev_calls >= max_jev_calls:
                break
            if dry_run:
                return _proposal(candidate, source_url, relay_url, dry_run=True)
            candidate["site"] = site_says(candidate["domain"], fetch=fetch)
            jev_calls += 1
            verdict = ask(name, candidate, article.get("title"), article_host)
            if verdict >= JEV_MIN:
                return _proposal(candidate, source_url, relay_url, jev_score=verdict, jev_calls=jev_calls,
                                 rule="jev" if verdict >= AUTO_ADD_JEV_MIN else None)
            near_misses.append({"domain": candidate["domain"], "score": candidate["score"], "jev": verdict})
    return {"state": "none", "domain": None, "url": None, "score": None, "jev_score": None,
            "jev_calls": jev_calls, "auto_rule": None,
            "evidence": {"looked_at": looked, "near_misses": near_misses[:6], "rejected": rejected[:12]}}


# ------------------------------------------------------------------ Linkup fallback

_LINKUP_MAX_COST_USD = 0.02
_LINKUP_MAX_DOMAINS = 3
_PROFILE_PATH_RE = re.compile(r"/(?:profile|profiles|user|users|people|author|authors)(?:/|$)", re.I)


def _linkup_query(name: str) -> str:
    return f'"{name}" official website'


def _redact_result_url(url: str) -> str:
    if "@" not in url:
        return url
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port is not None else ""
        return urlunsplit((parsed.scheme, host + port, parsed.path, parsed.query, parsed.fragment))
    except ValueError:
        return "[redacted URL]"


def _linkup_rejection(url: str, reason: str, order: int, domain: str | None = None) -> dict:
    return {"url": _redact_result_url(url), "domain": domain, "reason": reason, "result_order": order}


def filter_linkup_results(name: str, results: list[dict] | None, article_url: str) -> tuple[list[dict], list[dict]]:
    """Apply the local URL/domain policy before any candidate page is fetched."""
    article_host = host_of(article_url)
    candidates, rejected, seen = [], [], set()
    for order, result in enumerate(results or []):
        if not isinstance(result, dict):
            rejected.append(_linkup_rejection("", "résultat non fiable", order))
            continue
        raw_url = str(result.get("url") or "").strip()
        try:
            parsed = urlsplit(raw_url)
        except ValueError:
            rejected.append(_linkup_rejection(raw_url, "URL malformée", order))
            continue
        if parsed.scheme.lower() not in ("http", "https"):
            rejected.append(_linkup_rejection(raw_url, "schéma non autorisé", order))
            continue
        if parsed.username or parsed.password or "@" in parsed.netloc:
            rejected.append(_linkup_rejection(raw_url, "credentials dans l'URL", order))
            continue
        try:
            port = parsed.port
        except ValueError:
            rejected.append(_linkup_rejection(raw_url, "port invalide", order))
            continue
        if port not in (None, 80, 443):
            rejected.append(_linkup_rejection(raw_url, f"port {port} non autorisé", order))
            continue
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            rejected.append(_linkup_rejection(raw_url, "hôte absent", order))
            continue
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            rejected.append(_linkup_rejection(raw_url, "IP literal non public", order, host))
            continue
        if _PROFILE_PATH_RE.search(parsed.path or ""):
            rejected.append(_linkup_rejection(raw_url, "page de profil (profile)", order, registrable(host)))
            continue
        try:
            net_security.assert_safe_url(raw_url)
        except Exception as exc:
            rejected.append(_linkup_rejection(raw_url, f"URL non sûre: {exc}", order, registrable(host)))
            continue
        domain = registrable(host)
        if not domain or "." not in domain:
            rejected.append(_linkup_rejection(raw_url, "domaine public non registrable", order, domain))
            continue
        if domain == "startupresearcher.com":
            rejected.append(_linkup_rejection(raw_url, "éditeur Startup Researcher", order, domain))
            continue
        why = exclusion(host, article_host)
        if why:
            rejected.append(_linkup_rejection(raw_url, why, order, domain))
            continue
        score = name_score(name, host)
        if score < SCORE_FLOOR:
            rejected.append(_linkup_rejection(
                raw_url, f"score nom insuffisant ({score:.3f} < {SCORE_FLOOR:.3f})", order, domain))
            continue
        if domain in seen:
            rejected.append(_linkup_rejection(raw_url, "domaine registrable duplicate (dupliqué)", order, domain))
            continue
        if len(candidates) >= _LINKUP_MAX_DOMAINS:
            rejected.append(_linkup_rejection(raw_url, "au-delà de 3 domaines", order, domain))
            continue
        seen.add(domain)
        proof = result.get("snippet") or result.get("content") or ""
        result_name = result.get("name") or result.get("title") or ""
        candidates.append({
            "domain": domain, "url": raw_url, "result_name": result_name,
            "proof": proof, "result_order": order, "score": score,
            "anchor": result_name, "context": proof,
        })
    return candidates, rejected


def _linkup_evidence(name: str, article: dict, candidate: dict, rejected: list[dict], *,
                     jev_score=None) -> dict:
    return {
        "discovery": "linkup_search",
        "searched_name": name,
        "query": _linkup_query(name),
        "source_article_url": article.get("url"),
        "result_url": candidate.get("url"),
        "result_name": candidate.get("result_name") or "",
        "result_order": candidate.get("result_order"),
        "snippet_or_content": candidate.get("proof") or "",
        "anchor": candidate.get("result_name") or "",
        "quote": candidate.get("proof") or "",
        "candidate_domain": candidate.get("domain"),
        "site_title": (candidate.get("site") or {}).get("title", ""),
        "site_description": (candidate.get("site") or {}).get("description", ""),
        "jev_score": jev_score,
        "rejected_domains": rejected,
    }


def _linkup_search_one(name: str, article: dict, reader, *, dry_run: bool, searcher=None, ask=None,
                       max_jev_calls: int | None = None) -> dict:
    """Use Linkup only after the article-link finder returned no proposal."""
    ask = ask or _linkup_confirm
    results = (searcher(name) if searcher is not None else
               linkup_search.search(name, log_usage=not dry_run))
    candidates, rejected = filter_linkup_results(name, results, article.get("url") or "")
    base = {"source_article_url": article.get("url"), "query": _linkup_query(name),
            "result_count": len(results) if isinstance(results, list) else 0,
            "rejected_domains": rejected}
    if not candidates:
        return {"state": "none", "domain": None, "url": None, "score": None, "jev_score": None,
                "evidence": {"discovery": "linkup_search", "searched_name": name, **base}}
    failed = list(rejected)
    jev_calls = 0
    for candidate in candidates:
        if max_jev_calls is not None and jev_calls >= max_jev_calls:
            break
        candidate["site"] = site_says(candidate["domain"], fetch=reader)
        evidence = _linkup_evidence(name, article, candidate, failed)
        if dry_run:
            evidence["dry_run"] = True
            return {"state": "proposed", "domain": candidate["domain"],
                    "url": f"https://{candidate['domain']}",
                    "score": candidate["score"], "jev_score": None, "evidence": evidence,
                    "jev_calls": 0}
        jev_calls += 1
        verdict = ask(name, candidate, article.get("title"), host_of(article.get("url") or ""))
        if verdict >= JEV_MIN:
            evidence["jev_score"] = verdict
            return {"state": "proposed", "domain": candidate["domain"],
                    "url": f"https://{candidate['domain']}",
                    "score": candidate["score"], "jev_score": verdict, "evidence": evidence,
                    "jev_calls": jev_calls}
        failed.append({"domain": candidate["domain"], "url": candidate["url"],
                       "reason": f"Jev {verdict:.3f} < {JEV_MIN}", "jev_score": verdict})
    return {"state": "none", "domain": None, "url": None, "score": None, "jev_score": None,
            "jev_calls": jev_calls,
            "evidence": {"discovery": "linkup_search", "searched_name": name, **base,
                         "rejected_domains": failed}}


def _linkup_entries(limit: int) -> list[dict]:
    from review import _candidate_name
    grouped = {}
    for row in storage.list_news_items_for_linkup_search(limit=limit) or []:
        name = _candidate_name(row.get("title"), row.get("category"))
        if not name or not row.get("url"):
            continue
        key = norm_name(name)
        entry = grouped.setdefault(key, {"name_key": key, "name": name, "articles": []})
        if row["url"] not in {a["url"] for a in entry["articles"]}:
            entry["articles"].append({"url": row["url"], "title": row.get("title"), "news_id": row.get("id")})
    return list(grouped.values())


def process_linkup_search(limit: int = DEFAULT_LIMIT, *, dry_run: bool = True, apply: bool = False,
                          max_cost: float = _LINKUP_MAX_COST_USD,
                          max_jev_cost: float = _JEV_MAX_COST_USD, reader=None) -> dict:
    """Explicit, proposal-only Linkup pass; never used by the background worker."""
    if not math.isfinite(max_cost) or max_cost < 0:
        raise ValueError("--max-cost must be a finite non-negative number")
    if not math.isfinite(max_jev_cost) or max_jev_cost < 0:
        raise ValueError("--max-jev-cost must be a finite non-negative number")
    dry_run = False if apply else True
    entries = _linkup_entries(limit)
    known = storage.get_site_candidates([entry["name_key"] for entry in entries]) if entries else {}
    entries = [entry for entry in entries if known.get(entry["name_key"], {}).get("state") not in
               ("proposed", "used", "rejected")]
    per_call = pricing.compute_cost_usd(linkup_search.MODEL, 0, 0)
    planned_cost = len(entries) * per_call
    if planned_cost > max_cost:
        raise ValueError(f"planned Linkup cost ${planned_cost:.3f} exceeds --max-cost ${max_cost:.3f}")
    max_jev_calls = len(entries) * _LINKUP_MAX_DOMAINS
    max_jev_attempts = max_jev_calls * _JEV_MAX_ATTEMPTS
    per_jev_attempt = pricing.compute_cost_usd(_JEV_COST_MODEL, _JEV_STATE_MAX_UTF8_BYTES, 0)
    planned_jev_cost = max_jev_attempts * per_jev_attempt
    if planned_jev_cost > max_jev_cost:
        raise ValueError(f"planned Jev cost ${planned_jev_cost:.3f} exceeds --max-jev-cost ${max_jev_cost:.3f}")
    totals = {"seen": 0, "proposed": 0, "would_propose": 0, "none": 0, "errors": 0, "jev_calls": 0,
              "linkup_calls": 0, "writes": 0, "names": [e["name"] for e in entries],
              "planned_calls": len(entries), "planned_cost": planned_cost,
              "max_jev_calls": max_jev_calls, "max_jev_attempts": max_jev_attempts,
              "planned_jev_cost": planned_jev_cost}
    print(f"Linkup Search preflight: {len(entries)} nom(s) ciblé(s)")
    for entry in entries:
        print(f"  ciblé: {entry['name']}")
    print(f"  max Linkup: {len(entries)} appel(s), coût max ${planned_cost:.3f} / ${max_cost:.3f}")
    print(f"  max Jev: {max_jev_calls} appel(s), jusqu'à {max_jev_attempts} tentative(s), "
          f"coût max ${planned_jev_cost:.3f} / "
          f"${max_jev_cost:.3f} (borne conservatrice; coût réel potentiellement inférieur)")
    if not entries:
        return totals
    own_reader = reader is None
    reader = reader or PageReader()
    try:
        for entry in entries:
            totals["seen"] += 1
            try:
                old = dict(search(entry["name"], entry["articles"], fetch=reader, ask=_linkup_confirm,
                                  dry_run=dry_run, max_jev_calls=_LINKUP_MAX_DOMAINS))
                old_jev_calls = old.pop("jev_calls", 0)
                totals["jev_calls"] += old_jev_calls
                old.pop("auto_rule", None)
                remaining_jev_calls = max(0, _LINKUP_MAX_DOMAINS - old_jev_calls)
                found = old if old.get("state") == "proposed" else _linkup_search_one(
                    entry["name"], entry["articles"][0], reader, dry_run=dry_run,
                    max_jev_calls=remaining_jev_calls)
                totals["jev_calls"] += found.pop("jev_calls", 0)
                totals["linkup_calls"] += 0 if old.get("state") == "proposed" else 1
                if dry_run:
                    if found["state"] == "proposed":
                        totals["would_propose"] += 1
                        label = "would_propose (candidat préliminaire; Jev non appelé)"
                    else:
                        totals[found["state"]] += 1
                        label = found["state"]
                    print(f"  {entry['name']}: {label} {found.get('domain') or ''}")
                    if found.get("evidence", {}).get("candidate_domain"):
                        print(f"    preuve: {found['evidence']['candidate_domain']} "
                              f"{found['evidence'].get('snippet_or_content') or ''}")
                    continue
                totals[found["state"]] += 1
                current = storage.get_site_candidates([entry["name_key"]]).get(entry["name_key"], {})
                if current.get("state") in ("used", "rejected", "proposed"):
                    continue
                storage.upsert_site_candidate(entry["name_key"], entry["name"], **found)
                totals["writes"] += 1
            except Exception as exc:
                totals["errors"] += 1
                print(f"[site finder linkup] {entry['name']}: {type(exc).__name__}: {exc}")
    finally:
        if own_reader:
            reader.close()
    return totals


# ------------------------------------------------------------------ the queues

def _news_work() -> list[dict]:
    """The "news sans startup" queue: one article each, and the company name guessed from
    the headline by the same function the page labels the row with."""
    from review import _candidate_name
    try:
        rows = storage.list_news_items_to_review(limit=100) or []
    except Exception:
        return []
    out = []
    for row in rows:
        name = _candidate_name(row.get("title"), row.get("category"))
        if name:
            # news_id: the row an automatic add dismisses onto its queue row, as the owner's click does
            out.append({"name": name, "articles": [{"url": row.get("url"), "title": row.get("title"),
                                                    "news_id": row.get("id")}]})
    return out


def _funding_work() -> list[dict]:
    """The prototype's two queues. A counterparty comes with the sources that reported its
    deal -- several articles for one name, which is exactly what `search` takes."""
    from review import funding_queues
    try:
        comps, proto_news, _cparties, err = funding_queues()
    except Exception:
        return []
    if err:
        return []
    out = []
    for company in comps:
        articles = [{"url": s.get("url"), "title": s.get("evidence_quote")} for s in company.get("sources", [])
                    if s.get("url")]
        if articles:
            # pairs: the deals this company would answer, carried exactly as review._add_form sends them
            pairs = [{k: d[k] for k in _PAIR_KEYS} for d in company.get("deals", [])
                     if all(d.get(k) for k in _PAIR_KEYS)]
            # An ACQUIRER only (a listed group, a fund: "most of these names will never be on the map",
            # review._company_rows) is never queued on its own, however sure Jev is that the site is its own:
            # that answers "whose site is this?", not "is this a startup for the map?". A target is.
            auto_ok = any(d.get("side") == "target" for d in company.get("deals", []))
            out.append({"name": company["name"], "articles": articles, "pairs": pairs, "auto_ok": auto_ok})
    for item in proto_news:
        if item.get("candidate") and item.get("url"):
            out.append({"name": item["candidate"], "articles": [{"url": item["url"], "title": item.get("title"),
                                                                 "news_id": item.get("news_id")}]})
    return out


_PAIR_KEYS = ("acquirer_key", "target_key", "side")


def pending(limit: int = DEFAULT_LIMIT, force: bool = False) -> list[dict]:
    """The names worth searching, merged across the three queues and already filtered
    against what has been searched before. One entry per name_key, carrying every article
    the queues offered for it."""
    from datetime import datetime, timedelta, timezone

    merged: dict[str, dict] = {}
    for entry in _news_work() + _funding_work():
        key = norm_name(entry["name"])
        if len(key) < 3:
            continue
        held = merged.setdefault(key, {"name_key": key, "name": entry["name"], "articles": [], "pairs": [],
                                       "auto_ok": False})
        # a name may be added by itself if ANY queue names it as a subject (a round, a target)
        held["auto_ok"] = held["auto_ok"] or entry.get("auto_ok", True)
        for article in entry["articles"]:
            if article.get("url") and article["url"] not in [a["url"] for a in held["articles"]]:
                held["articles"].append(article)
        for pair in entry.get("pairs") or []:
            if pair not in held["pairs"]:
                held["pairs"].append(pair)
    if not merged:
        return []
    try:
        known = storage.get_site_candidates(list(merged))
    except Exception:
        known = {}
    stale_before = (datetime.now(timezone.utc) - timedelta(days=RETRY_NONE_AFTER_DAYS)).isoformat()
    out = []
    for key, entry in merged.items():
        row = known.get(key)
        # `force` re-searches names already answered, which is what improving the finder needs: a verdict stored
        # by a worse version of it is not a reason to stop looking. A name the owner used or rejected is left
        # alone even then -- that one is his answer, not the pass's.
        if row and row["state"] in ("used", "rejected"):
            continue
        if row and not force and not (row["state"] == "none" and str(row.get("searched_at") or "") < stale_before):
            continue
        out.append(entry)
    return out[:limit]


def auto_add(entry: dict, found: dict, rule: str) -> dict:
    """Queue a certain site for ingestion, through the same moves as the owner's "Ajouter" on /review:

      1. storage.enqueue_ingestion -- POST /api/ingest's own write, deduplicated by domain against what is
         already queued or processing, with requested_by_agent='agent' instead of a user;
      2. the proposal stored and marked used (POST /api/review/site/{name_key}), with evidence.auto = true,
         the rule that made it certain and the queue row, so /review and the table say it was not the owner;
      3. every news row behind the name dismissed onto that queue row (POST /api/review/news/{id}/dismiss
         ?queued_ingestion_id=), so the worker points the article at the startup that comes out (migration 033);
      4. the deal counterparties the name stands for queued (POST /api/review/queued-counterparty, 034).

    -> {"id", "url", "is_new"}. The caller pushes a NEW row onto the in-process worker queue (web/background.py
    -- this runs in a thread, where asyncio.Queue is not safe to touch); a row it does not push, from the CLI
    say, is picked up by the ingestion reconciler within _RECONCILE_INTERVAL_S. Steps 3-4 are follow-ups and,
    like the page's, never fail an ingestion that is already queued.
    """
    # No user clicked: the row says the agent queued it (migration 041), shown as "Agent Kinn" to the owner.
    row, is_new = storage.enqueue_ingestion(found["url"], None, requested_by_agent="agent")
    evidence = {**(found.get("evidence") or {}), "auto": True, "auto_rule": rule, "ingestion_id": row["id"]}
    storage.upsert_site_candidate(entry["name_key"], entry["name"], state="proposed", domain=found["domain"],
                                  url=found["url"], score=found.get("score"), jev_score=found.get("jev_score"),
                                  evidence=evidence)
    storage.mark_site_candidate_used(entry["name_key"])
    for article in entry.get("articles") or []:
        if article.get("news_id") is None:
            continue
        try:
            storage.dismiss_news_review(article["news_id"], row["id"])
        except Exception as e:   # already dealt with by the owner, or the base hiccuped: the ingestion stands
            print(f"[site finder] {entry['name']}: news {article['news_id']} not dismissed: {type(e).__name__}: {e}")
    if entry.get("pairs"):
        try:
            storage.queue_counterparty_decisions(row["id"], entry["pairs"])
        except Exception as e:
            print(f"[site finder] {entry['name']}: counterparties not queued: {type(e).__name__}: {e}")
    return {"id": row["id"], "url": found["url"], "is_new": is_new}


def process_pending(limit: int = DEFAULT_LIMIT, dry_run: bool = False, force: bool = False,
                    auto: bool | None = None, reader=None) -> dict:
    """Search every pending name and store what came of it. Never raises on one name: a
    fetch that fails or a model that is down leaves that name for the next pass, exactly
    like the extraction pass next door.

    A certain find (search's `auto_rule`) is queued for ingestion by auto_add when `auto` is on (default:
    auto_add_enabled()). totals["queued"] lists the NEW queue rows as (id, url), for the caller that owns the
    worker queue to push. In a dry run nothing is written and the names that WOULD be added are listed in
    totals["would_add"].

    The articles are read through one PageReader for the whole pass -- at most one browser, closed on the way
    out whatever happens. `reader` is injected by the tests.
    """
    auto = auto_add_enabled() if auto is None else auto
    totals = {"seen": 0, "proposed": 0, "none": 0, "errors": 0, "jev_calls": 0, "already_in_map": 0,
              "auto_added": 0, "queued": [], "would_add": []}
    entries = pending(limit=limit, force=force)
    if not entries:
        return totals
    own_reader = reader is None
    reader = reader or PageReader()
    try:
        for entry in entries:
            totals["seen"] += 1
            try:
                found = search(entry["name"], entry["articles"], fetch=reader, dry_run=dry_run)
                totals["jev_calls"] += found.pop("jev_calls", 0)
                rule = found.pop("auto_rule", None)
                may_add = auto and entry.get("auto_ok", True)
                if found["state"] == "proposed":
                    in_map = storage.get_compspro_by_domains([found["domain"]]) if not dry_run else {}
                    if in_map:
                        row = in_map[found["domain"]]
                        totals["already_in_map"] += 1
                        rule = None
                        found = {"state": "none", "domain": None, "url": None, "score": None, "jev_score": None,
                                 "evidence": {"already_in_map": {"domain": row["domain"], "name": row.get("name")}}}
                if dry_run:
                    totals[found["state"]] += 1
                    tag = ""
                    if rule and may_add:
                        totals["would_add"].append({"name": entry["name"], "domain": found["domain"], "rule": rule})
                        tag = f"  -> AJOUT AUTO ({rule})"
                    elif found["state"] == "proposed":
                        tag = "  -> proposition (Jev non appelé en dry-run)"
                    print(f"  {entry['name']}: {found['state']} {found.get('domain') or ''}{tag}")
                    continue
                if rule and may_add:
                    try:
                        queued = auto_add(entry, found, rule)
                    except Exception as e:
                        # the queue could not be written: the find stays a proposal, for the owner's click
                        print(f"[site finder] {entry['name']}: automatic add failed, left as a proposal: "
                              f"{type(e).__name__}: {e}")
                        storage.upsert_site_candidate(entry["name_key"], entry["name"], **found)
                        totals["proposed"] += 1
                        continue
                    totals["auto_added"] += 1
                    if queued["is_new"]:
                        totals["queued"].append((queued["id"], queued["url"]))
                    print(f"[site finder] {entry['name']}: {found['domain']} queued for ingestion ({rule})")
                    continue
                storage.upsert_site_candidate(entry["name_key"], entry["name"], **found)
                totals[found["state"]] += 1
            except Exception as e:
                totals["errors"] += 1
                print(f"[site finder] {entry['name']}: {type(e).__name__}: {e}")
    finally:
        if own_reader:
            reader.close()
    return totals


def _main() -> None:
    parser = argparse.ArgumentParser(description="Find the site of the companies waiting on /review.")
    parser.add_argument("--run", action="store_true",
                        help="search the pending names, store the proposals and queue the certain ones")
    parser.add_argument("--queue", action="store_true", help="list the pending names without fetching anything")
    parser.add_argument("--dry-run", action="store_true", help="fetch and score, but call no model and write nothing; "
                                                                 "lists the names --run would queue by itself")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--no-auto", action="store_true",
                        help="propose even the certain sites instead of queueing them (as SITE_FINDER_AUTO_ADD=0)")
    parser.add_argument("--force", action="store_true",
                        help="search again the names already answered by the pass (not the ones the owner answered)")
    parser.add_argument("--linkup-search", action="store_true",
                        help="run the bounded Startup Researcher Linkup fallback (dry-run by default)")
    parser.add_argument("--apply", action="store_true",
                        help="with --linkup-search, persist proposals/none states; never queues ingestion")
    parser.add_argument("--max-cost", type=float, default=_LINKUP_MAX_COST_USD,
                        help="with --linkup-search, maximum planned Linkup cost in USD")
    parser.add_argument("--max-jev-cost", type=float, default=_JEV_MAX_COST_USD,
                        help="with --linkup-search, conservative maximum planned Jev cost in USD; "
                             "actual cost may be lower (default: $0.010)")
    args = parser.parse_args()

    if not math.isfinite(args.max_jev_cost) or args.max_jev_cost < 0:
        parser.error("--max-jev-cost must be a finite non-negative number")

    from dotenv import load_dotenv
    load_dotenv()

    if args.apply and not args.linkup_search:
        parser.error("--apply requires --linkup-search")
    if args.apply and args.dry_run:
        parser.error("--apply and --dry-run are mutually exclusive")
    if args.linkup_search:
        totals = process_linkup_search(limit=args.limit, apply=args.apply, max_cost=args.max_cost,
                                       max_jev_cost=args.max_jev_cost)
        if args.apply:
            print(f"{totals['seen']} nom(s) : {totals['proposed']} proposition(s), "
                  f"{totals['none']} sans candidat, {totals['errors']} échec(s), "
                  f"{totals['linkup_calls']} appel(s) Linkup, {totals['writes']} écriture(s)")
        else:
            print(f"{totals['seen']} nom(s) : {totals['would_propose']} candidat(s) préliminaire(s) "
                  f"(would_propose), {totals['none']} sans candidat, {totals['errors']} échec(s), "
                  f"{totals['linkup_calls']} appel(s) Linkup, Jev non appelé, {totals['writes']} écriture(s)")
        return

    if args.queue:
        rows = pending(limit=args.limit, force=args.force)
        for entry in rows:
            print(f"{entry['name']}  ({len(entry['articles'])} article(s))")
        print(f"{len(rows)} nom(s) en attente")
        return
    if not (args.run or args.dry_run):
        parser.error("choose --queue, --dry-run or --run")
    totals = process_pending(limit=args.limit, dry_run=args.dry_run, force=args.force,
                             auto=False if args.no_auto else None)
    print(f"{totals['seen']} nom(s) : {totals['proposed']} proposition(s), {totals['auto_added']} ajout(s) "
          f"automatique(s), {totals['none']} sans candidat, {totals['already_in_map']} déjà dans la carte, "
          f"{totals['errors']} échec(s), {totals['jev_calls']} appel(s) Jev")
    if args.dry_run:
        # Only the exact-anchor rule can be told without a model call; a Jev >= AUTO_ADD_JEV_MIN add shows up
        # on --run alone.
        print(f"{len(totals['would_add'])} ajout(s) automatique(s) en --run :")
        for item in totals["would_add"]:
            print(f"  {item['name']} -> {item['domain']} ({item['rule']})")
    elif totals["queued"]:
        print(f"{len(totals['queued'])} ingestion(s) en file : le serveur les prend au prochain passage "
              f"de son réconciliateur (5 min).")


if __name__ == "__main__":
    _main()
