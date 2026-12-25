"""A funding article from the daily watch becomes a round on the startup's page (2026-10-06).

The watch (news.py) already knows two things about an article: that it announces a round, and
which startup of the map it is about -- Jev confirmed the second one against that company's own
description, which is a stricter identity check than the funding pipeline performs on its own
Google News results. What it did not do is turn that into a FACT: the round never reached
funding_rounds, so the panel, the totals and the graph knew nothing about it.

This module does that, and it is deliberately thin: it does not re-implement extraction. It
builds the pipeline's own `doc` out of ONE source -- the article, fetched in full -- and hands it
to funding.extract.extract() and funding.postprocess.post_one() unchanged. So the prompt, the
entity check, the "is this a round or a rumour" guards, the date arbitration and the confidence
rule are byte-for-byte the ones every other fact in the base was produced by. The whole module is
the plumbing around that call: fetch, arbitration against what is already stored, and the write.

Why one article is enough to display. The watched media (Maddyness, TechCrunch, Tech.eu, FinSMEs) are
all `trusted` in funding/sources_whitelist.json, and postprocess.confidence() makes one trusted
FULL TEXT a 'confirmed' fact -- the same bar a pipeline round clears. A headline alone would not,
which is why the article is fetched rather than extracted from the feed's summary.

FinSMEs is read through a relay. Cloudflare keeps finsmes.com from plain HTTP, so the watch polls it through
Google News and its news_items.url is a news.google.com redirect. fetch_article reads such a link (and any page
answering a Cloudflare challenge) with relay_reader's headless Chromium -- site_finder's machinery, one browser per
pass at most -- and the round is sourced to the URL the browser resolved (www.finsmes.com/...), so its host,
tier and family are the publisher's. news_items.url keeps the relay link: it is the feed's identity (url_key
dedups the next poll against it), and funding_rounds.source_news_item_id already ties the round to that row.

Two histories in one table. These rounds are written straight into Supabase with origin='veille'
(migration 030) because the local SQLite store -- the pipeline's source of truth -- knows nothing
about them. funding/publish.py therefore leaves them alone, and retracts one when a later publish
brings the same round in from the pipeline. The pipeline wins every arbitration: its view of a
round is built from every source it found, this one from a single article.

Off unless NEWS_FACTS=1. Like FUNDING_ON_INGEST, that is a separate decision from the flags that
only READ facts: this one spends on Mistral.

CLI::

    python news_facts.py --run                 # drain the queue
    python news_facts.py --run --dry-run       # what it would call, and what it would cost
    python news_facts.py --item 42             # one article, queued or not
    python news_facts.py --queue               # what is waiting
"""
import argparse
import os
import tempfile
from urllib.parse import urlsplit


import net_security
import relay_reader
import storage

# $ cap for ONE article. An article is a single source, so its prompt is a fraction of a startup's
# full extraction (~$0.0015 for a dozen sources): this leaves a wide margin and still stops a
# runaway page. NEWS_FACTS_MAX_COST overrides it.
DEFAULT_MAX_COST = 0.01

# How many articles one pass extracts. The watch stores ~20 deal articles a week over three feeds,
# of which a handful are linked, so this is a ceiling against a backlog or a feed gone mad, never a
# normal limit. 25 since 2026-10-10 (was 10; Julien's call).
# The cost cap scales with it: max_cost() is per article.
DEFAULT_LIMIT = 25

_FETCH_TIMEOUT_S = 20
_MAX_ARTICLE_BYTES = 4 * 1024 * 1024
_USER_AGENT = "KinnNewsBot/1.0 (+https://kinn.local)"


def enabled() -> bool:
    return os.environ.get("NEWS_FACTS") == "1"


def max_cost() -> float:
    try:
        return float(os.environ.get("NEWS_FACTS_MAX_COST") or DEFAULT_MAX_COST)
    except ValueError:
        return DEFAULT_MAX_COST


# ------------------------------------------------------------------ the article

