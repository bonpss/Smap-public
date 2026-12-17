"""Deterministic rematch of "News sans startup" articles to startups added after them (2026-10-22).

news.py points an article at a startup ONCE, when the feed sweep inserts it (set_news_item_match). An article left
at news_items.match_state='unknown' is never looked at again -- yet the startup it is about is often added minutes
later, by site_finder's auto-add from ANOTHER outlet's coverage of the same round (it dismisses only its own row),
by the owner's Ajouter on a twin row, by an import. /review then hid such rows on read (review.startup_in_base,
2026-10-20) but nothing was linked: the fiche never got the article, nor news_facts the round.

This module is the ONE matcher both sides use, so the read-side filter and the writer cannot drift:

- review.py hides an 'unknown' row when `startup_match` names exactly one compspro startup;
- after every successful ingestion (web/background.py's worker -- owner Ajouter, site_finder's auto-add, the
  reconciler and the startup sweep all go through it -- and `python main.py <url>`), `link_for_new_startup`
  links the 'unknown' rows the matcher maps to THAT startup, and only that one;
- `python -m news_rematch --dry-run | --apply` does the same over the whole backlog.

Rules (all deterministic, no Jev, no Mistral; a key is compspro's normalised name or exact domain stem, and a key
two startups share answers nothing):

  subject        the headline's subject before a deal verb (review's label + the last capitalised run)
  subject_form   "X banks $7.5M ...", "Ventech leads €8M Series A in X, ..."
  possessive     "Blacksmith’s valuation jumps ...", "X's $66M Series C" (curly or straight apostrophe)
  backs_in       "Lovable and OpenAI operators back Stockholm’s Vessla in $3.3M round" -> Vessla
  phrase         a compspro name of >= 2 words, written as a whole capitalised phrase right after "on/in/into/for/
                 back(s)": "Khosla Ventures doubles down on Even Healthcare to ..." -> Even Healthcare
  url_slug       the article URL's slug starts with a key and goes on with a deal verb or an amount:
                 techfundingnews.com/rhymeq-2-2m-pre-seed-... -> rhymeq.com

Never: a prefix ("Enact" is not Enact Intelligence, "YGO" in "YGObridge"), a single word met anywhere in the title
("Even"), an investor in actor position (Sequoia, Khosla, Lovable, Mistral), or two different startups found by
two rules (the row then stays for the owner).
"""
import argparse
import re
from urllib.parse import urlsplit

from funding import review as funding_review
from funding.homonyms import domain_stem, norm_name
from native_names import native_name_variants

# ─────────────────────────────────────────── the company a headline names ───────────────────────────────────────────

_NAME_TLD = re.compile(r"\.(ai|io|com|co|app|tech|fr|eu|so|xyz|dev)$", re.I)
_SUBJECT_EXTRA_VERB = re.compile(r"\b(hits?|reach(?:es|ed)?|exits?|emerges?|valued)\b", re.I)

# "Körber takes stake in bootstrapped German robotics startup NAiSE": the target, not the investor. Tried before
# acquisition_target, whose fallback (news_subject) would otherwise name the buyer of "Acme acquires stake in X".
_STAKE = re.compile(
    r"\b(?:takes?|took|taking|acquires?|acquired|buys?|bought|picks?\s+up)\s+(?:an?\s+)?"
    r"(?:(?:minority|majority|strategic|significant|controlling|\d+(?:\.\d+)?\s?%)\s+)?"
    r"stake\s+in\s+(?P<seg>.{3,80})", re.I)
_SEG_END = re.compile(r"\s(?:in|for|to|from|after|amid|as|and|with)\s|[,:;(]", re.I)

# "Anglo-Finnish Oxford University quantum spinout QuantrolOx raises €12M": a descriptor noun, then the name, then
# the verb. The name must be the very end of the subject and capitalised; the descriptor is matched in any case.
_DESCRIBED_NAME = re.compile(
    r"(?:^|\s)(?i:startup|start-up|spinout|spin-out|spinoff|spin-off|scale-?up|company|firm|maker|developer|"
    r"provider|platform|unicorn|fintech|insurtech|healthtech|biotech|proptech|edtech)\s+"
    r"(?P<name>[A-Z][\w.&'’-]*(?:\s+[A-Z0-9][\w.&'’-]*){0,2})$")

