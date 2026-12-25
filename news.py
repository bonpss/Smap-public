"""Daily news section (2026-10-02): polls the RSS/Atom feeds of a hand-picked
list of media (``news_sources``) and keeps only three kinds of event --

    funding       a round / tour de table
    partnership   a commercial partnership, alliance or signed contract
    acquisition   an acquisition, buyout or merger

Everything else is stored as ``other`` and never shown (see migration 026 for
why rejected items are kept rather than dropped).

Two filters, picked by the ``NEWS_CLASSIFIER`` env switch:

  keywords   accent-insensitive regex rules over title + summary, free and
             instant, run on every item.
  jev        the same rules first, then one Jev Choice question on the items
             they flagged, which confirms or corrects the category. Cheaper in
             calls, but an article the regexes miss never reaches Jev at all.
  jev_all    (default) one Jev question on every article, rules bypassed. The
             measured cost is what decided this: ~320-450 input tokens per
             article at $0.042/M, i.e. under two cents per thousand articles,
             so the three curated media cost about a cent a month to classify
             in full. At that price the pre-filter's only real effect was its
             own blind spot, so it is no longer the default. ``keywords`` stays
             as the free fallback when Jev is unavailable or out of credit.

CLI::

    python news.py --list
    python news.py --add "Maddyness" https://www.maddyness.com/feed/
    python news.py --disable 3
    python news.py --refresh
"""
import argparse
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode
from zoneinfo import ZoneInfo

import httpx
from lxml import etree

import net_security
from native_names import compact_native, native_name_variants
import storage
from news_identity import article_identity

# The news section is dated in the owner's timezone, not UTC: "la journée" ends
# at midnight in Paris, and an article published at 00h30 CEST must not show up
# as yesterday's news.
PARIS = ZoneInfo("Europe/Paris")

CATEGORIES = ("funding", "partnership", "acquisition")
SHOWN_CATEGORIES = CATEGORIES

# A feed's first fetch would otherwise pull in its whole archive and date the
# backlog as news. Only items published within this window are stored at all.
MAX_ITEM_AGE_DAYS = 7
# Feeds are small (a few hundred KB at most); anything larger is not a feed.
_MAX_FEED_BYTES = 4 * 1024 * 1024
_MAX_REDIRECTS = 5
_FEED_TIMEOUT_S = 20
_USER_AGENT = "KinnNewsBot/1.0 (+https://kinn.local)"

# Jev only answers for an item the rules already flagged, so it is choosing
# between four stated options rather than scanning free text: below this
# probability the item is dropped to 'other' instead of being shown with a
# category nobody is confident about.
JEV_MIN_CONFIDENCE = 0.6


CLASSIFIERS = ("jev_all", "jev", "keywords")


def active_classifier() -> str:
    """'jev_all' (default), 'jev' or 'keywords'. Same env-switch convention as
    the other pipeline switches so the filters can be compared on the same feed.
    """
    value = (os.environ.get("NEWS_CLASSIFIER") or "jev_all").strip().lower()
    if value not in CLASSIFIERS:
        raise ValueError(f"NEWS_CLASSIFIER must be one of {', '.join(CLASSIFIERS)}, got {value!r}")
    return value


# ---------------------------------------------------------------- normalisation

def _fold(text: str) -> str:
    """Lowercase and strip accents, so every rule below can be written without
    them -- "lève"/"leve", "rachète"/"rachete", "cède"/"cede" are the same word
    to a headline writer, and French tech media are inconsistent about them in
    titles. Also collapses the typographic apostrophe, which RSS titles mix
    freely with the ASCII one ("s'associe" vs "s'associe").
    """
    text = unicodedata.normalize("NFD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.lower().replace("’", "'").replace("ʼ", "'")


# Query parameters that identify where a click came from, not which article it
# points to: left in the key, the same article arriving from two feeds (or the
# same feed twice with a refreshed campaign tag) would be stored twice.
_TRACKING_PARAMS = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid", "xtor", "ref_", "at_medium", "at_campaign")


def normalize_article_url(url: str) -> str:
    """Dedup key for news_items.url_key: lowercase scheme/host, drop a leading
    "www.", drop the fragment and tracking query params, drop a trailing slash.
    The row's ``url`` column keeps the original, which is what gets linked.
    """
    parts = urlsplit((url or "").strip())
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[len("www."):]
    if parts.port:
        host = f"{host}:{parts.port}"
    query = urlencode([
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not any(k.lower().startswith(p) for p in _TRACKING_PARAMS)
    ])
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), host, path, query, ""))


# ---------------------------------------------------------- home feed grouping
# URL dedup above only identifies copies of an article; distinct publishers have
# different URLs for the *same round*. Group conservatively on the read path: no
# write to the press archive, and a headline without an unambiguous figure stays
# independent rather than risking the loss of another round or an editorial.
_ROUND_AMOUNT = re.compile(
    r"(?<!\w)(\d+(?:[.,]\d+)?)\s*(milliards?|millions?|mds?|m|k|thousands?|bn|billion|b|million)\s*"
    r"(d[' ]?euros?|euros?|€|dollars?|usd|\$)?(?!\w)|"
    r"(?<!\w)([€$])\s*(\d+(?:[.,]\d+)?)\s*(milliards?|millions?|mds?|m|k|bn|billion|b|million)\b",
    re.I,
)
_ROUND_STAGE = re.compile(r"\b(?:series?|serie)\s*([a-e])\b|\b(pre[- ]?seed|amor[cç]age|seed)\b")
_EDITORIAL = re.compile(r"\b(?:coulisses|interview|portrait|analyse|decryptage|why|how|inside|explique)\b")


def _round_identity(title):
    flat = _fold(title)
    if _EDITORIAL.search(flat):
        return None
    amounts = set()
    for m in _ROUND_AMOUNT.finditer(flat):
        # Headlines often give both the financing and the company's valuation.
        # The latter is not a second funding amount.
        before = flat[max(0, m.start() - 15):m.start()]
        after = flat[m.end():m.end() + 18]
        if re.search(r"\bvaluation(?:\s+(?:of|at|to))?\s*$", before) or re.search(r"^\s*(?:pre-money\s+)?valuation\b", after):
            continue
        number, unit, currency = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(5), m.group(6), m.group(4))
        # '20 millions de dollars' puts the currency after the unit with 'de'.
        if not currency and re.match(r"^\s+de\s+dollars?\b", after):
            currency = "dollars"
        # Bare dollar amounts in English headlines have a $ prefix; a bare 'M'
        # without a currency is deliberately not equated with an explicit $/€.
        currency = "usd" if (currency or "").strip() in ("$", "usd", "dollar", "dollars") else (
            "eur" if (currency or "").strip() in ("€", "euro", "euros", "d'euro", "d'euros") else "unknown")
        scale = 1_000_000_000 if unit.startswith(("milliard", "md", "bn", "billion")) or unit == "b" else (
            1_000 if unit.startswith(("k", "thousand")) else 1_000_000)
        amounts.add((round(float(number.replace(",", ".")) * scale), currency))
    if len(amounts) != 1:
        return None
    stage = _ROUND_STAGE.search(flat)
    return next(iter(amounts)), ((stage.group(1) or stage.group(2)) if stage else None)