def fetch_page(url: str) -> dict:
    """-> {"status", "html"[, "challenge"]}: the plain HTTP read of one article, the `plain` half of the PageReader.

    Its own fetch rather than funding/fetch.py's fetch_html: this runs in the web app, on a URL that came out of a
    third-party feed, so it goes through the same SSRF guard and the same size ceiling as every other outbound
    fetch here (net_security.safe_get, news.py's feed reader). funding/fetch.py has the same guard on its own
    requests-based fetch. A non-200 that is a Cloudflare challenge says so, which is what sends the page to the
    browser (relay_reader.PageReader).
    """
    try:
        net_security.assert_safe_url(url)
    except net_security.UnsafeURLError as e:
        return {"status": f"ERR:unsafe_url:{e}", "html": ""}
    try:
        # every redirect hop re-checked, the body streamed and cut at the ceiling (net_security.safe_get)
        response = net_security.safe_get(url, max_bytes=_MAX_ARTICLE_BYTES, timeout=_FETCH_TIMEOUT_S,
                                          headers={"User-Agent": _USER_AGENT})
        final_url = getattr(response, "url", None) or url
        if response.status_code != 200:
            return {"status": response.status_code, "html": "", "final_url": final_url,
                    "challenge": relay_reader.is_challenge(response.status_code, response.content)}
        return {"status": 200, "html": response.content.decode(response.encoding or "utf-8", "replace"),
                "final_url": final_url}
    except net_security.UnsafeURLError as e:
        return {"status": f"ERR:unsafe_url:{e}", "html": ""}
    except Exception as e:
        return {"status": f"ERR:{type(e).__name__}", "html": ""}


def page_reader(**kw) -> relay_reader.PageReader:
    """The reader for one pass: plain HTTP first, headless Chromium for a Google News relay link (FinSMEs) or a
    Cloudflare challenge -- the same machinery as site_finder's, launched on first need only and closed by the
    `with` block. `kw` is relay_reader.PageReader's (the tests inject a fake browser)."""
    kw.setdefault("label", "news facts")
    return relay_reader.PageReader(fetch_page, **kw)


def article_of(page: dict, url: str) -> dict:
    """A read page -> {"status", "text", "meta_date", "final_url"}, the shape funding/fetch.py's fetch_html returns
    plus `final_url`: where the article really is. For a relay link that is the publisher's URL the browser
    resolved (www.finsmes.com/...), never news.google.com; for a plain read it is the URL itself.

    The text comes out of the full rendered HTML exactly as it does out of a plain read -- trafilatura, precision
    first, no comments -- so the prompt sees the same kind of text whichever path read the page."""
    import trafilatura

    final_url = page.get("final_url") or url
    if page.get("status") != 200 or not page.get("html"):
        return {"status": page.get("status"), "text": "", "meta_date": None, "final_url": final_url}
    html = page["html"]
    text = trafilatura.extract(html, include_comments=False, favor_precision=True) or ""
    meta_date = None
    try:
        meta = trafilatura.extract_metadata(html, default_url=final_url)
        meta_date = meta.date if meta else None
    except Exception:
        pass
    return {"status": 200, "text": text, "meta_date": meta_date, "final_url": final_url}


def fetch_article(url: str, pages: relay_reader.PageReader | None = None) -> dict:
    """-> {"status", "text", "meta_date", "final_url"} for one article.

    `pages` is the pass's PageReader (process_pending opens one for the whole pass, so at most one browser is
    launched per pass). Without one, a reader is opened for this article alone and closed before returning -- the
    browser is still only launched if the URL needs it.
    """
    if pages is not None:
        return article_of(pages(url), url)
    with page_reader() as own:
        return article_of(own(url), url)