# "Electric Plant Company Raises $11.2M", "CHAOS App Raises £1M Pre-seed", "Naturfect Natural Solutions Receives
# ...": a Title Case legal name ending in a word news_subject treats as a descriptor. Only that last word may be
# one, and at least one other word must be specific -- "French Fintech Company Raises" names nobody.
_LEGAL_SUFFIX = {"company", "app", "solutions"}
_GENERIC_WORDS = {
    "the", "a", "an", "new", "stealth", "ai", "tech", "fintech", "healthtech", "biotech", "edtech", "insurtech",
    "proptech", "legaltech", "regtech", "agritech", "foodtech", "cleantech", "climate", "climatetech", "deeptech",
    "software", "saas", "crypto", "web3", "blockchain", "robotics", "quantum", "mobile", "payments", "payment",
    "energy", "health", "medical", "medtech", "food", "dating", "delivery", "gaming", "fitness", "travel", "legal",
    "hr", "b2b", "b2c", "data", "cloud", "cyber", "cybersecurity", "security", "defense", "defence", "space",
    "logistics", "mobility", "insurance", "banking", "lending", "wealth", "trading", "retail", "ecommerce",
    "e-commerce", "consumer", "enterprise", "startup", "indian", "french", "german", "british", "uk", "us", "u.s.",
    "american", "european", "eu", "spanish", "italian", "dutch", "swiss", "swedish", "danish", "norwegian",
    "finnish", "irish", "israeli", "chinese", "japanese", "korean", "canadian", "australian", "brazilian",
    "nigerian", "kenyan", "african", "asian", "nordic", "estonian", "polish", "portuguese", "belgian", "austrian",
    "singapore", "singaporean", "dubai", "saudi", "emirati", "turkish", "mexican", "latam", "global", "london",
    "paris", "berlin", "stockholm", "helsinki", "munich", "amsterdam",
}


def _pre_verb(title):
    """The headline before its first deal verb (generic or round-only), or None."""
    t = funding_review.LEAD_NOISE.sub("", (title or "").strip())
    starts = [m.start() for rx in (funding_review.NEWS_VERB, funding_review.FUNDING_ONLY_VERB)
              for m in [rx.search(t)] if m and m.start() > 0]
    if not starts:
        return None
    return t[:min(starts)].strip(" :,-–—'\"")


def _valid_name(name):
    words = re.findall(r"[a-zà-ÿ]+", (name or "").lower())
    return bool(name) and 2 < len(name) <= 40 and len(words) <= 4 and \
        not any(w in funding_review.DESCRIPTOR for w in words)


def _described_name(pre):
    m = _DESCRIBED_NAME.search(pre or "")
    if not m:
        return None
    name = re.sub(r"['’]s$", "", m.group("name")).strip()
    return name if _valid_name(name) else None


def _legal_name(pre):
    tokens = (pre or "").split()
    if not 2 <= len(tokens) <= 4 or tokens[-1].lower() not in _LEGAL_SUFFIX:
        return None
    if not all(re.match(r"^[A-Z0-9][\w&.'’-]*$", tok) for tok in tokens):
        return None
    head = [tok.lower() for tok in tokens[:-1]]
    if any(w in funding_review.DESCRIPTOR for w in head) or all(w in _GENERIC_WORDS for w in head):
        return None
    return " ".join(tokens)


def _stake_target(title):
    m = _STAKE.search(title or "")
    if not m:
        return None
    return funding_review._name_from(_SEG_END.split(m.group("seg"))[0])


def candidate_name(title, category):
    """The company a headline is about: the target on an acquisition, the subject on a round. None when the
    headline does not name one. This is /review's label AND the name site_finder searches (and may auto-add), so
    every form here is narrow: a subject position, never a name met elsewhere in the sentence.

    A row already classified as a round may also name its subject before a verb the generic extraction does not
    trust on any headline (funding_review.FUNDING_ONLY_VERB: "PsiQuantum Receives ..."), after a descriptor noun
    ("quantum spinout QuantrolOx raises"), or as a Title Case legal name ending in Company/App/Solutions."""
    try:
        if category == "acquisition":
            return _stake_target(title) or funding_review.acquisition_target(title) or \
                funding_review.news_subject(title)
        subject = funding_review.news_subject(title)
        if subject is None and category == "funding":
            subject = funding_review.news_subject(title, verb=funding_review.FUNDING_ONLY_VERB)
        if subject is None and category == "funding":
            pre = _pre_verb(title)
            subject = _described_name(pre) or _legal_name(pre)
        return subject
    except Exception:
        return None


