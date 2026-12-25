"""The owner's manual review page, `/review` (Julien, 2026-10-04).

One place for everything the automated side met and could not file by itself:

- **News sans startup** -- `news_items` rows left at `match_state='unknown'` by the matcher (migration 028):
  a funding round or an acquisition in a curated medium whose subject is not in compspro. That is the backfill's
  leftovers today and the tracking's daily output tomorrow; it is also the best "startup worth adding" signal
  the app has. Read from Supabase, so this section works with no local prototype at all.
- **Contreparties à confirmer** -- a deal whose counterparty is not linked to a map row although a startup of
  that name is in the map (`funding/review.pending_counterparties`). This is where Pimento was stuck: its page
  did not say "(racheté par Mistral AI)" because `acquisitions.target_startup_id` was NULL, resolved once when
  the deal was recorded and never again. The owner answers "c'est elle" or "homonyme" (migration 029) rather
  than the code guessing, because on the four cases the base has the name alone is right twice and wrong twice.
- **Contreparties absentes** and **news non rattachées** -- the funding prototype's own two queues
  (`funding/review.py`), shown when FUNDING_PROTO=1, read from the same store as the panel next door:
  Supabase's projection online, the local SQLite file on Julien's machine (panel.read_source()).

Each row offers the same two moves: paste the company's site and queue it for ingestion (POST /api/ingest) --
which, for a news row, also hands the article to that ingestion so it ends up on the new startup's page
(migration 033) instead of being dropped -- or set it aside -- a news row by its id (POST /api/review/news/{id}/dismiss), a company of the counterparties queue
by its name (POST /api/review/company/{name_key}/dismiss, migration 032), that queue being derived from the deals
and having no row of its own to mark, and a line of the non-attached news by its URL and headline (POST
/api/review/proto-news/dismiss, migration 038), half of that queue being funding_news, whose ids every publish
rewrites. Nothing here writes on its own: the page only proposes. (site_finder.py may queue a company before the
owner sees it, when the site it found is certain -- that row then simply leaves the list, exactly as after a click.)

Recurring noise is set aside by rule, read side only (Julien, 2026-10-22): an unmatched partnership is not reviewed
(storage._NEWS_REVIEW_CATEGORIES); the articles about one company are one card (news_groups), counted as one in the
badge; the acquisition queue drops deals older than funding_review.ACQUISITION_REVIEW_MAX_AGE_YEARS and the targets of
an 'established' acquirer, and shows a list of targets as one line per company (funding_review.unknown_companies,
review_filters). Nothing is deleted: the deals stay on the fiches.

A section whose backing store is unreachable says so in place of its rows instead of taking the whole page down
with it -- the Supabase news queue and the local SQLite one fail for completely unrelated reasons.
"""
import contextvars
import html
import json
import re
import threading
import time
import traceback

import news_rematch
from funding import review as funding_review
from funding.homonyms import norm_name
from text_style import strip_em_dashes
from web.templates.brand import FAVICON_LINKS, LOGO_CSS, LOGO_LINK
from web.templates.theme import THEME_CSS


def _candidate_name(title, category):
    """The company a headline is about (the target on an acquisition, the subject on a round), or None -- a label,
    not a filter. Also the name site_finder searches. The rules live in news_rematch.candidate_name, shared with
    the matcher that links articles to startups added since."""
    return news_rematch.candidate_name(title, category)


def news_to_review(limit=100):
    """-> (rows, error). The "à revoir" list, newest first, each row carrying the company name guessed from its
    headline. `error` is a short French note when Supabase could not be read.

    An article whose headline subject is, by exact name, a startup the base has now is left out
    (_in_base_skip): the section says "sans startup dans la base", and that is no longer true of it."""
    skip, by_id = _in_base_skip()
    try:
        from storage import list_news_items_to_review
        rows = (list_news_items_to_review(limit=limit, skip=skip) if skip is not None
                else list_news_items_to_review(limit=limit)) or []
    except Exception as e:
        return [], f"Base indisponible ({type(e).__name__})."
    for r in rows:
        r["candidate"] = _candidate_name(r.get("title"), r.get("category"))
        # The startup Jev refused below MATCH_MIN_CONFIDENCE (migration 063), resolved in the
        # compspro index this page already read -- no per-row query. An id that is not in it
        # (deleted fiche, unreadable compspro) leaves the row exactly as it was before this.
        known = by_id.get(str(r.get("match_candidate_id") or "")) if r.get("match_candidate_id") else None
        if known:
            r["match_candidate"] = known
    return rows, None


def count_news_to_review():
    """The badge's figure for the same list: counted in the base, with the same rows left out, in CARDS -- the
    articles about one company are one card on the page (news_groups) and one decision for the owner, so they
    are one in the badge too (Julien, 2026-10-22). Counted while the base is read: no extra query."""
    from storage import count_news_items_to_review
    skip, _ = _in_base_skip()
    cards = set()

    def skip_or_group(row):
        if skip is not None and skip(row):
            return True
        cards.add(_news_group_key(row, _candidate_name(row.get("title"), row.get("category"))))
        return False

    count_news_items_to_review(skip=skip_or_group)
    return len(cards)


def _news_group_key(row, candidate):
    """Articles about the same company (same normalised headline name) share a card; a nameless one is alone."""
    key = norm_name(candidate) if candidate else ""
    return ("name", key) if key else ("id", row.get("id"))


def news_groups(rows):
    """-> [[row, ...], ...]: news_to_review's rows grouped into cards, in the order of each card's newest article
    (Mach9's four articles, Mural's two: one Ajouter and one Ignorer for all of them, Julien 2026-10-22)."""
    groups = {}
    for r in rows:
        groups.setdefault(_news_group_key(r, r.get("candidate")), []).append(r)
    return list(groups.values())