def group_news_events(items):
    """Keep newest-first cards; coalesce only corroborated funding announcements.

    Requires a linked startup domain, same unambiguous headline amount/currency,
    compatible stage, distinct publishers, and publication within 72 hours. Each
    card preserves the newest article and gives every grouped article a source URL.
    Unknown amounts, publishers, dates and editorial angles remain separate.
    """
    groups = []
    seen_articles = set()
    for item in items:
        # RSS may publish the same article as both a ?p= permalink alias and
        # its final URL. The URL keys differ, but the publisher/title/time do
        # not. Keep the first (newest) card, before cross-publisher grouping.
        identity = article_identity(item)
        article_key = (identity, item.get("category"), ((item.get("startup") or {}).get("domain")))
        if identity is not None and article_key in seen_articles:
            continue
        seen_articles.add(article_key)
        card = dict(item)
        card["sources"] = [{k: item.get(k) for k in ("id", "url", "title", "source_name")}]
        startup = item.get("startup") or {}
        identity = _round_identity(item.get("title") or "") if item.get("category") == "funding" else None
        try:
            when = datetime.fromisoformat(item["published_at"].replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = None
        except (KeyError, ValueError, TypeError):
            when = None
        key = (startup.get("domain") or "").lower().removeprefix("www.")
        match = None
        if key and identity and when and item.get("source_name"):
            amount, stage = identity
            for entry in groups:
                group, gkey, gamount, gstage, gwhen, publishers = entry
                if (gkey == key and gamount == amount and
                    (not gstage or not stage or gstage == stage) and
                    abs(when - gwhen) <= timedelta(hours=72) and
                    item["source_name"] not in publishers):
                    match = (group, publishers)
                    # A first headline may omit the stage. Once a later source
                    # names it, don't also merge a conflicting stage into it.
                    if stage and not gstage:
                        entry[3] = stage
                    break
        if match:
            match[0]["sources"].append(card["sources"][0])
            match[1].add(item["source_name"])
        else:
            groups.append([card, key, identity[0] if identity else None,
                           identity[1] if identity else None, when, {item.get("source_name")}])
    return [group[0] for group in groups]

# ------------------------------------------------------------------- the rules

# Phrases that contain a money/round verb without being about one. Their spans
# are blanked out before the category patterns run, which is why the bare
# "leve" rule below is safe: "X leve le voile sur son produit" -- a staple of
# French tech headlines -- no longer contains "leve" by the time it is matched.
_FALSE_FRIENDS = [
    r"l[ée]?ve le voile",
    r"lev[ée]e? de boucliers",
    r"l[ée]?ve les? (?:yeux|doutes|obstacles|interdictions?|sanctions?|restrictions?)",
    r"l[ée]?ve l'?(?:ambigu|incertitude|interdiction|embargo|option)\w*",
    r"part(?:enariat)? m[ée]dia",
    r"acquisition de (?:comp[ée]tences|connaissances|clients?|trafic|talents?)",
    r"co[uû]t d'acquisition",
    r"rachat de (?:credits?|trimestres?|parts? sociales? de ses salaries)",
]

_RULES: dict[str, tuple[str, ...]] = {
    "funding": (
        r"lev[ée]e? de fonds",
        r"\bl[ée]?ve\b",
        r"\blevent\b",
        r"tour de (?:table|financement)",
        r"\bpre[- ]?seed\b",
        r"\bseed\b",
        r"\bamor[cç]age\b",
        r"\bs[ée]rie [a-e]\b",
        r"\bseries [a-e]\b",
        r"\bfunding\b",
        r"\braises?\b",
        r"\braised\b",
        r"\bfundraising\b",
        r"boucle un (?:tour|financement)",
        r"\bfinancement\b",
        r"\bvalorisation\b",
        r"\bvaluation\b",
        r"\bre[cç]oit un investissement\b",
        r"\binvestissement de\b",
        r"\binvestit dans\b",
        r"entre au capital",
        r"\bsecures?\b .{0,20}(?:funding|round|investment)",
        r"d[ée]croche .{0,25}(?:millions?|milliards?|m€|k€)",
    ),
    "acquisition": (
        r"\bacqui(?:ert|[eè]rent)\b",
        r"\bacquisition\b",
        r"\bacquires?\b",
        r"\bacquired\b",
        r"\brach[eè]te\b",
        r"\brachat\b",
        r"se fait rache?ter",
        r"met la main sur",
        r"prend le contr[oô]le",
        r"passe sous (?:le )?contr[oô]le",
        r"\bfusionne\b",
        # Not a bare "fusion": it is a product name ("Oracle Fusion"), a physics
        # story and a data-processing term far more often than it is a merger --
        # it put "Oracle lance Fusion Claw" in the acquisitions on the first
        # real feed it saw. The merger sense always carries one of these.
        r"fusion[- ](?:acquisition|absorption)",
        r"fusion (?:avec|entre|de .{0,30} et)",
        r"\bmerges?\b",
        r"\bmerger\b",
        # Likewise "cede"/"absorbe" on their own: "cede du terrain", "cede sa
        # place", "absorbe les chocs". Only the divestiture reading is a deal.
        r"\bc[eè]de (?:sa|ses|son) (?:filiale|activite|activit[eé]s?|division|branche|participation|parts?|p[oô]le|unit[eé])",
        r"\babsorbe (?:son|sa|le|la) (?:concurrent|rival|filiale|activit[eé])",
        r"\bbuyout\b",
        r"\btakeover\b",
        r"\bbuys\b",
        r"\bm&a\b",
    ),
    "partnership": (
        r"\bpartenariat\b",
        r"\bpartnership\b",
        r"\bpartners? with\b",
        r"team(?:s)? up with",
        r"s'associe",
        r"s'allie",
        r"\balliance\b",
        r"\bjoint[- ]venture\b",
        r"signe(?:nt)? (?:un|une|son|leur|deux) (?:contrat|partenariat|protocole)",
        r"\bcontrat[- ]cadre\b",
        r"accord (?:commercial|de distribution|strat[ée]gique)",
        r"remporte (?:un|le) (?:contrat|march[ée]|appel d'offres)",
        r"\bs[ée]lectionn[ée]e? par\b",
        r"\bchoisi(?:e|t)? par\b",
        r"\bd[ée]ploie (?:sa|son|ses) .{0,30}(?:chez|avec)\b",
        r"collaboration (?:commerciale|strat[ée]gique|industrielle)",
    ),
}

_COMPILED = {cat: tuple(re.compile(p) for p in patterns) for cat, patterns in _RULES.items()}
_COMPILED_FALSE_FRIENDS = tuple(re.compile(p) for p in _FALSE_FRIENDS)

# Both categories match when one company buys another with money raised, or
# partners with the investor that just funded it. The order is deliberate:
# an acquisition headline routinely carries a sum ("rachete X pour 40 M€"),
# while a round announcement rarely carries an acquisition verb, so on a tie
# the acquisition reading is the likelier one. Partnership comes last because
# "partenariat" shows up as colour in both other kinds of story.
_TIE_BREAK = ("acquisition", "funding", "partnership")


def rule_hits(title: str, summary: str | None = None) -> dict[str, int]:
    """Number of distinct rules each category matches in title + summary."""
    text = _fold(f"{title or ''}\n{summary or ''}")
    for pattern in _COMPILED_FALSE_FRIENDS:
        text = pattern.sub(" ", text)
    return {cat: sum(1 for p in patterns if p.search(text)) for cat, patterns in _COMPILED.items()}


def classify_by_rules(title: str, summary: str | None = None) -> str:
    """'funding' / 'partnership' / 'acquisition' / 'other' from the regex rules
    alone. No confidence is returned: a rule match has none to report, and
    news_items.confidence stays NULL for these rows rather than carrying an
    invented number (migration 026).
    """
    hits = rule_hits(title, summary)
    best = max(hits.values())
    if best == 0:
        return "other"
    return next(cat for cat in _TIE_BREAK if hits[cat] == best)


# ---------------------------------------------------------------- Jev arbitration

_JEV_QUESTION = None


def _jev_question():
    """Built lazily so the keyword path never imports the Jev SDK (and the
    competitor/pipeline modules behind it).
    """
    global _JEV_QUESTION
    if _JEV_QUESTION is None:
        from typesafe_sdk import Choice
        _JEV_QUESTION = Choice(
            instructions=("This is a headline (and lead paragraph) from a tech news outlet. Which single business "
                          "event does the article announce about ONE identified company? Answer about the event the "
                          "article is reporting, not about something it merely mentions in passing as background. An "
                          "article that surveys, recaps or ranks several companies' deals rather than announcing one "
                          "company's own deal is 'other', however much money it totals up."),
            criteria={
                "funding": ("One named company announces it is raising money from investors: a seed, pre-seed, "
                            "Series A/B/C, venture or growth round, a bridge, a debt or grant financing, an equity "
                            "commitment from its shareholders, or a new valuation following such a round. The "
                            "company raising must be an operating business, and the article must be announcing its "
                            "round -- not counting up a market's rounds."),
                "partnership": ("Two companies announce a commercial agreement they entered together: a partnership, "
                                "distribution or reseller agreement, strategic alliance, joint venture, framework "
                                "contract, or one being selected as the other's supplier for a named deployment."),
                "acquisition": ("One company buys another, or a controlling stake in it: an acquisition, buyout, "
                                "takeover, merger, or the sale/divestiture of a business unit."),
                "other": ("Anything else. In particular: a weekly or monthly recap of several deals, a ranking or "
                          "list of the best-funded companies, a market total or trend piece ('X% of the €59M raised "
                          "this quarter'), a venture fund closing its own fund, a product or feature launch, a "
                          "hiring or executive change, a restructuring or change of ownership with no buyer "
                          "announced, an IPO, financial results, an opinion piece, a shutdown or layoff, an award, "
                          "a regulatory decision, an interview or portrait, a conference or event announcement."),
            })
    return _JEV_QUESTION


def classify_by_jev(title: str, summary: str | None, source_name: str | None = None) -> tuple[str, float]:
    """One Jev Choice question on an item the rules already flagged. Returns
    (category, confidence); a top answer below JEV_MIN_CONFIDENCE is reported
    as ('other', confidence) so an unconfident call is stored but not shown.
    """
    from competitor import _jev_client
    from pipeline_v3 import _jev_retry

    # Stripped here as well as in parse_feed, so the rows stored before the
    # boilerplate was recognised are not re-read with it.
    lead = strip_feed_boilerplate(summary)
    state = (f"Outlet: {source_name or 'unknown'}\nHeadline: {title or ''}\n"
             f"Lead: {lead or '(no lead paragraph available)'}")

    @_jev_retry
    def _ask() -> dict[str, float]:
        response = _jev_client().system_one(state=state, questions={"q": _jev_question()})
        storage.log_api_call("news_classification", response.model,
                             response.usage.input_tokens or 0, response.usage.output_tokens or 0)
        return dict(response.answers["q"].probabilities)

    probabilities = _ask()
    top = max(probabilities, key=probabilities.get)
    confidence = float(probabilities[top])
    if top not in CATEGORIES or confidence < JEV_MIN_CONFIDENCE:
        return "other", confidence
    return top, confidence


def classify(title: str, summary: str | None, source_name: str | None = None,
             classifier: str | None = None) -> tuple[str, float | None, str]:
    """Returns (category, confidence, classifier_used). classifier_used names who
    actually decided this row, which is not the same as the mode: in 'jev' mode
    an item the rules reject never reaches Jev, so it is recorded as a keyword
    decision rather than misattributing a call that was never made.
    """
    classifier = classifier or active_classifier()
    if classifier == "jev_all":
        category, confidence = classify_by_jev(title, summary, source_name)
        return category, confidence, "jev"
    rules_category = classify_by_rules(title, summary)
    if classifier == "keywords" or rules_category == "other":
        return rules_category, None, "keywords"
    category, confidence = classify_by_jev(title, summary, source_name)
    return category, confidence, "jev"


# ------------------------------------------------------- linking to a startup

# Which of the three shown categories the article announces is only half the
# story; the other half is who it happened to. An article is pointed at its
# compspro row when the base already knows that company, and left in the
# 'unknown' state (the owner's "a revoir" list) when it does not -- a funding
# round in a curated medium being exactly the signal that a startup is worth
# adding to the map.
#
# Candidates have to be generated here rather than asked for: Jev only answers
# closed questions (Choice/Noul/Score), so "which company is this article
# about?" is not something it can be asked. Known names are matched against
# the article's own words, then each candidate is put to Jev as the closed
# question it can answer -- "is this article about THIS company?".
MATCHERS = ("jev", "names", "off")

# A wrong link credits one startup with another's funding round, which is worse
# than no link: an unlinked article is still in the 'unknown' list, where it is
# merely waiting to be read. So ambiguity is sent to review rather than
# guessed, and the bar sits well above JEV_MIN_CONFIDENCE, which only decides
# whether an article is shown at all.
#
# Measured over the 17 deal articles stored on 2026-10-03 (19 Jev calls), the
# answers are close to bimodal:
#
#   0.00              every false candidate, without exception -- 'Adaptive' on
#                     an article about StudyStash, 'Solafune' on Good Tape,
#                     'BlockComp' on FRANK. Jev does not hedge on these.
#   0.93 - 1.00       ten of the eleven true links (ElevenLabs twice, Stability
#                     AI, VoltaBack, Osavul, Deepslate, Foundational, Joe AI,
#                     Restate, Blackswan Space).
#   0.47              Inbolt, the one true link that is genuinely hard: its
#                     headline ("Apres Stellantis, Toyota et Ford, Inbolt leve
#                     11 millions d'euros et vise les data centers") names
#                     three car makers before the subject, Maddyness ships no
#                     lead paragraph at all, and the data-centre angle does not
#                     obviously match a profile about vision for industrial
#                     robots. Stripping the boilerplate lead moved this one
#                     DOWN, 0.67 -> 0.47: the self-referential sentence was
#                     inflating the score by repeating the headline, not
#                     informing it.
#
# 0.75 is therefore in the empty band between the hard case and the clear ones.
# It accepts nothing a coincidence has scored, and it sends Inbolt to the
# review list -- a false negative costs the owner one glance, a false positive
# puts somebody else's round on a startup's page. Re-measure with
# `--rematch --matcher jev --dry-run` before moving it: 17 articles is a first
# reading, not a calibration.
MATCH_MIN_CONFIDENCE = 0.75

# Names that are ordinary words show up as candidates on unrelated articles
# ('Round' matched "in a Series A round" on four of the first seventeen deal
# articles). They are not filtered out here -- that is what the confirmation
# question is for -- but an article is not allowed to spend an unbounded number
# of calls either. Longest name first, since a long name matching is far less
# likely to be a coincidence than a short one.
_MAX_CANDIDATES = 5

# A compspro name tokenizes to at most this many tokens; measured from the
# index itself at build time, this is only the ceiling the measurement is
# allowed to reach, so one absurd row cannot make every article generate
# 40-token n-grams.
_MAX_NAME_TOKENS_CEILING = 8

_STARTUP_INDEX: dict[str, list[dict]] | None = None
_STARTUP_INDEX_MAX_TOKENS = 1


def active_matcher() -> str:
    """'jev' (default), 'names' or 'off'. Mirrors active_classifier's env-switch
    convention: 'names' links on the name match alone (free, and what the
    false-positive measurement in migration 027 was made with), 'off' leaves
    every row 'pending'.
    """
    value = (os.environ.get("NEWS_MATCHER") or "jev").strip().lower()
    if value not in MATCHERS:
        raise ValueError(f"NEWS_MATCHER must be one of {MATCHERS}, got {value!r}")
    return value


def fold_text(value: str | None) -> str:
    """Lowercased and stripped of accents, so 'Qonto' matches 'QONTO' and
    'Ubitransport' matches 'UbiTransport'. Same accent-insensitive convention
    as the keyword rules, which have their own copy of it for a different shape
    of input (regex patterns rather than tokens).
    """
    decomposed = unicodedata.normalize("NFKD", value or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def name_tokens(value: str | None) -> list[str]:
    """Alphanumeric runs of a name or an article, in order.

    Tokenizing BOTH sides is what makes the punctuation in a name stop
    mattering: 'Ask-AI', 'Ask AI' and 'ask.ai' all tokenize to ['ask', 'ai'],
    so the index keys the article's own spelling whichever one compspro holds.
    It is also why an article's text is never regex-searched for 3265 names --
    the n-grams of one headline are looked up in a dict instead.
    """
    return re.findall(r"[a-z0-9]+", fold_text(value))


_NATIVE_KEY_PREFIX = "\x00native:"
_MIN_NATIVE_NAME_CHARS = 3


def _native_text(value: str | None) -> str:
    """Letters/numbers from a native-script value, with punctuation and spaces removed.

    CJK and Japanese do not put spaces between words, so treating them as ordinary
    word tokens would either make the whole headline one token or split a company
    name into unusable single characters. Native names are therefore indexed as
    compact exact strings and looked up as substrings; the minimum length keeps
    short generic labels (for example ``東京``) out of the candidate pool.
    """
    return compact_native(value)


def _native_key(value: str | None) -> str | None:
    compact = _native_text(value)
    if (len(compact) < _MIN_NATIVE_NAME_CHARS or compact not in native_name_variants(value)
            or not any(ord(c) > 127 for c in compact)):
        return None
    return _NATIVE_KEY_PREFIX + compact


def _native_keys(value: str | None) -> tuple[str, ...]:
    return tuple(_NATIVE_KEY_PREFIX + variant for variant in native_name_variants(value)
                 if len(variant) >= _MIN_NATIVE_NAME_CHARS)


def _native_runs(value: str | None) -> list[str]:
    return [match.group(0) for match in re.finditer(r"[^\W\d_]+", value or "", re.UNICODE)]


def _startup_index(rebuild: bool = False) -> tuple[dict[str, list[dict]], int]:
    """{tokenized name: [startup, ...]} over every row in compspro, plus the
    longest key's token count.

    A list per key because two rows can share a display name (11 of 3265 on
    2026-10-03): both become candidates and the confirmation question tells
    them apart by their descriptions. Built once and cached -- refresh_all
    rebuilds it each pass, so a startup ingested between two passes is matched
    by the next one.
    """
    global _STARTUP_INDEX, _STARTUP_INDEX_MAX_TOKENS
    if _STARTUP_INDEX is None or rebuild:
        index: dict[str, list[dict]] = {}
        for row in storage.list_startups_for_news_matching():
            for value in (row.get("name"), _domain_label(row.get("domain"))):
                tokens = name_tokens(value)
                # A one- or two-character key ('Ai', 'Go') would match a word
                # of nearly every article and tell the confirmation question
                # nothing it could act on.
                if not tokens or len("".join(tokens)) < 3:
                    continue
                key = " ".join(tokens)
                if len(tokens) > _MAX_NAME_TOKENS_CEILING:
                    continue
                bucket = index.setdefault(key, [])
                if not any(s["id"] == row["id"] for s in bucket):
                    bucket.append(row)
            for native_key in _native_keys(row.get("name_native")):
                bucket = index.setdefault(native_key, [])
                if not any(s["id"] == row["id"] for s in bucket):
                    bucket.append(row)
        _STARTUP_INDEX = index
        _STARTUP_INDEX_MAX_TOKENS = max((len(k.split()) for k in index), default=1)
    return _STARTUP_INDEX, _STARTUP_INDEX_MAX_TOKENS


def _domain_label(domain: str | None) -> str | None:
    """'elevenlabs' from 'elevenlabs.io' -- the second name a startup is known
    by, and the one an article uses when it writes the product rather than the
    legal name. The public suffix is dropped whole ('tech.eu' -> 'tech'), which
    is good enough here: the label only ever has to produce a candidate, and a
    wrong one is rejected by the confirmation question.
    """
    host = (domain or "").strip().lower()
    if not host or "." not in host:
        return host or None
    return host.split(".")[0] or None


def find_startup_candidates(title: str, summary: str | None = None,
                            index: tuple[dict[str, list[dict]], int] | None = None) -> list[dict]:
    """Known startups whose name appears in the article's words, longest name
    first. Pure lookup, no API call: this is the candidate list the
    confirmation question then accepts or rejects one by one.
    """
    lookup, max_tokens = index or _startup_index()
    tokens = name_tokens(f"{title or ''} {summary or ''}")
    seen: dict[str, dict] = {}
    for size in range(1, min(max_tokens, len(tokens)) + 1):
        for start in range(len(tokens) - size + 1):
            key = " ".join(tokens[start:start + size])
            for startup in lookup.get(key, ()):
                # A startup matched by both its name and its domain label is
                # one candidate, not two; the longer match is the one reported.
                previous = seen.get(startup["id"])
                if previous is None or len(key) > len(previous["matched_on"]):
                    seen[startup["id"]] = {**startup, "matched_on": key, "matched_on_native": False}
    native_keys = [key for key in lookup if key.startswith(_NATIVE_KEY_PREFIX)]
    for run in _native_runs(f"{title or ''} {summary or ''}"):
        variants = native_name_variants(run)
        exact = next((variant for variant in variants if _NATIVE_KEY_PREFIX + variant in lookup), None)
        if exact:
            keys = [_NATIVE_KEY_PREFIX + exact]
        else:
            # Keep the historical substring behavior for native names in prose,
            # but never use a shortened legal-name variant as an arbitrary prefix.
            keys = [key for key in native_keys
                    if key[len(_NATIVE_KEY_PREFIX):] in run
                    and not any(other != key and other.startswith(key) for other in native_keys)]
        for key in keys:
            matched_on = key[len(_NATIVE_KEY_PREFIX):]
            for startup in lookup.get(key, ()):
                previous = seen.get(startup["id"])
                if (previous is None
                        or (previous["matched_on_native"] and len(matched_on) > len(previous["matched_on"]))):
                    seen[startup["id"]] = {**startup, "matched_on": matched_on, "matched_on_native": True}
    return sorted(seen.values(), key=lambda s: (-len(s["matched_on"]), s["name"] or ""))


_JEV_MATCH_QUESTION = None


def _jev_match_question():
    """The confirmation question. The candidate's own description is what
    separates roundtreasury.com from the word "round", but it travels in the
    state rather than the question, so the question itself is built once --
    lazily, like _jev_question, so the 'names' and 'off' matchers never pull in
    the Jev SDK.
    """
    global _JEV_MATCH_QUESTION
    if _JEV_MATCH_QUESTION is not None:
        return _JEV_MATCH_QUESTION
    from typesafe_sdk import Choice
    _JEV_MATCH_QUESTION = Choice(
        instructions=("Below is a tech news article (outlet, headline, lead paragraph) and the profile of ONE "
                      "company taken from a startup database. The company's name was found in the article's text, "
                      "but that match may be a coincidence: many startups are named after ordinary words that "
                      "appear in funding prose. Decide whether the article is reporting on THIS company -- the same "
                      "real-world business as the profile, not merely another company that happens to share the "
                      "name, and not a word that happens to be spelled like it."),
        criteria={
            "yes": ("The article is about this company: it is the subject of the event being announced, or one of "
                    "the two parties to the partnership or acquisition. The business the article describes matches "
                    "the profile's line of work, or the article names its website or founders."),
            "no": ("The article is not about this company. In particular: the name appears only as an ordinary "
                   "word of the sentence ('a Series A round', 'a light touch', 'an adaptive model') rather than as "
                   "a company; or it names a different, unrelated business that happens to share the name; or this "
                   "company is only mentioned in passing as background, a comparison, a competitor or a previous "
                   "investor, while the event is about somebody else."),
        })
    return _JEV_MATCH_QUESTION


def confirm_startup_with_jev(title: str, summary: str | None, source_name: str | None,
                             startup: dict) -> float:
    """Jev's probability that the article is about this candidate. One closed
    question, the shape Jev answers; the caller compares it to
    MATCH_MIN_CONFIDENCE.
    """
    from competitor import _jev_client
    from pipeline_v3 import _jev_retry

    lead = strip_feed_boilerplate(summary)
    state = (f"ARTICLE\nOutlet: {source_name or 'unknown'}\nHeadline: {title or ''}\n"
             f"Lead: {lead or '(no lead paragraph available)'}\n\n"
             f"CANDIDATE COMPANY FROM THE DATABASE\n{_startup_profile(startup)}")

    @_jev_retry
    def _ask() -> dict[str, float]:
        response = _jev_client().system_one(state=state, questions={"q": _jev_match_question()})
        storage.log_api_call("news_startup_match", response.model,
                             response.usage.input_tokens or 0, response.usage.output_tokens or 0)
        return dict(response.answers["q"].probabilities)

    probabilities = _ask()
    return float(probabilities.get("yes", 0.0))


def _startup_profile(startup: dict) -> str:
    description = (startup.get("description") or "").strip()
    if len(description) > 700:
        description = description[:700].rsplit(" ", 1)[0] + "..."
    native = (startup.get("name_native") or "").strip()
    native_line = f"\nNative name: {native}" if native else ""
    return (f"Name: {startup.get('name')}\n"
            f"Website: {startup.get('domain') or startup.get('website') or 'unknown'}"
            f"{native_line}\n"
            f"What it does: {description or '(no description on file)'}")


def match_startup(title: str, summary: str | None, source_name: str | None = None,
                  matcher: str | None = None,
                  index: tuple[dict[str, list[dict]], int] | None = None) -> tuple[str | None, float | None, str, int, str | None]:
    """(startup_id, confidence, match_state, jev_calls, candidate_id) for one article.

    'linked' with the best confirmed candidate, 'unknown' when there is no
    candidate or none clears MATCH_MIN_CONFIDENCE -- which is the "a revoir"
    list, and the answer to "the startup is not in the database". The rejected
    candidates' best confidence is still returned, so a near miss is visible
    when the bar is being tuned, and so is WHICH startup it was: candidate_id
    is that refused startup (migration 063), for /review to offer the owner --
    'unknown' only, None everywhere else, including the matchers that ask Jev
    nothing ('off', 'names') and an article with no candidate at all.
    """
    matcher = matcher or active_matcher()
    if matcher == "off":
        return None, None, "pending", 0, None
    candidates = find_startup_candidates(title, summary, index)
    if matcher == "names":
        # Native matches are unsafe for the zero-call matcher, so discard them
        # before the cap; otherwise they could hide a safe Latin candidate.
        candidates = [candidate for candidate in candidates
                      if not candidate.get("matched_on_native")]
    elif matcher == "jev":
        # Native matches are useful when the title is entirely native, but a
        # Latin name or domain match is a stronger use of the fixed Jev budget.
        candidates = sorted(candidates, key=lambda candidate: (
            candidate.get("matched_on_native", False),
            -len(candidate.get("matched_on", "")),
            candidate.get("name") or "",
        ))
    candidates = candidates[:_MAX_CANDIDATES]
    if not candidates:
        return None, None, "unknown", 0, None
    if matcher == "names":
        # Compact native-script matching is deliberately substring-based because
        # CJK/Japanese headlines do not provide reliable word boundaries. That
        # makes even a unique native candidate unsafe for this zero-call matcher:
        # it could be a shorter name inside a longer company name. Keep native
        # candidates available to Jev, but never auto-link them here. Latin and
        # domain-label matching retain the existing names-mode behavior.
        return candidates[0]["id"], None, "linked", 0, None

    calls = 0
    best: tuple[float, dict] | None = None
    for candidate in candidates:
        full = storage.get_company_by_id(candidate["id"]) or candidate
        confidence = confirm_startup_with_jev(title, summary, source_name, full)
        calls += 1
        if best is None or confidence > best[0]:
            best = (confidence, candidate)
        # A confident yes ends the questioning: the remaining candidates are
        # shorter matches on the same article, and an article announces one
        # company's event (that is what the category question already decided).
        if confidence >= MATCH_MIN_CONFIDENCE:
            break
    confidence, candidate = best
    if confidence >= MATCH_MIN_CONFIDENCE:
        return candidate["id"], confidence, "linked", calls, None
    return None, confidence, "unknown", calls, candidate["id"]


# ----------------------------------------------------------------- feed fetching

def fetch_feed(url: str) -> bytes:
    """GET a feed with the same per-hop SSRF re-validation and streaming size
    cap as main._safe_httpx_download -- a feed URL is owner-supplied, but it is
    still an outbound request to an address that can redirect anywhere, and
    net_security is the one place that decides what is reachable.
    """
    current = url
    with httpx.Client(timeout=_FEED_TIMEOUT_S) as client:
        for _ in range(_MAX_REDIRECTS + 1):
            net_security.assert_safe_url(current)
            with client.stream("GET", current, follow_redirects=False,
                               headers={"User-Agent": _USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8"}) as resp:
                location = resp.headers.get("location") if resp.is_redirect else None
                if location:
                    current = urljoin(str(resp.url), location)
                    continue
                resp.raise_for_status()
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body.extend(chunk)
                    if len(body) > _MAX_FEED_BYTES:
                        raise ValueError(f"Feed {url!r} exceeds the {_MAX_FEED_BYTES}-byte limit.")
                return bytes(body)
    raise net_security.UnsafeURLError(f"Too many redirects for {url!r}.")


def _text(element) -> str | None:
    if element is None:
        return None
    text = " ".join((element.text or "").split())
    return text or None


def _localname(element) -> str:
    return etree.QName(element).localname if isinstance(element.tag, str) else ""


def _child(node, *names: str):
    """First direct child whose *local* name matches, whatever its namespace.

    Every lookup goes through this rather than node.find("title"), because the
    three feed dialects disagree on namespacing and a namespace-exact lookup
    silently returns nothing for the ones it wasn't written for: RSS 2.0 leaves
    its elements bare, Atom puts them in its own namespace, and RSS 1.0/RDF
    (Le Monde Informatique, among others) namespaces everything under
    purl.org/rss/1.0 -- which read as an RSS 2.0 feed parses into zero usable
    items, since title/link/pubDate are all "missing".
    """
    wanted = set(names)
    for child in node:
        if _localname(child) in wanted:
            return child
    return None


def _entry_link(node) -> str | None:
    """The article's URL. RSS carries it as <link>text</link>, Atom as
    <link rel="alternate" href="..."/>; <guid> is the last resort, and only
    when it happens to be a URL (it is formally just an opaque id).
    """
    for child in node:
        if _localname(child) != "link":
            continue
        text = _text(child)
        if text:
            return text
        href = child.get("href")
        if href and (child.get("rel") or "alternate") == "alternate":
            return href
    return _text(_child(node, "guid", "id"))


_TAG_RE = re.compile(r"<[^>]+>")


def _plain(value: str | None, limit: int = 600) -> str | None:
    """Feed summaries are HTML fragments. Only their text is ever stored, so
    nothing a feed carries can reach the page as markup even if the render path
    changes later; truncated, since the UI shows two lines of it.
    """
    if not value:
        return None
    import html as html_module
    text = " ".join(html_module.unescape(_TAG_RE.sub(" ", value)).split())
    if not text:
        return None
    return text if len(text) <= limit else text[:limit - 1] + "…"


# WordPress's "the post X appeared first on Y" footer, which some feeds carry as
# the whole of their <description>. Measured 2026-10-03: this was 10 of 10
# Maddyness items, i.e. the entire French source had a self-referential
# sentence where its lead paragraph should be. It is worse than an empty
# summary -- it is the title again plus the outlet's name, so both Jev
# questions were paying for tokens that told them nothing while looking like
# context, and it is what held the Inbolt link to 0.67 instead of the 0.95+
# every other true link scored.
_BOILERPLATE_SUMMARY_RE = re.compile(
    r"^\s*(?:l[’']article|the post|cet article|this post)\b.*?"
    r"(?:est apparu en premier sur|appeared first on|a été publié sur|was first published on)\b.*$",
    re.IGNORECASE | re.DOTALL)


def strip_feed_boilerplate(summary: str | None) -> str | None:
    """None for a summary that is only a feed's self-reference, so the Jev
    questions are told honestly that there is no lead paragraph rather than
    being handed the title a second time dressed as one.
    """
    if not summary:
        return None
    if _BOILERPLATE_SUMMARY_RE.match(summary.strip()):
        return None
    return summary


def _parse_date(value: str | None) -> datetime | None:
    """RSS pubDate (RFC 822) or Atom published/updated (RFC 3339)."""
    if not value:
        return None
    value = value.strip()
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        parsed = None
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        # A feed that gives no offset is read as Paris time, not UTC: these are
        # French outlets, and reading 23h30 local as UTC would file an evening
        # article under the next day.
        parsed = parsed.replace(tzinfo=PARIS)
    return parsed.astimezone(timezone.utc)


def parse_feed(raw: bytes) -> list[dict]:
    """RSS 2.0 or Atom -> [{title, url, summary, published_at}], newest first as
    the feed ordered them. Items without a title, a link or a parseable date are
    skipped (migration 026: an undated item would look like today's news forever).

    The parser is built with entity resolution, DTD loading and network access
    all off: a feed is remote XML, and the defaults would make it an XXE and
    billion-laughs vector.
    """
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False,
                             dtd_validation=False, huge_tree=False, recover=True)
    root = etree.fromstring(raw, parser=parser)
    if root is None:
        raise ValueError("Feed is not parseable XML.")

    items = []
    for node in root.iter():
        tag = etree.QName(node).localname if isinstance(node.tag, str) else ""
        if tag not in ("item", "entry"):
            continue
        title = _text(_child(node, "title"))
        link = _entry_link(node)
        summary = _text(_child(node, "description", "summary")) or _text(_child(node, "content", "encoded"))
        published = _text(_child(node, "pubDate", "published", "updated", "date"))
        published_at = _parse_date(published)
        if not title or not link or not link.startswith(("http://", "https://")) or published_at is None:
            continue
        items.append({
            "title": _plain(title, limit=300),
            "url": link,
            "summary": strip_feed_boilerplate(_plain(summary)),
            "published_at": published_at,
        })
    return items


# ------------------------------------------------------------- relay feeds

# Some media can't be polled directly: finsmes.com sits behind a Cloudflare
# challenge that blocks every request from the VPS (feed, atom, wp-json alike),
# and its old Feedburner mirror froze in April 2026. Google News' site: search
# RSS relays it fresh instead, with three quirks handled here: every title ends
# in " - <Publisher>", the "summary" is only the title again, and the link is a
# news.google.com redirect (fine for a reader's click, unfetchable by plain HTTP:
# relay_reader.py reads it with a headless Chromium).
_GOOGLE_NEWS_HOSTS = ("news.google.com",)
_PUBLISHER_SUFFIX_RE = re.compile(r"\s+[-\u2013\u2014|]\s+[^-\u2013\u2014|]{2,60}$")
# WordPress tag/category/location listing pages ("Deerfield Beach Archives")
# that Google News indexes alongside articles. Not news.
_ARCHIVE_PAGE_RE = re.compile(r"\barchives?\s*$", re.IGNORECASE)


def is_relay_feed(feed_url: str | None) -> bool:
    return (urlsplit(feed_url or "").hostname or "").lower() in _GOOGLE_NEWS_HOSTS


def is_relay_url(url: str | None) -> bool:
    return is_relay_feed(url)


def clean_relay_entry(entry: dict) -> dict | None:
    """-> the entry with the publisher suffix stripped and the echo summary
    dropped, or None when it is an archive/listing page rather than an article."""
    title = _PUBLISHER_SUFFIX_RE.sub("", (entry.get("title") or "").strip()).strip()
    if not title or _ARCHIVE_PAGE_RE.search(title):
        return None
    return {**entry, "title": title, "summary": None}


# Startup Researcher (news_sources.id 15): its Google News relay carries no summary and its
# url is a news.google.com redirect, so the matcher (find_startup_candidates/confirm_startup_with_jev)
# otherwise sees only the headline -- no domain, no lead, nothing to tokenize or confirm against.
# Scoped to this one source by id OR by its configured site_url host, never to every relay feed:
# FinSMEs' relay already has a working path (news_facts reads its full text for extraction, and its
# headlines carry enough on their own for matching) and must not be touched.
_RELAY_MATCH_SOURCE_IDS = (15,)
_RELAY_MATCH_HOSTS = ("startupresearcher.com",)
_RELAY_MATCH_TEXT_LIMIT = 600  # same order as a feed summary (_plain's default cap)


def _wants_relay_match_text(source: dict) -> bool:
    host = (urlsplit(source.get("site_url") or "").hostname or "").lower().removeprefix("www.")
    return source.get("id") in _RELAY_MATCH_SOURCE_IDS or host in _RELAY_MATCH_HOSTS


# One request/second to the publisher, process-wide: measured 2026-11-14, five sequential reads
# with no pause got the VPS 429'd by startupresearcher.com on every one. Same Throttle class as
# funding/sources.py's Google News politeness (adaptive: slows further on a 429, drifts back down
# on a run of successes), its own instance since this is a different host with its own limit.
_RELAY_MATCH_THROTTLE = None
_RELAY_MATCH_BROWSER = None


def _relay_match_throttle():
    global _RELAY_MATCH_THROTTLE
    if _RELAY_MATCH_THROTTLE is None:
        from funding.sources import Throttle
        _RELAY_MATCH_THROTTLE = Throttle(1.0)
    return _RELAY_MATCH_THROTTLE


def _relay_match_browser():
    global _RELAY_MATCH_BROWSER
    if _RELAY_MATCH_BROWSER is None:
        import atexit
        from relay_reader import ChromiumReader
        _RELAY_MATCH_BROWSER = ChromiumReader(label="news matcher")
        atexit.register(_RELAY_MATCH_BROWSER.close)
    return _RELAY_MATCH_BROWSER


def _relay_article_text_for_matching(gnews_url: str) -> str | None:
    """Short, bounded article text for the matcher only -- never written to news_items.summary.

    Resolves the Google News relay link with the existing decoder (funding.sources.gn_decode) to the
    canonical Startup Researcher URL, then reads it with the project's existing article reader
    (news_facts.fetch_article), paced through _relay_match_throttle and retried once on a 429/503. Any
    failure along the way -- decode, HTTP 403/404, timeout, browser, empty or unparseable content --
    returns None, which makes the caller fall back to today's title-only matching.
    """
    try:
        from funding.sources import gn_decode
        target = gn_decode(gnews_url)
        if not target:
            return None
        from news_facts import fetch_article
        throttle = _relay_match_throttle()
        throttle.wait()
        article = fetch_article(target)
        if article.get("status") in (429, 503):
            # The VPS's plain HTTP path is blocked by this publisher, while the existing Chromium
            # reader gets 200 (canary 2026-11-14). Reuse one browser per process/run, as relay feeds do.
            page = _relay_match_browser().read(target)
            from news_facts import article_of
            article = article_of(page, target)
            throttle.slow_down()
        else:
            throttle.ok()
        text = (article.get("text") or "").strip()
        if not text:
            return None
        return text if len(text) <= _RELAY_MATCH_TEXT_LIMIT else \
            text[:_RELAY_MATCH_TEXT_LIMIT].rsplit(" ", 1)[0] + "..."
    except Exception:
        return None


# --------------------------------------------------------------------- refresh

def refresh_source(source: dict, classifier: str | None = None, now: datetime | None = None,
                   matcher: str | None = None,
                   index: tuple[dict[str, list[dict]], int] | None = None) -> dict:
    """Fetch, classify and match one source's feed. Returns a per-source count
    dict; raises on a fetch/parse failure (the caller records it on the source
    row).
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=MAX_ITEM_AGE_DAYS)
    entries = parse_feed(fetch_feed(source["feed_url"]))
    if is_relay_feed(source["feed_url"]):
        entries = [c for c in (clean_relay_entry(e) for e in entries) if c is not None]

    fresh = [e for e in entries if e["published_at"] >= cutoff]
    keys = {e["url"]: normalize_article_url(e["url"]) for e in fresh}
    known = storage.existing_news_keys(sorted(set(keys.values())))

    matcher = matcher or active_matcher()
    counts = {"seen": len(entries), "new": 0, "kept": 0, "jev_calls": 0,
              "linked": 0, "to_review": 0, "facts_queued": 0}
    for entry in fresh:
        key = keys[entry["url"]]
        if key in known:
            continue
        # Guards against a feed carrying the same article twice in one pass,
        # which would hit url_key's unique index on the second insert.
        known.add(key)
        category, confidence, used = classify(entry["title"], entry["summary"], source.get("name"), classifier)
        if used == "jev":
            counts["jev_calls"] += 1
        row = storage.save_news_item({
            "source_id": source["id"],
            "url": entry["url"],
            "url_key": key,
            "title": entry["title"],
            "summary": entry["summary"],
            "published_at": entry["published_at"].isoformat(),
            "category": category,
            "classifier": used,
            "confidence": confidence,
        })
        counts["new"] += 1
        if category not in SHOWN_CATEGORIES:
            continue
        counts["kept"] += 1
        # Only a shown article is worth a matcher call, and only one that was
        # actually inserted: save_news_item returns None when another pass won
        # the url_key race, and that pass is matching the row itself.
        if row is None or matcher == "off":
            continue
        try:
            match_summary = entry["summary"]
            if _wants_relay_match_text(source):
                match_summary = _relay_article_text_for_matching(entry["url"]) or match_summary
            startup_id, match_confidence, state, match_calls, candidate_id = match_startup(
                entry["title"], match_summary, source.get("name"), matcher, index)
            counts["jev_calls"] += match_calls
            storage.set_news_item_match(row["id"], startup_id, match_confidence, state, candidate_id)
            counts["linked" if state == "linked" else "to_review"] += 1
            # A linked funding article is the one kind worth extracting into a round
            # (migration 030). Queued, not extracted here: the extraction fetches the
            # article and calls Mistral, which has no business inside a feed sweep that
            # must stay fast and free. news_facts.py drains the queue -- a relay link
            # (FinSMEs via Google News) included: news_facts reads it through
            # relay_reader's headless Chromium, and sources the round to the publisher.
            if state == "linked" and category == "funding":
                storage.queue_news_item_for_facts(row["id"])
                counts["facts_queued"] += 1
        except Exception as e:
            # The article is stored and shown either way; it just stays
            # 'pending' until the next --rematch. Losing the whole feed's
            # remaining items over one matcher failure would be the worse
            # trade, same reasoning as refresh_all's per-source guard.
            print(f"[news] matching {entry['url']} failed, left pending: {type(e).__name__}: {e}")
    return counts


def refresh_all(classifier: str | None = None, matcher: str | None = None) -> dict:
    """Refresh every active source. One source failing never stops the others:
    its error is written to news_sources.last_error and the sweep moves on.
    """
    totals = {"sources": 0, "failed": 0, "seen": 0, "new": 0, "kept": 0, "jev_calls": 0,
              "linked": 0, "to_review": 0, "facts_queued": 0}
    matcher = matcher or active_matcher()
    # Rebuilt once per pass, not once per process: a startup ingested between
    # two passes has to be matchable by the next one, and the three feeds share
    # the cost of the one query.
    index = None if matcher == "off" else _startup_index(rebuild=True)
    for source in storage.list_news_sources(active_only=True):
        totals["sources"] += 1
        try:
            counts = refresh_source(source, classifier=classifier, matcher=matcher, index=index)
        except Exception as e:
            totals["failed"] += 1
            print(f"[news] source {source['name']!r} ({source['feed_url']}) failed: {e}")
            storage.mark_news_source_fetched(source["id"], error=str(e)[:500])
            continue
        for key in ("seen", "new", "kept", "jev_calls", "linked", "to_review", "facts_queued"):
            totals[key] += counts[key]
        storage.mark_news_source_fetched(source["id"])
    return totals


def day_start_iso(days: int = 1, now: datetime | None = None) -> str:
    """Start of the window the home page asks for, as UTC ISO: days=1 is
    midnight tonight in Paris ("la journée"), days=7 is midnight six days ago.
    """
    now = (now or datetime.now(timezone.utc)).astimezone(PARIS)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=max(days, 1) - 1)
    return start.astimezone(timezone.utc).isoformat()


def _main() -> None:
    parser = argparse.ArgumentParser(description="Manage the home page's news sources and refresh their feeds.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="List the curated media.")
    group.add_argument("--add", nargs=2, metavar=("NAME", "FEED_URL"), help="Add a media's RSS/Atom feed.")
    group.add_argument("--disable", type=int, metavar="ID", help="Stop polling a source (its past items stay).")
    group.add_argument("--enable", type=int, metavar="ID", help="Resume polling a source.")
    group.add_argument("--refresh", action="store_true", help="Fetch and classify every active source now.")
    group.add_argument("--reclassify", action="store_true",
                       help="Re-run the classifier over articles already stored, and report every verdict it changes.")
    group.add_argument("--preview", metavar="FEED_URL",
                       help="Fetch a feed and show how each article would be classified, without storing anything.")
    group.add_argument("--rematch", action="store_true",
                       help="Re-run the startup matcher over articles already stored, and report every link it changes.")
    group.add_argument("--review", action="store_true",
                       help="Print the 'a revoir' list: stored deal articles whose subject is not in the base.")
    parser.add_argument("--classifier", choices=CLASSIFIERS, help="Override NEWS_CLASSIFIER for this run.")
    parser.add_argument("--matcher", choices=MATCHERS, help="Override NEWS_MATCHER for this run.")
    parser.add_argument("--dry-run", action="store_true",
                        help="With --rematch: report what would change without writing anything.")
    parser.add_argument("--days", type=int, default=7, help="Window for --reclassify / --rematch (default: 7 days).")
    parser.add_argument("--source-id", type=int,
                        help="With --rematch: restrict to one news_sources id (e.g. remediating one relay's backlog).")
    parser.add_argument("--state", choices=("pending", "linked", "unknown"),
                        help="With --rematch: restrict to one match_state (e.g. --state unknown for the "
                             "\"a revoir\" list only, leaving already-linked rows untouched).")
    args = parser.parse_args()

    if args.list:
        for source in storage.list_news_sources(active_only=False):
            flag = " " if source["active"] else "×"
            error = f"  ⚠ {source['last_error']}" if source.get("last_error") else ""
            print(f"[{flag}] {source['id']:>3}  {source['name']:<28} {source['feed_url']}{error}")
        return
    if args.add:
        name, feed_url = args.add
        net_security.assert_safe_url(feed_url)
        # Fetched and parsed before it is stored, so a typo or a page that isn't
        # a feed fails here instead of silently going quiet in the refresher.
        items = parse_feed(fetch_feed(feed_url))
        source = storage.add_news_source(name, feed_url)
        print(f"Added #{source['id']} {name} — {len(items)} items readable in the feed right now.")
        return
    if args.reclassify:
        classifier = args.classifier or active_classifier()
        rows = storage.list_news_items_for_reclassification(day_start_iso(args.days))
        print(f"{len(rows)} articles sur {args.days} jours, filtre {classifier!r}…\n")
        changed = 0
        for row in rows:
            category, confidence, used = classify(row["title"], row["summary"], None, classifier)
            if category == row["category"] and used == row["classifier"]:
                continue
            changed += 1
            score = f" ({confidence:.2f})" if confidence is not None else ""
            print(f"  {row['category']:<12} -> {category:<12}{score:<8} {row['title'][:70]}")
            storage.update_news_item_category(row["id"], category, used, confidence)
        print(f"\n{changed} verdicts changés sur {len(rows)}.")
        return
    if args.preview:
        # Writes nothing: the point is to judge a medium (and the filter) before
        # committing it to news_sources, which the deployed app polls.
        classifier = args.classifier or active_classifier()
        items = parse_feed(fetch_feed(args.preview))
        cutoff = datetime.now(timezone.utc) - timedelta(days=MAX_ITEM_AGE_DAYS)
        kept = 0
        for item in items:
            category, confidence, used = classify(item["title"], item["summary"], None, classifier)
            if category in SHOWN_CATEGORIES:
                kept += 1
            age = "" if item["published_at"] >= cutoff else "  (trop ancien, serait ignoré)"
            score = f" {confidence:.2f}" if confidence is not None else ""
            date = item["published_at"].astimezone(PARIS).strftime("%d/%m %H:%M")
            print(f"  {category:<12}{score:<5} {date}  {item['title'][:84]}{age}")
        print(f"\n{len(items)} articles lus, {kept} retenus comme levée / partenariat / acquisition "
              f"(filtre {classifier!r}, rien n'a été enregistré).")
        return
    if args.rematch:
        matcher = args.matcher or active_matcher()
        rows = storage.list_news_items_for_rematching(day_start_iso(args.days))
        # 'dismissed' is the owner's own call ("Ignorer" on /review, or "Ajouter" queuing a site) --
        # never something a rematch pass gets to overrule.
        rows = [r for r in rows if r["match_state"] != "dismissed"]
        if args.source_id is not None:
            rows = [r for r in rows if r["source_id"] == args.source_id]
        if args.state is not None:
            rows = [r for r in rows if r["match_state"] == args.state]
        index = _startup_index(rebuild=True)
        sources = {s["id"]: s for s in storage.list_news_sources(active_only=False)}
        names = {}
        print(f"{len(rows)} articles sur {args.days} jours, rapprochement {matcher!r}"
              f"{' (dry run)' if args.dry_run else ''}…\n")
        changed = calls = 0
        for row in rows:
            match_summary = row["summary"]
            source = sources.get(row["source_id"])
            if source and matcher != "off" and _wants_relay_match_text(source):
                match_summary = _relay_article_text_for_matching(row["url"]) or match_summary
            startup_id, confidence, state, made, candidate_id = match_startup(
                row["title"], match_summary, row.get("source_name"), matcher, index)
            calls += made
            # A body-anchor proposal (news_rematch, migration 077) outranks a candidate Jev refuses again;
            # only a real link replaces it.
            if row.get("match_candidate_via") == "body_anchor" and state != "linked":
                continue
            # The candidate counts as a change too: a row that stays 'unknown' at the same
            # confidence is exactly the near miss /review now wants to be able to confirm
            # (migration 063), and it is the only pass that can fill the column.
            if (state == row["match_state"] and startup_id == row.get("startup_id")
                    and candidate_id == row.get("match_candidate_id")):
                continue
            changed += 1
            if startup_id and startup_id not in names:
                names[startup_id] = (storage.get_company_by_id(startup_id) or {}).get("name", startup_id)
            target = names.get(startup_id, "— à revoir")
            score = f" ({confidence:.2f})" if confidence is not None else ""
            print(f"  {row['match_state']:<8} -> {state:<8} {target:<24}{score:<8} {row['title'][:60]}")
            if not args.dry_run:
                storage.set_news_item_match(row["id"], startup_id, confidence, state, candidate_id)
        print(f"\n{changed} liens changés sur {len(rows)}, {calls} appels Jev"
              f"{' (rien n’a été écrit)' if args.dry_run else ''}.")
        return
    if args.review:
        rows = storage.list_news_items_to_review()
        for row in rows:
            date = datetime.fromisoformat(row["published_at"]).astimezone(PARIS).strftime("%d/%m %H:%M")
            near = f"  (meilleur candidat {row['match_confidence']:.2f})" if row.get("match_confidence") else ""
            print(f"  {row['category']:<12} {date}  {(row.get('source_name') or '?'):<12} {row['title'][:66]}{near}")
            print(f"               {row['url']}")
        print(f"\n{len(rows)} articles à revoir.")
        return
    if args.disable is not None:
        storage.set_news_source_active(args.disable, False)
        print(f"Source #{args.disable} disabled.")
        return
    if args.enable is not None:
        storage.set_news_source_active(args.enable, True)
        print(f"Source #{args.enable} enabled.")
        return
    classifier = args.classifier or active_classifier()
    matcher = args.matcher or active_matcher()
    print(f"Refreshing with the {classifier!r} filter and the {matcher!r} matcher…")
    totals = refresh_all(classifier=classifier, matcher=matcher)
    print(f"{totals['sources']} sources ({totals['failed']} failed), {totals['seen']} items seen, "
          f"{totals['new']} new, {totals['kept']} kept as a deal event, "
          f"{totals['linked']} linked to a known startup, {totals['to_review']} to review, "
          f"{totals['facts_queued']} queued for extraction, {totals['jev_calls']} Jev calls.")


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    _main()