def headline_names(title, category):
    """The names a headline gives its subject: the label (candidate_name), plus, on a round, the last capitalised
    run before the first deal verb -- "Danish startup Plinto raises", "Daytona hits $1B valuation"."""
    names = [candidate_name(title, category)]
    if category == "funding":
        t = funding_review.LEAD_NOISE.sub("", (title or "").strip())
        starts = [m.start() for rx in (funding_review.NEWS_VERB, funding_review.FUNDING_ONLY_VERB, _SUBJECT_EXTRA_VERB)
                  for m in [rx.search(t)] if m and m.start() > 0]
        if starts:
            try:
                names.append(funding_review._name_from(t[:min(starts)].strip(" :,-–—'\"")))
            except Exception:
                pass
    return [n for n in names if n]


def _native_key(value):
    """Comparable form for a stored non-Latin brand name."""
    variants = native_name_variants(value)
    return variants[0] if variants else None


def _native_subject_texts(title, category):
    """Subject-position text only; never search an arbitrary title substring."""
    out = []
    pre = _pre_verb(title)
    if pre:
        out.append(pre)
    out.extend(_review_form_subjects(title, category))
    if category == "acquisition":
        try:
            target = funding_review.acquisition_target(title)
        except Exception:
            target = None
        if target:
            out.append(target)
    return [text for text in out if text]


def _native_ids(subject, index):
    """Match a complete native-script run in a subject, not a short substring."""
    native_keys = getattr(index, "native_keys", {})
    found = set()
    for match in re.finditer(r"[^\W\d_]+", subject or "", re.UNICODE):
        for key in native_name_variants(match.group(0)):
            if key in native_keys:
                found.update(native_keys[key])
                break
    return found


# ─────────────────────────────────────────── the compspro index ───────────────────────────────────────────

class StartupIndex(dict):
    """{key: {startup id}} over compspro (normalised name and normalised domain stem of every row), plus what the
    phrase rule and the reports need: `phrases` {(word, word, ...): {id}} for names of two words or more, and
    `rows` {id: row}. A dict, so callers that only look keys up keep working."""

    def __init__(self):
        super().__init__()
        self.phrases = {}
        self.native_keys = {}
        self.rows = {}


def startup_keys(rows):
    index = StartupIndex()
    for r in rows:
        sid = r.get("id")
        index.rows[sid] = r
        for key in (norm_name(r.get("name")), norm_name(domain_stem(r.get("domain"))) if r.get("domain") else ""):
            if len(key) >= 3:
                index.setdefault(key, set()).add(sid)
        words = tuple(re.findall(r"[a-z0-9]+", (r.get("name") or "").lower()))
        if len(words) >= 2 and len("".join(words)) >= 5:
            index.phrases.setdefault(words, set()).add(sid)
        for native in native_name_variants(r.get("name_native")):
            index.native_keys.setdefault(native, set()).add(sid)
    return index


def _unique(index, key):
    ids = index.get(key) if len(key) >= 3 else None
    return next(iter(ids)) if ids and len(ids) == 1 else None


def _name_ids(index, name):
    """Exact key lookup of one name, with or without a trailing TLD ("Opply.com", "YGO.ai")."""
    out = set()
    for key in {norm_name(name), norm_name(_NAME_TLD.sub("", (name or "").strip()))}:
        sid = _unique(index, key)
        if sid:
            out.add(sid)
    return out


# ─────────────────────────────────────────── the rules ───────────────────────────────────────────

# Decimal-aware amount: cannot stop at a digit prefix of a word ("7months").
_MONEY = (
    r"(?:(?:[A-Z]{2,3})?[$€£]\s?\d+(?:\.\d+)?(?:\s?(?:m|bn|b|k|million|milliard|billion))?"
    r"|\d+(?:\.\d+)?\s?(?:m|bn|k|million|milliard|billion))(?![\w.])"
)
_BANKS_SUBJECT = re.compile(r"^(?P<subject>[^,]+?)\s+banks\b\s+" + _MONEY, re.I)
_LEADS_SUBJECT = re.compile(r"^[^,]+?\bleads\b\s+" + _MONEY + r"[^,]*?\bin\s+(?P<subject>[^,]+?)(?=,|$)", re.I)
_POSSESSIVE = re.compile(
    r"^(?P<name>[A-Z0-9][\w.&-]*(?:\s+[A-Z0-9][\w.&-]*){0,3})['’]s\s+"
    r"(?:valuation|funding|round|series\s|seed|pre-seed|raise|war\s+chest|mega-?round|[$€£]|\d)")