# ─────────── "News sans startup": the startup may have been added since (2026-10-20) ───────────
# news.py matches an article ONCE, when the feed sweep inserts it (refresh_source -> set_news_item_match); an
# 'unknown' row is never looked at again unless someone runs `news.py --rematch` by hand (paid Jev calls). So a
# startup added after the article -- site_finder's auto-add from another outlet's coverage of the same round, an
# owner's Ajouter on a twin row, an import -- leaves the article in "News sans startup" for good (Daytona, Plinto,
# Dream Labs, Tenstorrent, Nouscom, Vessla). And a startup that WAS there may have been asked about and refused
# below news.MATCH_MIN_CONFIDENCE (Town 0.69, Tolan 0.68, Sunlight 0.74, Origin 0.60): that bar decides whether the
# article is ATTACHED to the fiche (a round on its page), which is not this list's question.
#
# What is read here is the narrowest signal the page already trusts elsewhere (funding_review.unconnected_news's
# _known_names): the company the HEADLINE names as its subject, compared to compspro by exact normalised name or
# exact domain stem ("Sunlight AI" = sunlightai.com), and only when that names exactly one startup. Never the
# article's other words ("Even" in a sentence), never a prefix ("Origin Robotics raises" is not origin.tech), never
# a homonym pair (two rows sharing the key keep the article on the list). Read-only: nothing is linked or written.
# The matcher itself is news_rematch.startup_match (2026-10-22): the same rules link those rows for good after
# every ingestion (web/background.py) and in `python -m news_rematch`, so the page and the link cannot drift.
_headline_names = news_rematch.headline_names
_startup_keys = news_rematch.startup_keys
startup_in_base = news_rematch.startup_in_base


def _in_base_skip():
    """-> (skip(row), {id: compspro row}) for the news queue. skip is None when compspro could not be read (the
    list is then what it was before this existed: a line too many, never one hidden on a guess), and the ids
    come from the same single read -- they are what names the stored near-miss candidate (migration 063)."""
    try:
        from storage import list_startups_for_news_matching
        index = _startup_keys(list_startups_for_news_matching() or [])
    except Exception:
        _note_failed_read("compspro")
        return None, {}
    by_id = {str(i): r for i, r in index.rows.items() if i}
    if not index:
        return None, by_id
    return (lambda row: startup_in_base(row, index) is not None), by_id


def funding_queues(with_sources=True):
    """-> (companies, news, counterparties, error). The prototype's queues, read from whichever store the panel
    itself reads
    (panel.read_source()): Supabase's projection in production, the local SQLite file on Julien's machine.

    Reading SQLite here unconditionally is what broke the page online -- production has no such file, so both
    sections showed "Store local illisible : /opt/smap/app/funding/local.db" while the panel next door was
    serving the very same facts out of Supabase.

    ([], [], [], note) when the flag is off or the store cannot be read -- the latter being what a worktree
    deleted from under a running server looks like.

    with_sources=False is the badge's count: the same rows, without each deal's sources and quotes, and with
    `acquisitions` and the compspro lookups read once for both queues that need them."""
    from funding import panel
    if not panel.ENABLED:
        return [], [], [], "Prototype financement éteint (FUNDING_PROTO=1 pour l'activer)."
    if panel.read_source() == "supabase":
        try:
            from storage import _client
            src = funding_review.supabase_reader(_client())
        except Exception as e:
            return [], [], [], f"Base indisponible ({type(e).__name__})."
        return _queues(src, "Lecture des files impossible", with_sources)
    try:
        from funding import store
        conn = store.connect(panel.DB_PATH)
    except Exception as e:
        return [], [], [], f"Store local illisible : {panel.DB_PATH} ({type(e).__name__})."
    try:
        return _queues(conn, "Lecture du store local impossible", with_sources)
    finally:
        conn.close()


def _queues(src, failure_note, with_sources=True):
    # The owner's refusals come off the queues here rather than in render(), so the badge's count (pending_count)
    # shows the same number as the page it invites you to open. Two reads, both failing open to "nothing set
    # aside": the companies (032) and the news (038). A company set aside is not one to add from a headline
    # either, so it leaves the news queue too.
    dismissed = dismissed_companies()
    ignored = dismissed_news()

    def skip(n):
        return bool((n.get("candidate") and norm_name(n["candidate"]) in dismissed) or ignored.hides(n))

    # The owner's 2026-10-22 rules for the acquisition queue (funding_review.unknown_companies, review_filters):
    # old deals and the targets of an 'established' acquirer leave it, a list of targets shows one line each.
    filters = {"review_filters": True, "established": _established_ids}
    try:
        if with_sources:
            comps = funding_review.unknown_companies(src, **filters)
            news = funding_review.unconnected_news(src, skip=skip)
            cparties = funding_review.pending_counterparties(src)
        else:
            reader, memo = funding_review.MemoReader(src), {}
            comps = funding_review.unknown_companies(reader, with_sources=False, known_memo=memo, **filters)
            news = funding_review.unconnected_news(reader, skip=skip)
            cparties = funding_review.pending_counterparties(reader, with_sources=False, known_memo=memo)
    except Exception as e:
        return [], [], [], f"{failure_note} ({type(e).__name__})."
    if dismissed:
        # a split line also leaves when the owner had set aside the deal's whole name ("Plumbr and Rigor")
        for c in comps:
            c["deals"] = [d for d in c["deals"] if norm_name(d.get("counterparty") or c["name"]) not in dismissed]
        comps = [c for c in comps if c["deals"] and norm_name(c["name"]) not in dismissed]
    return comps, news, cparties, None


def _established_ids(ids):
    """compspro ids with admission='established' among an acquisition queue's acquirers. Unreadable means none:
    the targets stay listed (a line too many), and the badge's count is told (_note_failed_read)."""
    try:
        from storage import established_startup_ids
        return established_startup_ids(ids)
    except Exception:
        _note_failed_read("compspro admission")
        return set()


def dismissed_news():
    """-> the news the owner pressed "Ignorer" on in the non-attached news queue (migration 038), as a
    news_rejections.Rejected (url_key + title_key). Fails open to nothing, like dismissed_companies(), and says so
    to the badge's count (_note_failed_read)."""
    try:
        from funding.review_dismissals import dismissed
        return dismissed(strict=True)
    except Exception:
        _note_failed_read("review_dismissed_news")
        from funding.news_rejections import NOTHING
        return NOTHING


def dismissed_companies():
    """-> the name_keys the owner has set aside in the companies queue (migration 032).

    Unreadable means an empty set, which is the page as it was before this existed: a line too many is a
    nuisance, a queue that fails to render is the page down. The badge's count is told (_note_failed_read)."""
    try:
        from storage import list_dismissed_review_companies
        return list_dismissed_review_companies()
    except Exception:
        _note_failed_read("review_dismissed_companies")
        return set()


def site_proposals(*name_lists):
    """name_key -> site_finder's proposal, for every company the page is about to show (migration 031).

    One read for the whole page, and a failure is simply no proposal: the field then renders empty, which is
    what it was before this existed. The page must never depend on the proposals being there -- site_finder runs
    behind its own flag and the table can be empty for weeks.
    """
    keys = {norm_name(n) for names in name_lists for n in names if n}
    keys.discard("")
    if not keys:
        return {}
    try:
        from storage import get_site_candidates
        return get_site_candidates(sorted(keys))
    except Exception:
        return {}