def host_of(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower().replace("www.", "")


def build_doc(row: dict, item: dict, article: dict, ambiguous: bool = False) -> dict:
    """The pipeline's `doc`, carrying this one article and nothing else.

    Every other key is the empty version of what a full run collects: no own-site pages, no
    Wikipedia, no headlines. That is not a degraded doc, it is an honest one -- the extraction will
    see exactly one source and the confidence rule will grade it as one source.

    `ambiguous` comes from funding_checks.ambiguous_name, i.e. from what the pipeline already
    measured about this name, rather than being guessed here. True turns on postprocess's homonym
    guard over the article text (a same-name company abroad), which is a second opinion on top of
    the matcher's own Jev confirmation.
    """
    from funding.whitelist import tier_of

    own = (row.get("domain") or "").split("/")[0].replace("www.", "")
    # Where the article really is: for a relay link (FinSMEs via Google News) the publisher's URL the browser
    # resolved, so the source is recorded -- and tiered, and counted as a family -- as finsmes.com, not as
    # news.google.com. news_items.url keeps the relay link (see process_item).
    url = article.get("final_url") or item["url"]
    return {
        "row": row,
        "articles": [{"url": url, "title": item["title"], "text": article["text"],
                      "published": item["published_at"], "meta_date": article.get("meta_date"),
                      "tier": tier_of(host_of(url), own)}],
        "own_site": [], "wikis": [], "headlines": [],
        "site_desc": row.get("description") or "",
        "context_keywords": {"en": [], "fr": None},
        "ambiguity": {"ambiguous": bool(ambiguous)},
        "pool_stats": {"source": "veille", "news_item_id": item["id"]},
    }


# A round dated more than this long before the article is a RECAP, not what the article reports.
# Measured on the first sixteen articles (2026-10-06): the one wrong fact of the batch was ElevenLabs'
# "avait levé un tour de table en série D de 500 millions de dollars en février dernier", written in
# October 2026 and resolved by the model to 2025-02 instead of 2026-02. A year out is past the six
# months _match_round allows, so it did not recognise the Series D the pipeline already held, and the
# page would have shown the round twice.
RECAP_DAYS = 60


def cap_recap_confidence(rounds: list[dict], published_at: str) -> list[dict]:
    """Downgrade a round the article merely recalls, so it is not displayed as a fact.

    The "one trusted full text is confirmed" rule (postprocess.confidence) was measured on articles
    REPORTING an event -- a publisher checks the round it is announcing, and gives a date it resolved
    against its own publication day. A round mentioned in passing in an article about something else
    has neither guarantee: the amount is from memory and the date is often relative ("en février
    dernier"), which is exactly where this goes wrong. Such a round is kept as 'probable', which the
    panel files under "tours probables / non vérifiés" instead of showing it among the facts.

    Not dropped: the fact may well be true and new (an article about one round often recalls a real
    earlier one the base is missing). It is the DISPLAY as a certainty that the evidence does not
    support -- and a probable round that is really a duplicate stays out of sight either way.
    """
    import datetime as dt

    try:
        article_day = dt.datetime.fromisoformat(published_at.replace("Z", "+00:00")).date()
    except (AttributeError, ValueError):
        return rounds
    for round_ in rounds:
        date = round_.get("announced_date")
        if not date or round_["confidence"] != "confirmed":
            continue
        padded = (date + "-01-01")[:10] if len(date) == 4 else (date + "-15")[:10] if len(date) == 7 else date[:10]
        try:
            day = dt.date.fromisoformat(padded)
        except ValueError:
            continue
        if (article_day - day).days > RECAP_DAYS:
            round_["confidence"] = "probable"
            round_["recap_of_an_older_round"] = True
    return rounds


def extract_rounds(row: dict, item: dict, article: dict, llm, ambiguous: bool = False, today=None) -> dict:
    """-> post_one's result for this article (its "funding_rounds" is what this module writes), or
    {"error": ...} when the model call failed. No cache: an article is extracted once, and the
    pipeline's caches are keyed by startup, not by source."""
    from funding import extract as fx, postprocess

    doc = build_doc(row, item, article, ambiguous)
    key = f"news-{item['id']}"
    res = fx.extract(key, doc, llm, today=today, acquisitions=False)
    if res.get("error"):
        return {"error": res["error"]}
    # confirm_acq is not passed: an acquisition reported by a watch article is out of scope here
    # (its counterparty has to be identified and possibly linked by hand -- migration 029), and
    # post_one's acquisition output is simply ignored below.
    out = postprocess.post_one(res, doc, today=today)
    # Keep the extraction envelope with the projected result. Historical CLI runs already cache
    # this envelope; the watch path must not discard the model payload and source map before a
    # caller can audit a title/full-text decision. `id_map` intentionally excludes article text.
    out.update({k: res[k] for k in ("raw", "model", "usage", "llm_secs", "prompt_chars",
                                    "extraction_schema", "id_map", "src_chars", "extracted_at") if k in res})
    return out


_EXTRACTION_ENVELOPE_KEYS = ("raw", "model", "usage", "llm_secs", "prompt_chars",
                             "extraction_schema", "id_map", "src_chars", "extracted_at")


def _persist_extraction_envelope(item: dict, result: dict) -> None:
    """Best-effort durable copy of the model response and source provenance.

    The funding cache is the configured writable data path and ``save_cached`` replaces the file
    atomically. This is audit instrumentation, not article state: a read-only/full filesystem must
    never turn a successfully extracted article into a failed fact. ``id_map`` and ``src_chars``
    are already text-free projections produced by funding.extract.extract().
    """
    from funding import config

    envelope = {key: result[key] for key in _EXTRACTION_ENVELOPE_KEYS if key in result}
    try:
        config.save_cached("news_facts", str(item["id"]), envelope)
    except Exception:
        pass


# ------------------------------------------------- what is already in Supabase

def stored_rounds(client, startup_id: str) -> tuple[list[dict], dict, dict]:
    """(rows, urls per round, evidence quotes per round) for the live rounds of one startup --
    the three arguments funding/store._match_round compares a new round against."""
    rows = storage._execute(
        client.table("funding_rounds").select("*").eq("startup_id", startup_id)
        .is_("retracted_at", "null")).data or []
    # PostgREST hands a `numeric` column back as a string or a Decimal depending on the driver, and
    # _match_round subtracts the two amounts: the stored side is floated before it meets the new one
    # (which comes from postprocess as a number already).
    for row in rows:
        amount = row.get("amount_eur_approx")
        row["amount_eur_approx"] = None if amount is None or amount == "" else float(amount)
    urls: dict[int, set] = {}
    quotes: dict[int, set] = {}
    ids = [r["id"] for r in rows]
    if ids:
        joined = storage._execute(
            client.table("funding_fact_sources")
            .select("fact_id, evidence_quote, funding_sources(url)")
            .eq("fact_type", "round").in_("fact_id", ids)).data or []
        for j in joined:
            urls.setdefault(j["fact_id"], set()).add((j.get("funding_sources") or {}).get("url"))
            quotes.setdefault(j["fact_id"], set()).add(j.get("evidence_quote"))
    return rows, urls, quotes


def match_stored(new: dict, rows: list[dict], urls: dict, quotes: dict) -> dict | None:
    """The stored round this extraction is about, or None for a round the base does not have.

    funding/store._match_round remains the strict comparison for amountful facts. Only an amountless
    watch fact may use funding.store.match_veille_pipeline's bounded, unique-date/type fallback;
    store reruns never use that fallback.
    """
    from funding.store import _match_round, match_veille_pipeline

    scored = sorted(((score, row["id"]) for row in rows
                     if (score := _match_round(new, row, urls, quotes)) is not None), reverse=True)
    if not scored:
        return match_veille_pipeline(new, rows)
    best_id = scored[0][1]
    return next(r for r in rows if r["id"] == best_id)


# ---------------------------------------------------------------- writing a fact

def _source_row_id(client, source: dict, own: str) -> int:
    """funding_sources id for one cited source, created if new.

    Looked up before being written, rather than upserted: that table is shared with the pipeline,
    and a blind upsert would overwrite a row's title or tier with this article's view of it. An
    existing row is only completed, never corrected -- the same intent as funding/store._source_id's
    `coalesce` on the date.
    """
    from funding.whitelist import family_of

    url = source.get("url") or ""
    host = source.get("host") or host_of(url)
    date = source.get("gnews_date") or source.get("article_date")
    found = storage._execute(client.table("funding_sources").select("id, article_date")
                             .eq("url", url).limit(1)).data or []
    if found:
        row_id = found[0]["id"]
        if date and not found[0].get("article_date"):
            storage._execute(client.table("funding_sources").update({"article_date": date}).eq("id", row_id))
        return row_id
    made = storage._execute(client.table("funding_sources").upsert({
        "url": url, "host": host, "family": family_of(host, own), "tier": source.get("tier"),
        "kind": source.get("kind"), "title": source.get("title"), "article_date": date,
    }, on_conflict="url")).data or []
    return made[0]["id"]


def _attach_sources(client, fact_id: int, round_: dict, own: str, reported_by: str) -> None:
    """The article (and any other source the extraction cited) under one round, with its quote."""
    from funding.store import EXTRACTOR_VERSION

    for source in round_["sources"]:
        if not (source.get("url") or "").startswith("http"):
            continue
        storage._execute(client.table("funding_fact_sources").upsert({
            "fact_type": "round", "fact_id": fact_id,
            "source_id": _source_row_id(client, source, own),
            "evidence_quote": source.get("evidence"), "amount_raw": source.get("amount_raw"),
            "date_in_source": source.get("announced_date"), "date_basis": source.get("date_source"),
            "matched_by": source.get("matched_by") or "llm",
            "extractor_version": EXTRACTOR_VERSION, "reported_by": reported_by,
        }, on_conflict="fact_type,fact_id,source_id"))


def _investor_ids(client, names: list[str]) -> dict[str, int]:
    """{name as written: investors.id} for the names that are fund names at all.

    canonical_key is funding/store's, so a watch round's "Partech Impact Fund" lands on the same
    investor row the pipeline's "Partech" did. Aliases are not written here: investor_aliases is
    part of the projection publish.py rewrites wholesale, and a row this module added would be
    dropped there without anything noticing -- the canonical key alone is what links the round to
    the firm, and that is what matters for display.
    """
    from funding.store import canonical_key

    keyed = {name: canonical_key(name, allow_short_acronym=True) for name in names}
    wanted = {key for key in keyed.values() if key}
    if not wanted:
        return {}
    found = storage._execute(client.table("investors").select("id, canonical_key")
                             .in_("canonical_key", list(wanted))).data or []
    by_key = {r["canonical_key"]: r["id"] for r in found}
    # Existing firms are read, not written: upserting would replace the display name the pipeline
    # settled on (funding/store.better_display picks "Partech" over "Partech Impact Fund") with
    # whatever spelling this one article happened to use.
    new = {key: name for name, key in keyed.items() if key and key not in by_key}
    if new:
        made = storage._execute(client.table("investors").upsert(
            [{"name": name, "canonical_key": key} for key, name in new.items()],
            on_conflict="canonical_key")).data or []
        by_key.update({r["canonical_key"]: r["id"] for r in made})
    return {name: by_key[key] for name, key in keyed.items() if key and key in by_key}


def _write_investors(client, round_id: int, round_: dict) -> None:
    from funding.store import norm_name

    names = list(dict.fromkeys(round_.get("investors") or []))
    ids = _investor_ids(client, names)
    if not ids:
        return
    leads = {norm_name(x) for x in round_.get("lead_investors") or []}
    # Lead status is additive like the investors: a later article that omits a co-lead must not demote it.
    was_lead = {r["investor_id"] for r in storage._execute(
        client.table("round_investors").select("investor_id").eq("round_id", round_id).eq("is_lead", True)).data or []}
    rows = [{"round_id": round_id, "investor_id": investor_id,
             "is_lead": norm_name(name) in leads or investor_id in was_lead}
            for name, investor_id in ids.items()]
    storage._execute(client.table("round_investors").upsert(rows, on_conflict="round_id,investor_id"))


def insert_round(client, startup_id: str, item: dict, round_: dict, own: str) -> int:
    """A round the base did not have, written as the watch's own (origin='veille')."""
    from funding.store import _precision

    from funding.rounds import source_round_label
    label = source_round_label(round_)
    made = storage._execute(client.table("funding_rounds").insert({
        "startup_id": startup_id, "round_type": round_["round_type"], "round_label_in_source": label,
        "amount": round_["amount"], "currency": round_["currency"],
        "amount_eur_approx": round_["amount_eur_approx"], "amount_raw": round_["amount_raw"],
        "amount_variants": round_.get("amount_variants") or [],
        "possible_duplicate_of": [], "label_conflict_with": [],
        "investor_gaps": round_.get("investor_gaps") or [],
        "announced_date": round_["announced_date"], "date_precision": _precision(round_["announced_date"]),
        "date_source": round_["date_source"], "confidence": round_["confidence"],
        "n_families": round_["n_families"], "split_from": round_.get("split_from"),
        "origin": "veille", "source_news_item_id": item["id"],
    })).data
    round_id = made[0]["id"]
    _attach_sources(client, round_id, round_, own, startup_id)
    _write_investors(client, round_id, round_)
    return round_id


def _validate_round_annotation_refs(rounds: list[dict]) -> None:
    """Reject annotations that cannot be resolved before the first write."""
    refs = {r.get("ref") for r in rounds if r.get("ref")}
    missing = set()
    for round_ in rounds:
        missing.update(d.get("ref") for d in round_.get("possible_duplicate_of") or []
                       if d.get("ref") not in refs)
        missing.update(ref for ref in round_.get("label_conflict_with") or [] if ref not in refs)
    if missing:
        raise ValueError("unresolved funding round annotation reference(s): " + ", ".join(sorted(missing)))


def _persist_round_annotations(client, round_id: int, round_: dict, ref_to_id: dict[str, int]) -> None:
    """Store postprocess R-refs as the actual Supabase row ids."""
    duplicate_flags = []
    for flag in round_.get("possible_duplicate_of") or []:
        mapped = {key: value for key, value in flag.items() if key != "ref"}
        mapped["round_id"] = ref_to_id[flag["ref"]]
        duplicate_flags.append(mapped)
    labels = [ref_to_id[ref] for ref in round_.get("label_conflict_with") or []]
    storage._execute(client.table("funding_rounds").update({
        "possible_duplicate_of": duplicate_flags,
        "label_conflict_with": labels,
        "investor_gaps": round_.get("investor_gaps") or [],
    }).eq("id", round_id))


def enrich_round(client, stored: dict, item: dict, round_: dict, own: str, startup_id: str) -> None:
    """A round the base already has: attach this article to it, and fill in what was missing.

    Amount, date and stage already stored are not re-decided by this article.
    A matched event may gain an attested extension qualifier. The new citation is
    attached first; confidence and family count are then recomputed from all persisted citations
    with the pipeline's own rule. Investors remain additive.

    On a pipeline row, the source and the investors added here live until the next publish of that
    startup deletes and re-inserts it. That is accepted rather than worked around: the FACT is
    already in the base, which is what the page shows, and the pipeline will find this article in
    its own sweep.
    """
    from funding.store import _precision
    from funding.postprocess import confidence, source_families

    # No amount here, deliberately: _match_round only calls two rounds the same when their money
    # agrees within 15% (and refuses the match outright when one side has an amount and the other does
    # not), so a matched round never lacks an amount this article could supply. A branch for it would
    # be unreachable code pretending to be a rule.
    patch = {}
    if round_["announced_date"] and not stored.get("announced_date"):
        patch |= {"announced_date": round_["announced_date"], "date_source": round_["date_source"],
                  "date_precision": _precision(round_["announced_date"])}
    from funding.rounds import is_extension, source_round_label
    label = source_round_label(round_)
    if label and (not stored.get("round_label_in_source")
                  or (round_["round_type"] == stored["round_type"] and is_extension(round_)
                      and not is_extension(stored))):
        patch["round_label_in_source"] = label
    if stored["round_type"] == "undisclosed" and round_["round_type"] != "undisclosed":
        patch["round_type"] = round_["round_type"]
    _attach_sources(client, stored["id"], round_, own, startup_id)
    citations = storage._execute(
        client.table("funding_fact_sources")
        .select("funding_sources(family,tier,kind)")
        .eq("fact_type", "round").eq("fact_id", stored["id"])).data or []
    fams = source_families(j["funding_sources"] for j in citations if j.get("funding_sources"))
    level = confidence(fams, _ambiguous_name(client, startup_id))
    if level != stored.get("confidence"):
        patch["confidence"] = level
    if len(fams) != stored.get("n_families"):
        patch["n_families"] = len(fams)
    if patch:
        storage._execute(client.table("funding_rounds").update(patch).eq("id", stored["id"]))
    _write_investors(client, stored["id"], round_)


def apply_rounds(client, startup_id: str, item: dict, rounds: list[dict], own: str) -> dict:
    """Write one article's rounds. -> {"inserted": [ids], "enriched": [ids]}."""
    from funding.rounds import source_round_label
    _validate_round_annotation_refs(rounds)
    rows, urls, quotes = stored_rounds(client, startup_id)
    out = {"inserted": [], "enriched": []}
    ref_to_id = {}
    for round_ in rounds:
        stored = match_stored(round_, rows, urls, quotes)
        if stored is None:
            round_id = insert_round(client, startup_id, item, round_, own)
            out["inserted"].append(round_id)
            if round_.get("ref"):
                ref_to_id[round_["ref"]] = round_id
            # Visible to this article's remaining rounds: an article that recaps a company's history
            # can state the same round twice, and the second mention must land on the row the first
            # one just created rather than beside it.
            rows.append({"id": round_id, "retracted_at": None, "round_type": round_["round_type"],
                         "amount_eur_approx": round_["amount_eur_approx"],
                         "announced_date": round_["announced_date"],
                         "round_label_in_source": source_round_label(round_)})
        else:
            enrich_round(client, stored, item, round_, own, startup_id)
            out["enriched"].append(stored["id"])
            if round_.get("ref"):
                ref_to_id[round_["ref"]] = stored["id"]
    for round_ in rounds:
        if not round_.get("ref") or not any(round_.get(key) for key in
                                            ("possible_duplicate_of", "label_conflict_with", "investor_gaps")):
            continue
        _persist_round_annotations(client, ref_to_id[round_["ref"]], round_, ref_to_id)
    return out


# ----------------------------------------------------------------- the queue

def _ambiguous_name(client, startup_id: str) -> bool:
    """What the pipeline measured about this name, or False when it never looked at this startup."""
    rows = storage._execute(client.table("funding_checks").select("ambiguous_name")
                            .eq("startup_id", startup_id).limit(1)).data or []
    return bool(rows and rows[0].get("ambiguous_name"))


def process_item(client, item: dict, llm, today=None, pages=None) -> dict:
    """Extract one article and write what it says. -> a report dict; never raises on a fetch or a
    model failure, which are recorded on the article and leave the base untouched.

    `pages` is the pass's relay_reader.PageReader (None: one is opened for this article). A relay link
    (FinSMEs) is read by its browser, and the rounds are sourced to the publisher's URL it resolved to.

    What a failed read does to the row:
      * the PASS could not read it (relay_reader.PASS_LEVEL_FAILURES: the browser time of the pass ran out, or
        no Chromium) -- the row is left 'pending', untouched, and the next pass reads it, the same way a
        BudgetExceeded leaves the rest of the queue;
      * the ARTICLE could not be read (a 403, a relay Google would not resolve, an unsafe redirect, no text)
        -- 'error' with the reason in facts_error. A transient one (storage.FACTS_RETRY_ERRORS) is read again by a
        later pass after a backoff, at most len(FACTS_RETRY_BACKOFF_H) times, counted as ' [retry N]' in
        facts_error; the rest only by hand (`--item ID`).
    """
    from funding import catchup

    row = catchup.compspro_row(item["startup_id"])
    if row is None:
        storage.set_news_item_facts_state(item["id"], "error", "startup no longer in compspro")
        return {"item": item["id"], "error": "startup_gone"}
    article = fetch_article(item["url"], pages=pages)
    if relay_reader.is_pass_level_failure(article["status"]):
        return {"item": item["id"], "name": row["name"], "deferred": str(article["status"])}
    if not article["text"]:
        retry = f" [retry {storage.facts_retries(item['facts_error']) + 1}]" if item.get("facts_error") else ""
        storage.set_news_item_facts_state(item["id"], "error", f"fetch: {article['status']}{retry}")
        return {"item": item["id"], "name": row["name"], "error": f"fetch_{article['status']}"}

    result = extract_rounds(row, item, article, llm, _ambiguous_name(client, item["startup_id"]), today)
    if result.get("error"):
        if result["error"] == "dry_run":
            return {"item": item["id"], "name": row["name"], "dry_run": True}
        storage.set_news_item_facts_state(item["id"], "error", f"extract: {result['error']}")
        return {"item": item["id"], "name": row["name"], "error": result["error"]}

    _persist_extraction_envelope(item, result)
    rounds = cap_recap_confidence(result["funding_rounds"], item["published_at"])
    if not rounds:
        # The commonest outcome after a false link: the model's own entity check, or the "this is a
        # partnership / a rumour / another company's round" guards, rejected what the classifier
        # read as a round. Recorded, not retried.
        storage.set_news_item_facts_state(item["id"], "no_round")
        return {"item": item["id"], "name": row["name"], "rounds": 0, "drops": result.get("drops", {})}

    own = (row.get("domain") or "").split("/")[0].replace("www.", "")
    written = apply_rounds(client, item["startup_id"], item, rounds, own)
    storage.set_news_item_facts_state(item["id"], "extracted")
    return {"item": item["id"], "name": row["name"], "rounds": len(rounds), **written,
            "confidence": [r["confidence"] for r in rounds]}


def process_pending(limit: int = DEFAULT_LIMIT, dry_run: bool = False, items: list[dict] | None = None,
                    today=None, pages=None) -> dict:
    """Drain the extraction queue. -> totals, including what it spent.

    One Budget for the whole pass, sized per article: a backlog cannot turn into one large bill,
    and BudgetExceeded stops the pass rather than failing an article (the untouched rows stay
    'pending' and the next pass takes them). An article the pass's browser could not get to (its time
    cap, no Chromium) is left 'pending' the same way and counted under "deferred".

    `pages` (a relay_reader.PageReader) is injected by the tests; by default the pass opens its own.
    """
    from funding.extract import LLM, Budget, BudgetExceeded

    if items is None:
        # New articles first; transient read failures fill what is left of the pass (a Google News relay that did
        # not resolve once usually does later, and nothing else re-reads an 'error' row).
        items = storage.list_news_items_awaiting_facts(limit)
        items += storage.list_news_items_facts_retries(limit - len(items))
    totals = {"seen": len(items), "extracted": 0, "no_round": 0, "errors": 0, "deferred": 0,
              "inserted": 0, "enriched": 0, "cost_usd": 0.0, "reports": []}
    if not items:
        return totals
    client = storage._client()
    budget = Budget(max_cost() * len(items))
    # Never the repo's cache/ dir: production's filesystem may be read-only, and the usage log is
    # instrumentation. The call is also logged to api_call_log below, which is where this app's
    # spend is actually tracked.
    llm = LLM(budget, dry_run=dry_run, usage_log=os.path.join(tempfile.gettempdir(), "news_facts_usage.jsonl"))
    # One reader for the pass: plain HTTP for the media that answer it, and at most one headless Chromium --
    # launched on the first relay link (FinSMEs) or Cloudflare challenge, closed on the way out whatever happens.
    own_pages = pages is None
    pages = pages if pages is not None else page_reader()
    try:
        for item in items:
            try:
                report = process_item(client, item, llm, today=today, pages=pages)
            except BudgetExceeded as e:
                totals["stopped"] = str(e)
                break
            except Exception as e:
                # One article's failure must not cost the rest of the pass, same rule as the watch's
                # per-source guard. The row keeps whatever state it had, so a bug that breaks every
                # article leaves a queue to retry rather than a silently emptied one.
                print(f"[news_facts] item {item['id']} failed: {type(e).__name__}: {e}")
                totals["errors"] += 1
                continue
            _tally(totals, report)
    finally:
        if own_pages:
            pages.close()
    totals["cost_usd"] = round(budget.spent, 6)
    totals["calls"] = budget.calls
    if dry_run:
        totals["would_cost_usd"] = round(sum(est for _, _, est in llm.skipped), 6)
    elif budget.calls:
        storage.log_api_call("news_facts_extract", "mistral-small-latest",
                             budget.tokens_in, budget.tokens_out, item_count=budget.calls)
    return totals


def _tally(totals: dict, report: dict) -> None:
    """One article's report into the pass totals."""
    totals["reports"].append(report)
    if report.get("deferred"):
        totals["deferred"] += 1
    elif report.get("error"):
        totals["errors"] += 1
    elif report.get("dry_run"):
        pass
    elif report.get("rounds"):
        totals["extracted"] += 1
        totals["inserted"] += len(report.get("inserted") or [])
        totals["enriched"] += len(report.get("enriched") or [])
    else:
        totals["no_round"] += 1


# ------------------------------------------------------------------------- CLI

def _main() -> None:
    parser = argparse.ArgumentParser(
        description="Extract the watch's linked funding articles into funding rounds.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--run", action="store_true", help="Drain the queue.")
    group.add_argument("--queue", action="store_true", help="Show what is waiting, without extracting.")
    group.add_argument("--item", type=int, metavar="ID",
                       help="Extract one news_items row, queued or not (re-extraction included).")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help=f"Articles per pass (default {DEFAULT_LIMIT}).")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and build the prompt, call nothing, price it.")
    args = parser.parse_args()

    if args.queue:
        rows = storage.list_news_items_awaiting_facts(args.limit)
        if not rows:
            print("Rien en attente.")
            return
        for row in rows:
            print(f"#{row['id']:>5}  {(row['source_name'] or '?')[:12]:12}  {row['published_at'][:10]}  {row['title'][:80]}")
        print(f"\n{len(rows)} article(s) en attente.")
        return

    if args.item:
        items = storage.get_news_item_for_facts(args.item)
        if items is None:
            raise SystemExit(f"news_items #{args.item} n'est pas un article de levée lié à une startup.")
        items = [items]
    else:
        items = None

    totals = process_pending(args.limit, dry_run=args.dry_run, items=items)
    for report in totals["reports"]:
        if report.get("deferred"):
            print(f"  #{report['item']:>5}  {report.get('name', '?')[:20]:20}  reporté: {report['deferred']}")
        elif report.get("error"):
            print(f"  #{report['item']:>5}  {report.get('name', '?')[:20]:20}  échec: {report['error']}")
        elif report.get("dry_run"):
            print(f"  #{report['item']:>5}  {report['name'][:20]:20}  (dry-run)")
        elif report.get("rounds"):
            print(f"  #{report['item']:>5}  {report['name'][:20]:20}  {report['rounds']} round(s) "
                  f"[{', '.join(report['confidence'])}]  "
                  f"{len(report['inserted'])} ajouté(s), {len(report['enriched'])} enrichi(s)")
        else:
            print(f"  #{report['item']:>5}  {report['name'][:20]:20}  aucun round retenu")
    print(f"\n{totals['seen']} article(s) vus, {totals['extracted']} extraits "
          f"({totals['inserted']} rounds ajoutés, {totals['enriched']} enrichis), "
          f"{totals['no_round']} sans round, {totals['errors']} en échec, "
          f"{totals['deferred']} reporté(s) au prochain passage.")
    if totals.get("would_cost_usd") is not None and args.dry_run:
        print(f"Coût estimé: ${totals['would_cost_usd']:.4f} pour {totals['seen']} article(s).")
    else:
        print(f"Coût: ${totals['cost_usd']:.4f} en {totals.get('calls', 0)} appel(s).")
    if totals.get("stopped"):
        print(f"Arrêté: {totals['stopped']}")


if __name__ == "__main__":
    _main()