_BACKS_IN = re.compile(r"\bback(?:s|ing)?\s+(?P<obj>[^,;:]{2,80}?)\s+in\s+(?:an?\s+|its\s+)?" + _MONEY, re.I)
_PHRASE_LEAD = {"on", "in", "into", "for", "back", "backs", "backing"}
_SLUG_DEAL = {"raises", "raised", "raise", "secures", "secured", "bags", "bagged", "lands", "landed", "closes",
              "closed", "nabs", "snags", "banks", "gets", "receives", "scores", "grabs", "nets", "emerges", "exits",
              "hits", "valued", "funding", "seed", "series", "pre", "preseed", "eur", "usd", "gbp"}


def _review_form_subjects(title, category):
    """Two strict funding forms the general parser does not handle: "X banks $7.5M", "Y leads €8M ... in X,"."""
    if category != "funding":
        return []
    t = funding_review.LEAD_NOISE.sub("", (title or "").strip())
    out = []
    for rx in (_BANKS_SUBJECT, _LEADS_SUBJECT):
        m = rx.search(t)
        if m:
            subject = m.group("subject").strip(" :;–—-'\"")
            if subject:
                out.append(subject)
    return out


def _possessive_subject(title, category):
    if category != "funding":
        return []
    m = _POSSESSIVE.match(funding_review.LEAD_NOISE.sub("", (title or "").strip()))
    return [m.group("name")] if m else []


def _backs_in_subject(title, category):
    """"... back Stockholm’s Vessla in $3.3M round": the capitalised run right before "in <amount>", after the
    last possessive (the place), never the backers before the verb."""
    if category != "funding":
        return []
    m = _BACKS_IN.search(title or "")
    if not m:
        return []
    run = []
    for tok in reversed(m.group("obj").split()):
        if not re.match(r"^[A-Z0-9]", tok):
            break
        run.insert(0, tok)
    for i in range(len(run) - 1, -1, -1):
        if re.search(r"['’]s$", run[i]):
            run = run[i + 1:]
            break
    name = " ".join(run)
    return [name] if run and len(run) <= 4 and _valid_name(name) else []


def _phrase_ids(title, index):
    """Multi-word compspro names written as a whole capitalised phrase in object position."""
    phrases = getattr(index, "phrases", None)
    if not phrases:
        return set()
    text = title or ""
    toks = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"[A-Za-z0-9À-ÿ]+", text)]
    low = [norm_name(t) for t, _, _ in toks]
    out = set()
    for i in range(1, len(toks)):
        if low[i - 1] not in _PHRASE_LEAD or text[toks[i - 1][2]:toks[i][1]].strip():
            continue
        for n in range(2, 6):
            if i + n > len(toks):
                break
            ids = phrases.get(tuple(low[i:i + n]))
            if not ids or len(ids) != 1:
                continue
            words = toks[i:i + n]
            if not all(re.match(r"[A-Z0-9]", w) for w, _, _ in words):
                continue
            if any(text[a[2]:b[1]] != " " for a, b in zip(words, words[1:])):
                continue
            after = text[words[-1][2]:]
            if after[:1] in ("-", ".", "&") and not after.startswith(". "):
                continue            # "Mistral AI-led", "Popcorn.AI"
            nxt = re.match(r"\s+([A-Za-z0-9À-ÿ]+)", after)
            if nxt and re.match(r"[A-Z0-9]", nxt.group(1)):
                continue            # part of a longer name: "Popcorn AI Studio"
            out |= ids
    return out