# The badge's count is cached in-process: the home page asks on every load and then every 120 s, and building
# it is a dozen sequential Supabase reads. Every review action in this process (the POSTs under /api/review/,
# the "faux" on a deal, a news line hidden, an ingestion or a news pass finishing) calls
# invalidate_pending_count(), so the badge follows the owner's own moves at once; the TTL bounds how long a
# change made elsewhere (a publish from Julien's machine, a cron run) takes to show.
PENDING_COUNT_TTL_S = 300
_count_lock = threading.Lock()
# last_good: the latest count computed with every read OK. A degraded computation (a read failed -- typically the
# first one after a deploy restarts the app) is never cached; the badge shows last_good instead when there is one.
# The verdict reads above fail open: on the page a line too many is fine, but a badge count built on "nothing set
# aside" brings back every line the owner already dealt with -- 25 for 3 after a deploy (2026-10-10) -- and was
# then cached for five minutes. _compute_pending_count collects the failed reads here and treats its result as
# degraded (not cached, not shown over the last sound figure). None outside a count: the page records nothing.
_FAILED_READS = contextvars.ContextVar("review_failed_reads", default=None)


def _note_failed_read(what):
    failed = _FAILED_READS.get()
    if failed is not None:
        failed.append(what)
    print(f"[review] {what} unreadable, read as empty", flush=True)


_count_cache = {"value": None, "at": 0.0, "generation": 0, "last_good": None}


def invalidate_pending_count():
    """Drop the cached badge count; the next pending_count() recomputes it."""
    with _count_lock:
        _count_cache["value"] = None
        _count_cache["generation"] += 1


def invalidates_pending_count():
    """FastAPI dependency for a route that changes what the queues hold: drops the cached count once the
    route has run, whether it succeeded or not (a failed write may still have landed part-way)."""
    try:
        yield
    finally:
        invalidate_pending_count()


def pending_count():
    """-> dict: how many rows each queue still holds, plus their total, for the badge on the home page's
    /review icon (2026-10-05). A queue whose store is unreachable counts 0 rather than failing the whole
    count -- the badge is an invitation to open the page, never a reason to break the home page.

    The news figure is counted in the base (count_news_items_to_review, no limit), not by measuring the page's
    own capped list, so a backlog of more than 100 shows its real size.

    Served from a cache for up to PENDING_COUNT_TTL_S, dropped by invalidate_pending_count()."""
    with _count_lock:
        cached, generation = _count_cache["value"], _count_cache["generation"]
        if cached is not None and time.monotonic() - _count_cache["at"] < PENDING_COUNT_TTL_S:
            return dict(cached)
    counts = _compute_pending_count()
    ok = not counts.pop("_degraded", False)
    with _count_lock:
        if not ok:
            # a read failed: neither cache it nor show it over a sound earlier figure (it was 25 for 3, 2026-10-10)
            last = _count_cache["last_good"]
            return dict(last) if last is not None else counts
        _count_cache["last_good"] = dict(counts)
        # an action that landed while this was being computed may have changed a queue: don't keep the result
        if _count_cache["generation"] == generation:
            _count_cache.update(value=dict(counts), at=time.monotonic())
    return counts


def panel_enabled():
    from funding import panel
    return panel.ENABLED


def _compute_pending_count():
    """-> the counts, plus "_degraded": True when any read failed, so pending_count() neither caches nor shows them
    over a sound earlier figure (it pops the key: the API never returns it)."""
    counts = {"news": 0, "companies": 0, "proto_news": 0, "counterparties": 0}
    ok = True
    try:
        counts["news"] = count_news_to_review()
    except Exception:
        ok = False
        print(f"[review] badge: the news count failed, counted as 0\n{traceback.format_exc()}", flush=True)
    try:
        failed = []
        token = _FAILED_READS.set(failed)
        try:
            comps, proto_news, cparties, err = funding_queues(with_sources=False)
        finally:
            _FAILED_READS.reset(token)
        if failed:
            ok = False
        if not err:
            counts["companies"], counts["proto_news"] = len(comps), len(proto_news)
            counts["counterparties"] = len(cparties)
        elif panel_enabled():
            ok = False
            print(f"[review] badge: the funding queues counted as 0: {err}", flush=True)
    except Exception:
        ok = False
        print(f"[review] badge: the funding queues failed, counted as 0\n{traceback.format_exc()}", flush=True)
    counts["total"] = sum(counts[k] for k in ("news", "companies", "proto_news", "counterparties"))
    if not ok:
        counts["_degraded"] = True
    return counts


# ─────────────────────────── page ───────────────────────────
def _e(s):
    return html.escape(str(s)) if s is not None else ""


def _name_key(name):
    """The site_candidates key for a company name, so the form can tell the proposal it used (or refused) apart
    from a site the owner pasted himself."""
    return norm_name(name) if name else ""


def _link(u, text):
    return (f'<a href="{_e(u)}" target="_blank" rel="noopener noreferrer">{text}</a>'
            if str(u or "").startswith("http") else text)


def _add_form(name, news_id=None, candidate=None, pairs=None, news_ids=None, direct_link=False):
    """The shared site action. News rows can search existing compspro startups and link directly;
    other review sections keep the free-URL ingestion action because they lack a safe news_items row.

    `candidate` is site_finder's proposal for this name when it has one (migration 031): the field arrives
    pre-filled and the evidence sits under it, so the move is one click. It stays a proposal -- the input is
    editable, nothing is queued until the owner submits.

    `news_ids` are all rows of a grouped card. Direct linking is only enabled when `direct_link` is true,
    which is reserved for the /review news_items queue.
    """
    value, note = "", ""
    if candidate and candidate.get("state") == "proposed" and candidate.get("url"):
        value = f' value="{_e(candidate["url"])}"'
        evidence = candidate.get("evidence") or {}
        jev = candidate.get("jev_score")
        bits = [_e(candidate.get("domain"))]
        if isinstance(jev, (int, float)):
            bits.append(f"Jev {jev:.2f}")
        # Both, when there are both: the link's text says the host was offered as the company, the sentence
        # around it is what lets the owner tell the subject from the fund that led its round -- which is the
        # mistake this proposal can still make.
        anchor = evidence.get("anchor") or evidence.get("result_name")
        quote = evidence.get("quote") or evidence.get("snippet_or_content")
        if anchor:
            bits.append("lien « " + _e(str(anchor)[:60]) + " »")
        if quote:
            bits.append("« " + _e(str(quote)[:160]) + " »")
        if evidence.get("result_url"):
            bits.append("source " + _link(evidence["result_url"], _e(evidence["result_url"])))
        note = f'<div class="muted prop">proposé : {" · ".join(bits)}</div>'
    # pairs: the deal counterparties this company stands for (migration 034). Pasting its site on that row IS
    # the answer to "who is this counterparty?", so the click carries the deals' natural keys and the worker
    # records the decision once the startup exists -- instead of the company coming back one load later as a
    # question about itself in "contreparties à confirmer".
    keys = ("acquirer_key", "target_key", "side")
    deals = ""
    if pairs:
        wanted = [{k: d[k] for k in keys} for d in pairs if all(d.get(k) for k in keys)]
        if wanted:
            deals = f' data-pairs="{_e(json.dumps(wanted))}"'
    direct = ' data-direct-link="true"' if direct_link else ""
    results = '<div class="startup-results" hidden></div>' if direct_link else ""
    return (f'<form class="add" data-name="{_e(name or "")}" data-name-key="{_e(_name_key(name))}"{direct}'
            + (f' data-news-id="{_e(news_id)}"' if news_id is not None else "")
            + (f' data-news-ids="{_e(" ".join(str(i) for i in news_ids))}"' if news_ids else "") + deals + '>'
            f'<input type="text" name="url" placeholder="site de l\'entreprise" autocomplete="off"'
            f' spellcheck="false"{value}>'
            f'{results}<button type="submit">Ajouter</button><span class="say"></span>{note}</form>')