def _slug_ids(url, category, index):
    """techfundingnews.com/rhymeq-2-2m-pre-seed-...: the slug's first word(s) are an exact key, followed by a deal
    verb or an amount. A funding article only -- an acquisition slug starts with the buyer."""
    if category != "funding" or not url:
        return set()
    try:
        parts = urlsplit(url)
    except ValueError:
        return set()
    if parts.hostname and parts.hostname.endswith("news.google.com"):
        return set()
    segs = [s for s in parts.path.split("/") if "-" in s]
    if not segs:
        return set()
    seg = re.sub(r"\.(html?|php|aspx?)$", "", segs[-1].lower())
    tokens = [t for t in re.split(r"[-_]+", seg) if t]
    out = set()
    for k in range(1, min(3, len(tokens) - 1) + 1):
        nxt = tokens[k]
        if not (nxt in _SLUG_DEAL or nxt[0].isdigit()):
            continue
        if tokens[0][0].isdigit():
            break
        sid = _unique(index, norm_name("".join(tokens[:k])))
        if sid:
            out.add(sid)
    return out


def startup_match(row, index):
    """-> (compspro id, rule) when the article names exactly one startup of the index, else None."""
    title, category = row.get("title"), row.get("category")
    found = {}

    def add(ids, rule):
        for sid in ids:
            found.setdefault(sid, rule)

    matched = []
    for name in sorted(headline_names(title, category), key=len, reverse=True):
        # A name ending one that already matched is its tail, not a second company: "Eight by Zero raises" also
        # yields "Zero", whose homonym made the subject ambiguous. A tail is still used when the longer form
        # matched nothing ("biotech Nouscom" -> Nouscom).
        if any(m.lower().endswith(" " + name.lower()) for m in matched):
            continue
        ids = _name_ids(index, name)
        if ids:
            matched.append(name)
        add(ids, "subject")
    for name in _review_form_subjects(title, category):
        add(_name_ids(index, name), "subject_form")
    for name in _possessive_subject(title, category):
        add(_name_ids(index, name), "possessive")
    for name in _backs_in_subject(title, category):
        add(_name_ids(index, name), "backs_in")
    add(_phrase_ids(title, index), "phrase")
    add(_slug_ids(row.get("url"), category, index), "url_slug")
    # Latin name/domain evidence wins. Native matching is a fallback and only uses
    # subject-position runs, so it cannot rescue an ambiguous existing match.
    if not found:
        for subject in _native_subject_texts(title, category):
            add(_native_ids(subject, index), "native")
    if len(found) != 1:
        return None
    return next(iter(found.items()))


def startup_in_base(row, index):
    """-> the compspro id the article names, or None. Exactly one startup or nothing."""
    hit = startup_match(row, index)
    return hit[0] if hit else None


# ─────────────────────────────────────────── linking ───────────────────────────────────────────

def load_index():
    import storage
    return startup_keys(storage.list_startups_for_news_matching() or [])


def plan(rows, index, startup_id=None):
    """-> [{news_id, title, url, category, startup_id, name, domain, rule}] for the rows the matcher links
    (restricted to `startup_id` when given). Pure: reads nothing, writes nothing."""
    out = []
    for row in rows:
        hit = startup_match(row, index)
        if not hit or (startup_id is not None and hit[0] != startup_id):
            continue
        startup = index.rows.get(hit[0]) or {}
        out.append({"news_id": row.get("id"), "title": row.get("title"), "url": row.get("url"),
                    "category": row.get("category"), "startup_id": hit[0], "name": startup.get("name"),
                    "domain": startup.get("domain"), "rule": hit[1],
                    "startup_newer": startup_newer(row, startup)})
    return out


def startup_newer(news_row, startup_row):
    """True when the startup row was created after the article: news.py's matcher (Jev) never saw that startup
    when the article came in, so the miss is structural, not a judgement. False when the startup already existed
    and the matcher looked at it and refused (Town 0.69, Origin 0.60): those may be homonyms, so they are never
    linked automatically -- only listed by the CLI for a human check. Unknown dates count as not newer."""
    a, s = _utc(news_row.get("created_at")), _utc(startup_row.get("created_at"))
    return a is not None and s is not None and s > a


def _utc(value):
    """ISO timestamp -> aware UTC datetime, or None. compspro.created_at is a naive `timestamp` written in UTC by
    the database, news_items.created_at a `timestamptz`: a naive value is read as UTC."""
    from datetime import datetime, timezone
    if not value:
        return None
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return None
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)


def apply(planned):
    """Write the plan: each row is linked only if it is still 'unknown'. -> the entries actually linked."""
    import storage
    done = []
    for p in planned:
        if storage.link_unknown_news_item(p["news_id"], p["startup_id"], p["category"]):
            done.append(p)
    return done


def rematch_safe_backlog():
    """Sweep every still-'unknown' article against the whole compspro index and link the ones the matcher maps
    to a startup created AFTER the article (startup_newer) -- the one case already trusted to auto-link by
    link_for_new_startup (2026-10-22).

    Why this exists (2026-10-30): link_for_new_startup only runs right after the one ingestion that produced a
    given startup. If that call is skipped (an exception swallowed by main.py's try/except), or a later pass
    makes two existing rows merge/rename so a name now matches, the article is stuck at 'unknown' forever even
    though the safe rule would clear it on the next `news_rematch --apply`. This re-runs the SAME safe rule
    (startup_newer only, never the VÉRIF/homonym-risk half) over the full backlog so a missed link is repaired
    automatically. Pure regex, no Jev/Mistral call, same guarded write as the per-startup path.
    -> {'seen': int, 'linked': int}."""
    import storage
    index = load_index()
    rows = storage.list_unknown_news_items()
    done = apply([p for p in plan(rows, index) if p["startup_newer"]])
    for p in done:
        print(f"[news rematch] backlog: article {p['news_id']} -> {p['name'] or p['startup_id']} ({p['domain']}) "
              f"rule={p['rule']}", flush=True)
    return {"seen": len(rows), "linked": len(done)}


# shortcut: no durable attempt state; a seven-day window bounds restart retries by age, not by count.
# Upgrade with a per-row attempted_at column only after a scoped prod dry-run and migration approval.
_BODY_ATTEMPTED = set()
_BODY_READ_LIMIT = 3
_BODY_MAX_AGE_DAYS = 7


def _article_body(page):
    """Only one isolated article/content container; broad main and sidebar links are not evidence."""
    from lxml import html
    raw = page.get("body_html") or page.get("html") or ""
    if not raw:
        return None
    try:
        root = html.fromstring(raw)
    except (ValueError, TypeError):
        return None
    classes = "concat(' ', normalize-space(@class), ' ')"
    for selector in (f"//*[contains({classes}, ' td-post-content ') or contains({classes}, ' entry-content ') "
                     f"or contains({classes}, ' single-post-content ')]",
                     "//article"):
        nodes = root.xpath(selector)
        if len(nodes) != 1:
            continue
        node = nodes[0]
        if node.xpath("ancestor::aside | ancestor::nav | .//aside | .//nav | "
                      f".//*[contains({classes}, ' sidebar ') or contains({classes}, ' related ')]"):
            continue
        return node
    return None


def _publisher(row, sources):
    """The host the article must be read on, or "" when it is not attributable: a configured publisher host
    (a relay URL, or a direct URL on that host), else a direct URL's own host. A Google relay without one -> ""."""
    import site_finder
    from news import is_relay_url
    relay = is_relay_url(row.get("url"))
    direct_host = site_finder.host_of(row.get("url") or "")
    source_host = sources.get(row.get("source_id"))
    publisher = source_host if source_host and source_host not in ("news.google.com", "google.com") else (
        direct_host if not relay else "")
    return publisher if publisher and (relay or direct_host == publisher) else ""