def _news_rows(rows, props=None):
    """One card per company (news_groups): the articles listed, one Ajouter and one Ignorer for all of them.

    Every article keeps its id where a script can find it: the card's <tr> and both of its controls carry
    data-news-ids (space-separated, so `[data-news-ids~="1450"]` selects the card of article 1450), each article
    sits in a div.art[data-news-id], and Ignorer / the form keep data-id / data-news-id (the card's newest
    article), as before grouping."""
    props = props or {}
    out = []
    for group in news_groups(rows):
        first = group[0]
        ids = [n.get("id") for n in group]
        arts = []
        for n in group:
            conf = n.get("match_confidence")
            meta = " · ".join(x for x in [
                _e(n.get("source_name")), _e(str(n.get("published_at") or "")[:10]), _e(n.get("category")),
                # A body-anchor candidate replaced the one Jev refused: that score is not about it.
                (f"candidat rejeté à {conf:.2f}" if isinstance(conf, (int, float))
                 and n.get("match_candidate_via") != "body_anchor" else None)] if x)
            arts.append(f'<div class="art" data-news-id="{_e(n.get("id"))}">{_link(n.get("url"), _e(strip_em_dashes(n.get("title"))))}'
                        f'<div class="muted">{meta}</div>{_news_candidate_ask(n)}</div>')
        data_ids = _e(" ".join(str(i) for i in ids))
        label = "Ignorer" if len(group) == 1 else f"Ignorer les {len(group)}"
        out.append(
            f'<tr data-news-ids="{data_ids}"><td class="n">{_e(first.get("candidate") or "n.c.")}</td>'
            f'<td>{"".join(arts)}</td>'
            f'<td class="act">{_add_form(first.get("candidate"), first.get("id"), props.get(_name_key(first.get("candidate"))), news_ids=ids, direct_link=True)}'
            f'<button class="dismiss" data-id="{_e(first.get("id"))}" data-ids="{data_ids}">{label}</button></td></tr>')
    return "".join(out)


def _news_candidate_ask(n):
    """The « C'est elle » / « Non » pair on an article whose near miss Jev refused (migration 063), only when
    news_to_review could name that startup in the compspro index. Same idiom as the counterparty queue's
    cp-yes / cp-no: one POST, the row leaves the list either way, nothing is linked on a guess."""
    cand = n.get("match_candidate")
    if not cand or not cand.get("id"):
        return ""
    data = f' data-news-id="{_e(n.get("id"))}" data-startup-id="{_e(cand["id"])}"'
    domain = f' · {_e(cand["domain"])}' if cand.get("domain") else ""
    if n.get("match_candidate_via") == "body_anchor":
        domain += " · lien officiel dans l'article"
    return (f'<div class="muted nc">candidat : <b>{_e(cand.get("name") or cand["id"])}</b>{domain} '
            f'<button class="nc-yes"{data}>C\'est elle</button>'
            f'<button class="nc-no"{data}>Non</button><span class="say"></span></div>')


def _company_rows(comps, props=None):
    props = props or {}
    out = []
    for c in comps:
        deals = "<br>".join(f'{_e(d["role"])} <b>{_e(d["other"])}</b> · {_e(d["date"] or "date inconnue")}'
                            + (f' · {_e(d["amount"])}' if d["amount"] else "") for d in c["deals"])
        src = "".join(f'<li>{_link(s["url"], _e(s["host"]))}'
                      + (f'<blockquote>{_e(strip_em_dashes(s["evidence_quote"]))}</blockquote>' if s["evidence_quote"] else "")
                      + "</li>" for s in c["sources"])
        # A line split out of a list of targets ("Dragos, runZero, NetRise") says where it comes from, and its
        # Ajouter does not answer the deal's counterparty question (no pairs): the deal names three companies, so
        # recording one startup as "the" target would be wrong. The company leaves this queue once compspro has it
        # under this name; its siblings stay until they are added or set aside.
        origin = sorted({d["counterparty"] for d in c["deals"] if d.get("split") and d.get("counterparty")})
        note = "".join(f'<div class="muted">extrait de « {_e(o)} »</div>' for o in origin)
        pairs = [d for d in c["deals"] if not d.get("split")]
        out.append(f'<tr><td class="n">{_e(c["name"])}</td><td>{deals}{note}'
                   f'<details><summary>{len(c["sources"])} source(s)</summary><ul>{src}</ul></details></td>'
                   f'<td class="act">{_add_form(c["name"], candidate=props.get(_name_key(c["name"])), pairs=pairs)}'
                   # The way out of this queue other than ingesting (migration 032). Most of these names are
                   # acquirers that will never be on the map, and without this they came back on every load.
                   f'<button class="drop" title="Écarter : pas une société pour cette carte"'
                   f' data-name="{_e(c["name"])}" data-name-key="{_e(_name_key(c["name"]))}">×</button>'
                   # The deal itself is false (Julien 2026-10-11): it usually already shows on the page of the side
                   # that IS on the map. Same verdict as the panel's "✕ faux" (rejected_acquisitions, migration 035),
                   # for every deal on the line at once -- the line leaves this queue and the fiche alike.
                   f'<button class="fake" title="Rachat faux : le retirer de la revue et de la fiche"'
                   f' data-name="{_e(c["name"])}" data-deals="{_e(json.dumps(_fake_deals(c)))}">✕ faux</button>'
                   f'<span class="say"></span></td></tr>')
    return "".join(out)