def rematch_article_bodies():
    """Bounded second pass: refused unique headline subject + publisher-bound article + official site anchor.
    A Google relay without a configured publisher host is not attributable and stays in review.
    """
    from datetime import datetime, timedelta, timezone
    from urllib.parse import urljoin, urlsplit
    import storage
    import site_finder
    from relay_reader import is_pass_level_failure

    since = (datetime.now(timezone.utc) - timedelta(days=_BODY_MAX_AGE_DAYS)).isoformat()
    rows = storage.list_body_rematch_candidates(since)
    index = load_index()
    sources = {s["id"]: site_finder.host_of(s.get("site_url") or "")
               for s in storage.list_news_sources(active_only=False)}
    eligible = []
    for row in rows:
        candidate = row.get("match_candidate_id")
        subject = candidate_name(row.get("title"), row.get("category")) if candidate else None
        subject_ids = _name_ids(index, subject) if subject else set()
        startup = index.rows.get(candidate)
        publisher = _publisher(row, sources)
        if (row.get("category") == "funding"
                and publisher in site_finder.EXACT_ANCHOR_PUBLISHERS
                and subject_ids == {candidate} and startup and startup.get("domain")
                and row.get("id") not in _BODY_ATTEMPTED):
            eligible.append((row, startup, publisher, subject))
    _BODY_ATTEMPTED.intersection_update(r.get("id") for r in rows)
    counts = {"eligible": len(eligible), "read": 0, "linked": 0}
    if not eligible:
        return counts
    with site_finder.PageReader() as reader:
        for row, startup, publisher, subject in eligible[:_BODY_READ_LIMIT]:
            _BODY_ATTEMPTED.add(row["id"])
            counts["read"] += 1
            try:
                page = reader(row["url"])
                status = page.get("status")
                if is_pass_level_failure(status) or (isinstance(status, str) and status.startswith("ERR:browser:")):
                    _BODY_ATTEMPTED.discard(row["id"])
                    break  # a worker/budget outage must not consume the rest of this pass
                final = page.get("final_url") or ""
                if status != 200 or site_finder.host_of(final) != publisher:
                    continue
                domain = startup["domain"]
                host = site_finder.host_of(domain if "://" in domain else "https://" + domain)
                if not host or host == publisher:
                    continue
                body = _article_body(page)
                if body is None:
                    continue
                # The headline subject already maps to this startup alone (subject_ids); FinSMEs links the company
                # name ("Amara"), which can differ from the stored product name ("Amara Home").
                names = {norm_name(startup["name"]), norm_name(subject)}
                named_hosts = set()
                for link in body.xpath(".//a[@href]"):
                    if norm_name(" ".join(link.itertext())) not in names:
                        continue
                    target = urlsplit(urljoin(final, link.get("href")))
                    if target.scheme in ("http", "https") and not target.username and not target.password:
                        named_hosts.add(site_finder.host_of(target.geturl()))
                if named_hosts != {host}:
                    continue
                try:
                    linked = storage.link_unknown_news_item(row["id"], startup["id"], row["category"],
                                                            expected_candidate_id=row["match_candidate_id"])
                except Exception:
                    _BODY_ATTEMPTED.discard(row["id"])
                    raise
                if linked:
                    counts["linked"] += 1
            except Exception as e:
                _BODY_ATTEMPTED.discard(row["id"])
                print(f"[news rematch] body read {row['id']} failed: {type(e).__name__}: {e}", flush=True)
    return counts


# shortcut: same in-memory, restart-forgetting attempt state as _BODY_ATTEMPTED, bounded by the same 7-day window.
_ANCHOR_ATTEMPTED = set()
_ANCHOR_READ_LIMIT = 3


def _words(text):
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _in_headline(anchor, title):
    """The anchor's words as one whole-word run of the headline ("Zentrova" inside a CJK title, not "ZentrovaPay")."""
    a, t = _words(anchor), _words(title)
    return bool(a) and any(t[i:i + len(a)] == a for i in range(len(t) - len(a) + 1))


def _body_anchor_fiches(body, final, publisher, title, index):
    """{compspro id} whose own site the body links under the fiche's name (or domain stem), that name being in
    the headline. A peer linked in the body but absent from the headline is not the subject."""
    from urllib.parse import urljoin
    import site_finder
    by_host = {}
    for r in index.rows.values():
        domain = r.get("domain") or ""
        host = site_finder.host_of(domain if "://" in domain else "https://" + domain) if domain else ""
        if host:
            by_host.setdefault(host, []).append(r)
    found = set()
    for link in body.xpath(".//a[@href]"):
        text = " ".join(" ".join(link.itertext()).split())
        target = urlsplit(urljoin(final, link.get("href")))
        if (target.scheme not in ("http", "https") or target.username or target.password
                or not norm_name(text) or not _in_headline(text, title)):
            continue
        host = site_finder.host_of(target.geturl())
        if site_finder.exclusion(host, publisher):
            continue  # the publisher itself, social networks, media
        labels = host.split(".")
        for r in (r for i in range(len(labels) - 1) for r in by_host.get(".".join(labels[i:]), [])):
            if norm_name(text) in {norm_name(r.get("name")), norm_name(domain_stem(r["domain"]))}:
                found.add(r["id"])
    return found


def propose_body_anchor_candidates():
    """Propose-only: an unknown funding article whose body links exactly one fiche's own site under the name its
    headline carries gets that fiche as match_candidate_id (via='body_anchor'). Never links: the owner confirms
    with « C'est elle ». Any attributable publisher; no Jev/Mistral call."""
    from datetime import datetime, timedelta, timezone
    import storage
    import site_finder
    from relay_reader import is_pass_level_failure

    since = (datetime.now(timezone.utc) - timedelta(days=_BODY_MAX_AGE_DAYS)).isoformat()
    rows = storage.list_body_anchor_candidates(since)
    sources = {s["id"]: site_finder.host_of(s.get("site_url") or "")
               for s in storage.list_news_sources(active_only=False)}
    eligible = [(row, publisher) for row in rows
                if row.get("id") not in _ANCHOR_ATTEMPTED and (publisher := _publisher(row, sources))]
    _ANCHOR_ATTEMPTED.intersection_update(r.get("id") for r in rows)
    counts = {"eligible": len(eligible), "read": 0, "proposed": 0}
    if not eligible:
        return counts
    index = load_index()
    with site_finder.PageReader() as reader:
        for row, publisher in eligible[:_ANCHOR_READ_LIMIT]:
            _ANCHOR_ATTEMPTED.add(row["id"])
            counts["read"] += 1
            try:
                page = reader(row["url"])
                status = page.get("status")
                if is_pass_level_failure(status) or (isinstance(status, str) and status.startswith("ERR:browser:")):
                    _ANCHOR_ATTEMPTED.discard(row["id"])
                    break  # a worker/budget outage must not consume the rest of this pass
                final = page.get("final_url") or ""
                if status != 200 or site_finder.host_of(final) != publisher:
                    continue
                body = _article_body(page)
                found = _body_anchor_fiches(body, final, publisher, row.get("title"), index) if body is not None else set()
                if len(found) != 1 or found == {row.get("match_candidate_id")}:
                    continue
                startup_id = next(iter(found))
                if storage.propose_news_item_candidate(row["id"], startup_id, row.get("match_candidate_id")):
                    counts["proposed"] += 1
                    print(f"[news rematch] body anchor: article {row['id']} -> candidate {startup_id}", flush=True)
            except Exception as e:
                _ANCHOR_ATTEMPTED.discard(row["id"])
                print(f"[news rematch] body anchor {row['id']} failed: {type(e).__name__}: {e}", flush=True)
    return counts


def link_for_new_startup(startup_id):
    """After an ingestion produced `startup_id`: link the still-'unknown' articles that name it, and only it.
    One compspro read (paginated) and one news_items read; raises on a read error -- callers keep the ingestion
    standing whatever happens here."""
    if not startup_id:
        return []
    import storage
    index = load_index()
    if startup_id not in index.rows:
        return []
    # Only articles older than the startup row: see startup_newer. A re-ingestion of a startup the matcher had
    # already refused for an article must not overturn that refusal on its own.
    done = apply([p for p in plan(storage.list_unknown_news_items(), index, startup_id=startup_id)
                  if p["startup_newer"]])
    for p in done:
        print(f"[news rematch] article {p['news_id']} -> {p['name'] or startup_id} ({p['domain']}) "
              f"rule={p['rule']}", flush=True)
    return done


# ─────────────────────────────────────────── CLI ───────────────────────────────────────────

def _main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m news_rematch",
        description="Link 'unknown' news_items to the compspro startup their headline/URL names (deterministic).")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Print what would be linked, write nothing.")
    mode.add_argument("--apply", action="store_true", help="Link the rows.")
    parser.add_argument("--startup-id", help="Only the rows the matcher maps to this compspro id.")
    args = parser.parse_args(argv)

    import storage
    index = load_index()
    rows = storage.list_unknown_news_items()
    planned = plan(rows, index, startup_id=args.startup_id)
    for p in planned:
        print(f"#{p['news_id']:>6}  {'auto' if p['startup_newer'] else 'VÉRIF'}  {p['rule']:<12}  {(p['name'] or '?')[:28]:<28}  {(p['domain'] or '?')[:28]:<28}  "
              f"{(p['title'] or '')[:100]}")
    print(f"\n{len(planned)} article(s) rattachable(s) sur {len(rows)} 'unknown' lu(s), "
          f"{len(index.rows)} startup(s) dans compspro.")
    if args.dry_run:
        print("Dry-run : rien n'a été écrit.")
        return 0
    done = apply(planned)
    print(f"{len(done)} article(s) rattaché(s) ; {len(planned) - len(done)} déjà traité(s) entre-temps.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