def _fake_deals(c):
    """The line's deals as /api/review/acquisitions/reject takes them: the natural keys plus both names, readable."""
    out = []
    for d in c["deals"]:
        if not (d.get("acquirer_key") and d.get("target_key")):
            continue
        mine, other = d.get("counterparty") or c["name"], d.get("other")   # the deal's own spelling, unsplit
        acquirer, target = (other, mine) if d.get("side") == "target" else (mine, other)
        out.append({"acquirer_key": d["acquirer_key"], "target_key": d["target_key"],
                    "acquirer_name": acquirer, "target_name": target})
    return out


def _proto_news_rows(rows, props=None):
    props = props or {}
    return "".join(
        f'<tr><td class="n">{_e(n["candidate"] or "n.c.")}</td>'
        f'<td>{_link(n["url"], _e(strip_em_dashes(n["title"])))}<div class="muted">{_e(n["publisher_host"])} · '
        f'{_e(n["published_date"] or "")} · '
        f'{"flux quotidien" if n.get("origin") == "daily" else "fiche " + _e(n["filed_under"])}</div></td>'
        f'<td class="act">{_add_form(n["candidate"], n.get("news_id"), props.get(_name_key(n["candidate"])))}'
        # The way out of this queue other than ingesting (migration 038): stored by the article's URL and headline,
        # since half of these rows are funding_news, rewritten (new ids) by every publish.
        f'<button class="ignore" data-url="{_e(n["url"])}" data-title="{_e(n["title"])}"'
        + (f' data-news-id="{_e(n["news_id"])}"' if n.get("news_id") is not None else "")
        + '>Ignorer</button></td></tr>' for n in rows)


def _counterparty_rows(rows):
    """One row per (company name, side): the deal on the left, the map's candidate on the right, and the two
    answers. The candidate's description is shown in full rather than linked away to: telling Cyera's Ryft from
    ryftpay.com is the whole decision, and it takes one line of what each company does."""
    out = []
    for e in rows:
        c = e["candidate"]
        deals = "<br>".join(f'{_e(d["role"])} <b>{_e(d["other"])}</b> · {_e(d["date"] or "date inconnue")}'
                            + (f' · {_e(d["amount"])}' if d["amount"] else "") for d in e["deals"])
        quotes = "".join(f'<li>{_link(s["url"], _e(s["host"]))}'
                         + (f'<blockquote>{_e(strip_em_dashes(s["evidence_quote"]))}</blockquote>' if s["evidence_quote"] else "")
                         + "</li>" for s in e["sources"])
        site = _link("https://" + str(c["domain"] or ""), _e(c["domain"])) if c["domain"] else "n.c."
        d0 = e["deals"][0]
        data = (f'data-acquirer-key="{_e(d0["acquirer_key"])}" data-target-key="{_e(d0["target_key"])}" '
                f'data-side="{_e(e["side"])}" data-startup-id="{_e(c["id"])}"')
        out.append(
            f'<tr><td class="n">{_e(e["name"])}</td>'
            f'<td>{deals}<details><summary>{len(e["sources"])} citation(s)</summary><ul>{quotes}</ul></details></td>'
            f'<td class="cand"><b>{_e(c["name"])}</b> · {site}'
            f'<div class="muted">{_e(strip_em_dashes(c["description"]))}</div></td>'
            f'<td class="act"><button class="cp-yes" {data}>C\'est elle</button>'
            f'<button class="cp-no" {data}>Homonyme</button><span class="say"></span></td></tr>')
    return "".join(out)


def _section(title, rows_html, count, error, empty="Aucune.", articles=None):
    """One queue. The row count sits in a span of its own and the table carries the empty note next to it, so
    treating a row (ingested or ignored) can drop the line, decrement the count and, at zero, say "Aucune."
    without reloading the page. `articles`: the number of articles behind the cards of a grouped queue, shown
    next to the count when it differs ("28 · 32 articles")."""
    arts = ""
    if articles is not None:
        hide = "" if articles != count else " hidden"
        arts = f'<span class="articles"{hide}> · <span class="n-art">{articles}</span> articles</span>'
    head = (f'<h2>{_e(title)}' + ("" if error else f' · <span class="count">{count}</span>{arts}') + '</h2>')
    if error:
        return f'{head}<p class="warn">{_e(error)}</p>'
    hidden = "" if rows_html else ' hidden'
    return (f'<section class="queue">{head}'
            f'<table{hidden}>{rows_html}</table>'
            f'<p class="empty"{"" if not rows_html else " hidden"}>{_e(empty)}</p></section>')


def render():
    news, news_err = news_to_review()
    comps, proto_news, cparties, proto_err = funding_queues()
    # One read for the three queues that share the paste-a-site form (migration 031). The counterparty queue is
    # left out on purpose: there the map already HAS a company of that name and the question is whether it is the
    # right one, so a site to ingest is not what is missing.
    props = site_proposals([n.get("candidate") for n in news],
                           [c["name"] for c in comps],
                           [n.get("candidate") for n in proto_news])
    return f"""<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Revue manuelle · Kinn</title>
{FAVICON_LINKS}<style>
{THEME_CSS}{LOGO_CSS}body{{background:var(--surface);color:var(--text);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;margin:0;padding:24px}}
h2{{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--text-faint);margin:28px 0 8px}}
#rv-header{{display:flex;align-items:center;gap:16px;margin-bottom:6px}}
#rv-header{{--logo-h:22px;--logo-shift:-4px;--logo-halo:var(--surface)}} #rv-header a.kinn-logo:hover{{text-decoration:none}}
#rv-header h1{{font-size:20px;font-weight:700;margin:0}}
.muted{{color:var(--text-faint);font-size:12px}} a{{color:var(--info);text-decoration:none}} a:hover{{text-decoration:underline}}
table{{width:100%;border-collapse:collapse;max-width:1200px}} td{{padding:10px 12px;border-top:1px solid var(--border);vertical-align:top}}
td.n{{font-weight:600;color:var(--text);white-space:nowrap;width:1%}} td.act{{white-space:nowrap;width:1%}}
td.cand{{width:34%}} td.cand .muted{{margin-top:3px}}
button.cp-yes,button.nc-yes{{border-color:var(--success);color:var(--success-text)}}
button.cp-yes:hover,button.nc-yes:hover{{background:var(--success-bg)}}
.art .nc{{margin-top:3px}} .art .nc button{{font-size:12px;padding:2px 7px;margin-left:6px}}
button.cp-no+.say{{margin-left:8px}} td.act button+button{{margin-left:6px}}
button.drop{{color:var(--text-faint);font-size:15px;line-height:1;padding:4px 9px}}
button.drop:hover{{background:var(--surface-2);color:var(--text)}} button.drop+.say{{margin-left:8px}}
button.fake{{color:var(--danger)}} button.fake:hover{{background:var(--danger-bg)}} button.fake+.say{{margin-left:8px}}
blockquote{{margin:4px 0;padding:4px 8px;background:var(--surface-2);border-left:2px solid var(--border);color:var(--text-muted);font-size:12px}}
summary{{cursor:pointer;color:var(--text-faint);font-size:12px}} ul{{margin:6px 0;padding-left:18px}}
.empty{{color:var(--text-faint)}} .warn{{color:var(--warning-text)}}
form.add{{display:inline-flex;gap:6px;align-items:center;margin:0 8px 0 0;flex-wrap:wrap;position:relative}}
form.add .startup-results{{position:absolute;z-index:3;top:31px;left:0;display:flex;flex-direction:column;min-width:280px;max-width:360px;background:var(--surface-2);border:1px solid var(--border);border-radius:6px;padding:3px}}
form.add .startup-result{{border:0;text-align:left;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
form.add .startup-result:hover{{background:var(--surface-2)}}
form.add .prop{{flex-basis:100%;margin-top:3px;max-width:320px;white-space:normal}}
input[type=text]{{background:var(--surface-2);border:1px solid var(--border);border-radius:6px;color:var(--text);padding:5px 8px;width:190px}}
button{{background:var(--surface-2);border:1px solid var(--border);border-radius:6px;color:var(--text);padding:5px 10px;cursor:pointer}}
button:hover{{background:var(--surface-2)}} .say{{font-size:12px;color:var(--text-faint)}}
tr.done{{opacity:.3;transition:opacity .35s}}
.art+.art{{margin-top:8px}}
[hidden]{{display:none}}
</style></head><body>
<div id="rv-header">{LOGO_LINK}<h1>Revue manuelle</h1>__EDIT_TOGGLE__</div>
<p class="muted">Ce que la carte ne connaît pas encore. Dans « News sans startup dans la base », saisir un nom ou un site propose les startups existantes : le rattachement direct se fait en sélectionnant l'une d'elles, sans ingestion. Pour les autres files, l'article/source n'est pas un row news_items directement rattachable : la recherche n'est pas activée et « Ajouter » garde le parcours d'ingestion. Coller le site d'une société pour la mettre en file d'ingestion ; « Ignorer » sort une news de la liste sans rien ajouter, « × » écarte une société pour de bon, « ✕ faux » retire un rachat erroné de la revue et de la fiche. Dans les deux cas la ligne quitte la liste. Une société mise en file emmène son article avec elle : dès que l'ingestion aboutit, l'article est rattaché à la fiche de la startup, et s'il annonce une levée il en devient un tour. Un tiret en première colonne : le titre ne nomme pas la société, il faut lire l'article. Dans « contreparties à confirmer », lire la fiche candidate avant de répondre : le nom se trompe une fois sur deux.</p>
{_section("News sans startup dans la base", _news_rows(news, props), len(news_groups(news)), news_err, articles=len(news))}
{_section("Contreparties de rachat absentes", _company_rows(comps, props), len(comps), proto_err)}
{_section("News de levée ou d'acquisition non rattachées", _proto_news_rows(proto_news, props), len(proto_news), proto_err)}
{_section("Contreparties à confirmer", _counterparty_rows(cparties), len(cparties), proto_err)}
<script>
function say(el, text) {{
  const out = el.querySelector(".say");
  if (out) out.textContent = text;
}}

// A treated row leaves the list. It is faded first (.done) and dropped a moment later, so the owner sees WHICH
// line was taken before it goes; its section then loses one from its count and falls back to "Aucune." when the
// last row goes -- otherwise the page keeps a wall of lines already dealt with (2026-10-05).
function retire(tr) {{
  tr.classList.add("done");
  setTimeout(() => {{
    const section = tr.closest("section.queue");
    tr.remove();
    if (!section) return;
    const left = section.querySelectorAll("tr").length;
    const count = section.querySelector(".count");
    if (count) count.textContent = left;
    const arts = section.querySelector(".articles");
    if (arts) {{
      const n = section.querySelectorAll(".art").length;
      arts.querySelector(".n-art").textContent = n;
      arts.hidden = n === left;
    }}
    const table = section.querySelector("table"), empty = section.querySelector(".empty");
    if (!left) {{ if (table) table.hidden = true; if (empty) empty.hidden = false; }}
  }}, 450);
}}

const reviewSearchTimers = new WeakMap();
const reviewSearchVersions = new WeakMap();

document.addEventListener("input", (ev) => {{
  const input = ev.target.closest('form.add[data-direct-link] input[name="url"]');
  if (!input) return;
  const form = input.form;
  delete form.dataset.startupId;
  const submit = form.querySelector('button[type="submit"]');
  if (submit) submit.textContent = "Ajouter";
  const list = form.querySelector(".startup-results");
  const query = input.value.trim();
  clearTimeout(reviewSearchTimers.get(form));
  const version = (reviewSearchVersions.get(form) || 0) + 1;
  reviewSearchVersions.set(form, version);
  if (query.length < 2) {{ list.hidden = true; list.replaceChildren(); return; }}
  reviewSearchTimers.set(form, setTimeout(async () => {{
    try {{
      const r = await fetch("/api/search?q=" + encodeURIComponent(query) + "&kind=startup");
      if (!r.ok || reviewSearchVersions.get(form) !== version) return;
      const matches = (await r.json()).filter(item => item.kind === "startup" && item.startup_id);
      list.replaceChildren();
      matches.forEach(item => {{
        const option = document.createElement("button");
        option.type = "button";
        option.className = "startup-result";
        option.dataset.startupId = item.startup_id;
        option.dataset.site = item.domain || item.website || "";
        option.textContent = [item.name, item.domain || item.website].filter(Boolean).join(" · ");
        list.appendChild(option);
      }});
      list.hidden = matches.length === 0;
    }} catch (_) {{ list.hidden = true; }}
  }}, 180));
}});

document.addEventListener("click", (ev) => {{
  const option = ev.target.closest("button.startup-result");
  if (!option) return;
  const form = option.closest("form.add[data-direct-link]");
  const input = form.querySelector('input[name="url"]');
  form.dataset.startupId = option.dataset.startupId;
  input.value = option.dataset.site || option.textContent;
  form.querySelector('button[type="submit"]').textContent = "Rattacher";
  const list = form.querySelector(".startup-results");
  list.hidden = true;
  list.replaceChildren();
}});

document.addEventListener("submit", async (ev) => {{
  const form = ev.target.closest("form.add");
  if (!form) return;
  ev.preventDefault();
  const url = form.url.value.trim();
  if (!url) return say(form, "site manquant");
  const btn = form.querySelector('button[type="submit"]');
  btn.disabled = true; say(form, "envoi…");
  const startupId = form.dataset.startupId;
  const directLink = startupId && form.dataset.directLink === "true";
  try {{
    if (directLink) {{
      const newsIds = (form.dataset.newsIds || form.dataset.newsId || "").split(" ").filter(Boolean);
      for (const newsId of newsIds) {{
        const r = await fetch("/api/review/news/" + encodeURIComponent(newsId) + "/link-startup", {{
          method: "POST", headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ startup_id: startupId }}),
        }});
        if (!r.ok) {{
          const body = await r.json().catch(() => ({{}}));
          say(form, body.detail || ("erreur " + r.status));
          if (directLink) setTimeout(() => window.location.reload(), 450);
          else btn.disabled = false;
          return;
        }}
      }}
      say(form, "rattachée");
      retire(form.closest("tr"));
      return;
    }}
    const r = await fetch("/api/ingest?url=" + encodeURIComponent(url), {{ method: "POST" }});
    const body = await r.json().catch(() => ({{}}));
    if (!r.ok) {{ say(form, body.detail || ("erreur " + r.status)); btn.disabled = false; return; }}
    say(form, "en file d'attente");
    // What became of the proposal (migration 031). Sent whatever the owner submitted, including a site he
    // pasted over it: the server compares the host and records the proposal as used or as rejected, which is
    // what stops a wrong one being offered again on the next article. Never blocks the ingestion.
    const nameKey = form.dataset.nameKey;
    if (nameKey) await fetch("/api/review/site/" + encodeURIComponent(nameKey), {{
      method: "POST", headers: {{ "Content-Type": "application/json" }}, body: JSON.stringify({{ url: url }}),
    }}).catch(() => {{}});
    // The deal counterparties this company stands for (migration 034): the click is the answer, so the pairs
    // go with the queue row and the worker writes the decision once the startup exists. Without this the
    // company came back one load later in "contreparties à confirmer", as a question about itself.
    if (form.dataset.pairs && body.id) {{
      await fetch("/api/review/queued-counterparty", {{
        method: "POST", headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ ingestion_id: body.id, pairs: JSON.parse(form.dataset.pairs) }}),
      }}).catch(() => {{}});
    }}
    // The news row leaves the list, carrying the queue row it now waits on (migration 033): the worker points
    // the article at the startup that comes out of that ingestion, so the article follows the company it made
    // the owner add instead of being thrown away. Without the queue id this is the plain "dealt with" mark.
    // A grouped card (several articles about one company) hands every one of its articles to that ingestion.
    const newsIds = (form.dataset.newsIds || form.dataset.newsId || "").split(" ").filter(Boolean);
    const waitOn = body.id ? "?queued_ingestion_id=" + encodeURIComponent(body.id) : "";
    for (const newsId of newsIds) {{
      await fetch("/api/review/news/" + encodeURIComponent(newsId) + "/dismiss" + waitOn, {{ method: "POST" }}).catch(() => {{}});
    }}
    retire(form.closest("tr"));
  }} catch (e) {{
    say(form, "réseau indisponible");
    if (directLink) setTimeout(() => window.location.reload(), 450);
    else btn.disabled = false;
  }}
}});

// "C'est elle" / "Non" on a news candidate (migration 063): the startup Jev refused below the confirmation
// bar. "C'est elle" links the article to THAT startup -- the server re-checks the id against the row's stored
// candidate, so the page cannot name another one -- and "Non" is the existing dismissal, with no ingestion to
// wait on. Only the answered article leaves; its card's other articles are separate rows, still unknown.
document.addEventListener("click", async (ev) => {{
  const btn = ev.target.closest("button.nc-yes, button.nc-no");
  if (!btn) return;
  const art = btn.closest(".art"), row = btn.closest("tr");
  const yes = btn.classList.contains("nc-yes");
  const buttons = art.querySelectorAll("button");
  buttons.forEach(b => b.disabled = true);
  say(art, "envoi…");
  const base = "/api/review/news/" + encodeURIComponent(btn.dataset.newsId);
  try {{
    const r = await fetch(yes ? base + "/link" : base + "/dismiss", yes
      ? {{ method: "POST", headers: {{ "Content-Type": "application/json" }},
           body: JSON.stringify({{ startup_id: btn.dataset.startupId }}) }}
      : {{ method: "POST" }});
    if (!r.ok) {{
      const d = await r.json().catch(() => ({{}}));
      say(art, d.detail || ("erreur " + r.status));
      buttons.forEach(b => b.disabled = false);
      return;
    }}
    if (row.querySelectorAll(".art").length > 1) {{
      // The answered article is gone from the card, so the card's remaining
      // decision must stop carrying its id: "Ignorer les N" would POST a dismiss
      // for a now-linked row, which the guard refuses, and report that refusal as
      // a failure on work that succeeded. Same bookkeeping as the dismiss handler.
      const left = [...row.querySelectorAll(".art")]
        .map(a => a.dataset.newsId).filter(id => id !== btn.dataset.newsId);
      art.remove();
      row.dataset.newsIds = left.join(" ");
      const drop = row.querySelector("button.dismiss");
      if (drop) {{
        drop.dataset.ids = left.join(" "); drop.dataset.id = left[0];
        drop.textContent = left.length === 1 ? "Ignorer" : "Ignorer les " + left.length;
      }}
      const form = row.querySelector("form.add");
      if (form) {{ form.dataset.newsIds = left.join(" "); form.dataset.newsId = left[0]; }}
      const n = row.querySelector(".n-art");
      if (n) n.textContent = left.length;
    }} else retire(row);
  }} catch (e) {{
    say(art, "réseau indisponible");
    buttons.forEach(b => b.disabled = false);
  }}
}});

// "C'est elle" / "Homonyme": the owner says whether the company named by the deal is the one the map has under
// that name. Both are the same write (migration 029) -- a rejection is stored, not ignored, so the pair stops
// being proposed. The row leaves the queue either way.
document.addEventListener("click", async (ev) => {{
  const btn = ev.target.closest("button.cp-yes, button.cp-no");
  if (!btn) return;
  const row = btn.closest("tr");
  row.querySelectorAll("button").forEach(b => b.disabled = true);
  say(row, "envoi…");
  const body = {{
    acquirer_key: btn.dataset.acquirerKey, target_key: btn.dataset.targetKey, side: btn.dataset.side,
    startup_id: btn.classList.contains("cp-yes") ? btn.dataset.startupId : null,
  }};
  try {{
    const r = await fetch("/api/review/counterparty", {{
      method: "POST", headers: {{ "Content-Type": "application/json" }}, body: JSON.stringify(body) }});
    if (!r.ok) {{
      const d = await r.json().catch(() => ({{}}));
      say(row, d.detail || ("erreur " + r.status));
      row.querySelectorAll("button").forEach(b => b.disabled = false);
      return;
    }}
    say(row, body.startup_id ? "rattachée" : "écartée");
    retire(row);
  }} catch (e) {{
    say(row, "réseau indisponible");
    row.querySelectorAll("button").forEach(b => b.disabled = false);
  }}
}});

// The × on a company of the "contreparties de rachat absentes" queue: not a société for this map (a listed
// group, a fund, a foreign acquirer). The refusal is stored by name (migration 032), so every deal naming that
// company drops out of the queue and stays out -- nothing else about the deal changes.
document.addEventListener("click", async (ev) => {{
  const btn = ev.target.closest("button.drop");
  if (!btn) return;
  const row = btn.closest("tr");
  row.querySelectorAll("button").forEach(b => b.disabled = true);
  say(row, "envoi…");
  try {{
    const r = await fetch("/api/review/company/" + encodeURIComponent(btn.dataset.nameKey) + "/dismiss", {{
      method: "POST", headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ name: btn.dataset.name }}),
    }});
    if (!r.ok) {{
      const d = await r.json().catch(() => ({{}}));
      say(row, d.detail || ("erreur " + r.status));
      row.querySelectorAll("button").forEach(b => b.disabled = false);
      return;
    }}
    say(row, "écartée");
    retire(row);
  }} catch (e) {{
    say(row, "réseau indisponible");
    row.querySelectorAll("button").forEach(b => b.disabled = false);
  }}
}});

// "✕ faux" on a company of the "contreparties de rachat absentes" queue: the deal is false. Every deal on the line
// is rejected (rejected_acquisitions, migration 035), which takes it off this queue AND off the startup's page,
// and keeps it off after the next publish. The company itself is not set aside: a true deal naming it later
// still comes up.
document.addEventListener("click", async (ev) => {{
  const btn = ev.target.closest("button.fake");
  if (!btn) return;
  const deals = JSON.parse(btn.dataset.deals || "[]");
  if (!deals.length) return;
  const list = deals.map(d => `- ${{d.target_name}} racheté par ${{d.acquirer_name}}`).join("\\n");
  if (!confirm(`Marquer comme faux :\\n${{list}}\\n\\nRetiré de la revue et de la fiche, y compris après les prochaines publications.`)) return;
  const row = btn.closest("tr");
  row.querySelectorAll("button").forEach(b => b.disabled = true);
  say(row, "envoi…");
  try {{
    const r = await fetch("/api/review/acquisitions/reject", {{
      method: "POST", headers: {{ "Content-Type": "application/json" }}, body: JSON.stringify({{ deals: deals }}) }});
    if (!r.ok) {{
      const d = await r.json().catch(() => ({{}}));
      say(row, d.detail || ("erreur " + r.status));
      row.querySelectorAll("button").forEach(b => b.disabled = false);
      return;
    }}
    say(row, "retiré");
    retire(row);
    // the other lines split out of the same deal ("Dragos, runZero, NetRise") lose it too
    const gone = new Set(deals.map(d => d.acquirer_key + "|" + d.target_key));
    document.querySelectorAll("button.fake").forEach(other => {{
      const tr = other.closest("tr");
      if (tr === row || tr.classList.contains("done")) return;
      const theirs = JSON.parse(other.dataset.deals || "[]");
      if (theirs.length && theirs.every(d => gone.has(d.acquirer_key + "|" + d.target_key))) retire(tr);
    }});
  }} catch (e) {{
    say(row, "réseau indisponible");
    row.querySelectorAll("button").forEach(b => b.disabled = false);
  }}
}});

// "Ignorer" on a card of "news sans startup": every article of the card is set aside, one call each. An article
// whose call failed stays on the card (the others leave it), so a second click only retries what is left.
document.addEventListener("click", async (ev) => {{
  const btn = ev.target.closest("button.dismiss");
  if (!btn) return;
  const row = btn.closest("tr");
  const ids = (btn.dataset.ids || btn.dataset.id || "").split(" ").filter(Boolean);
  btn.disabled = true; btn.textContent = "…";
  const failed = [], done = [];
  for (const id of ids) {{
    let ok = false;
    try {{ ok = (await fetch("/api/review/news/" + encodeURIComponent(id) + "/dismiss", {{ method: "POST" }})).ok; }}
    catch (e) {{}}
    (ok ? done : failed).push(id);
  }}
  if (!failed.length) {{ retire(row); return; }}
  done.forEach(id => {{ const art = row.querySelector(`.art[data-news-id="${{id}}"]`); if (art) art.remove(); }});
  btn.dataset.ids = failed.join(" "); btn.dataset.id = failed[0];
  row.dataset.newsIds = failed.join(" ");
  const form = row.querySelector("form.add");
  if (form) {{ form.dataset.newsIds = failed.join(" "); form.dataset.newsId = failed[0]; }}
  btn.disabled = false; btn.textContent = "échec (" + failed.length + "/" + ids.length + ")";
}});

// "Ignorer" on a line of "news de levée ou d'acquisition non rattachées": nothing to do with this article here.
// Stored by its URL and headline (migration 038) and subtracted from the queue on every read, so the line stays
// out after a publish rewrites funding_news. A daily-watch line also takes its twin in "news sans startup" out.
document.addEventListener("click", async (ev) => {{
  const btn = ev.target.closest("button.ignore");
  if (!btn) return;
  btn.disabled = true; btn.textContent = "…";
  const body = {{ url: btn.dataset.url, title: btn.dataset.title || null,
                 news_id: btn.dataset.newsId ? Number(btn.dataset.newsId) : null }};
  try {{
    const r = await fetch("/api/review/proto-news/dismiss", {{
      method: "POST", headers: {{ "Content-Type": "application/json" }}, body: JSON.stringify(body) }});
    if (r.ok) {{ retire(btn.closest("tr")); return; }}
  }} catch (e) {{}}
  btn.disabled = false; btn.textContent = "échec";
}});
</script>
</body></html>"""
