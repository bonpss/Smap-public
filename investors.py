"""Manual investor enrichment (Julien, 2026-10-10): the logic behind the investor-pages feature.

Julien picks (or creates) an investor from the existing `investors` table -- populated since the paused
funding pipeline (funding/store.py, 7173 firms, name-only) -- and pastes a website. On submit the app
scrapes that URL for a LinkedIn link and a favicon ONLY, reusing the same building blocks the startup
ingestion pipeline uses for those two fields: main.scrape()/_linkedin_url_from_html and favicon_tone.py,
and uploads the favicon through main.fetch_and_save_favicon (R2 in production, the same helper
compspro's logos go through). This module never imports extractor.extract() and never calls Mistral or
Jev -- that is the paused, separately-costed pipeline, and zero LLM cost here is a hard requirement.

Identity rule: the SAME canonical_key() the funding pipeline already uses (funding/store.py) decides
whether a hand-typed name is an existing firm or a new one, so "Sequoia" lands on the row with its 169
existing round links instead of creating a duplicate.
"""
import asyncio
import re
import time
import unicodedata
from datetime import datetime, timezone

import logging

import favicon_tone
import investor_links
import investor_logo
import net_security
from funding.store import canonical_key
from storage import is_admitted, is_missing_column, normalize_domain, select_all

from funding.news_filter import FETCH_FACTOR, is_path_title
from funding.rejections import is_rejected, rejected_pairs

_SLUG_STRIP = re.compile(r"[^a-z0-9]+")


def slugify_name(name: str) -> str:
    """'Sequoia Capital' -> 'sequoia-capital'. Ascii-folded, kebab-case, never empty/blank."""
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = _SLUG_STRIP.sub("-", s).strip("-")
    return s or "investisseur"


def _like_literal(text: str) -> str:
    """`text` as a literal inside an ILIKE pattern (api.py's own helper, duplicated here rather than
    imported: investors.py is a plain top-level module like storage.py/main.py, web/routes/api.py sits a
    layer above it)."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def unique_slug(db, name: str, exclude_id=None) -> str:
    """slugify_name(name), suffixed -2, -3, ... until no OTHER investor row already has it."""
    base = slugify_name(name)
    candidate = base
    n = 2
    while True:
        rows = db.table("investors").select("id").eq("slug", candidate).limit(2).execute().data or []
        if all(r["id"] == exclude_id for r in rows):
            return candidate
        candidate = f"{base}-{n}"
        n += 1


_KEY_CHUNK = 200   # canonical_keys per in_() filter: keeps the request URL far under PostgREST's limits
_POSTGREST_PAGE_SIZE = 1000

# Deliberately explicit: observations are wired one fund at a time, never by fuzzy name matching.
_INVESTOR_PORTFOLIO_FUND_KEYS = {
    "sofinnova-partners": "sofinnova-partners",
}


_INVESTOR_PORTFOLIO_SOURCE_FUND_KEYS = {"array-ventures": "array-ventures", "alstin-capital": "alstin-capital"}

_log = logging.getLogger(__name__)


def _accepted_exit_observations(db, investor_slug: str | None) -> list[dict]:
    """Accepted fund-declared exits (migrations 072/074) for the explicitly mapped investor page."""
    fund_key = _INVESTOR_PORTFOLIO_SOURCE_FUND_KEYS.get(investor_slug or "")
    if not fund_key:
        return []
    try:
        return select_all(
            lambda: db.table("portfolio_exit_observations")
            .select("observation_key, company_name, acquirer_name, startup_id")
            .eq("fund_key", fund_key)
            .eq("review_status", "accepted"),
            ("observation_key",),
            page_size=_POSTGREST_PAGE_SIZE,
        )
    except Exception as exc:
        # Only a not-yet-applied migration degrades to acquisitions-only exits; any other error surfaces.
        if not (is_missing_column(exc, "startup_id") or is_missing_column(exc, "portfolio_exit_observations")):
            raise
        _log.warning("portfolio_exit_observations unavailable, showing acquisition exits only: %s", exc)
        return []


def _accepted_observation_startup_ids(db, investor_slug: str | None) -> set[str]:
    """Return admitted-source candidates for the explicitly mapped investor, not observation diagnostics."""
    if not investor_slug:
        return set()
    fund_key = _INVESTOR_PORTFOLIO_SOURCE_FUND_KEYS.get(investor_slug)
    if not fund_key:
        return set()
    rows = select_all(
        lambda: db.table("portfolio_observations")
        .select("startup_key")
        .eq("fund_key", fund_key)
        .eq("presence_status", "observed")
        .eq("review_status", "accepted"),
        ("observation_key",),
        page_size=_POSTGREST_PAGE_SIZE,
    )
    return {
        key.removeprefix("compspro:")
        for row in rows
        if (key := str(row.get("startup_key") or "")).startswith("compspro:")
        and key.removeprefix("compspro:")
    }


def get_portfolio_observation_counts(db, investor_slug: str) -> dict | None:
    """Return admin-only observation totals for a mapped investor page."""
    fund_key = _INVESTOR_PORTFOLIO_FUND_KEYS.get(investor_slug)
    if not fund_key:
        return None
    rows = select_all(
        lambda: db.table("portfolio_observations")
        .select("startup_key")
        .eq("fund_key", fund_key),
        ("observation_key",),
        page_size=_POSTGREST_PAGE_SIZE,
    )
    return {
        "observed_count": len(rows),
        "linked_count": sum(1 for row in rows if str(row.get("startup_key") or "").startswith("compspro:")),
    }


def active_investor_exclusions(db) -> dict[str, dict]:
    """Return active owner decisions keyed by canonical_key.

    The migration also exposes a stable RPC for callers that want it; the table
    read keeps old local fakes and pre-migration environments diagnosable while
    service_role remains the only database access path.
    """
    try:
        rows = db.table("investor_exclusions").select("canonical_key, display_name, reason, created_at, revoked_at").execute().data or []
    except Exception:
        # Keep the application readable while migration 054 is being rolled out.
        return {}
    return {r["canonical_key"]: r for r in rows if r.get("canonical_key") and not r.get("revoked_at")}


def exclusion_for_row(db, row: dict) -> dict | None:
    exclusions = active_investor_exclusions(db)
    key = row.get("canonical_key")
    if not key:
        return None
    try:
        links = investor_links.load_links(db)
    except Exception:
        links = {}
    effective = _enrichment_key(key, links)
    return exclusions.get(key) or exclusions.get(effective)


def rows_by_keys(db, keys, columns: str = "*") -> dict:
    """-> {canonical_key: row} for every existing investor among `keys` (chunked in_() reads)."""
    keys = sorted({k for k in keys if k})
    out: dict = {}
    for i in range(0, len(keys), _KEY_CHUNK):
        chunk = keys[i:i + _KEY_CHUNK]
        for r in db.table("investors").select(columns).in_("canonical_key", chunk).execute().data or []:
            out[r["canonical_key"]] = r
    return out


def resolve_row(db, row: dict, links: dict | None = None) -> dict:
    """The row a 'same' child is folded into (investor_links.py), or `row` itself -- also when the root's row is
    missing (a publish dropped it): better the child than nothing."""
    links = investor_links.load_links(db) if links is None else links
    key = row.get("canonical_key")
    root_key = investor_links.resolve_root(key, links) if key else key
    if not key or root_key == key:
        return row
    return rows_by_keys(db, [root_key]).get(root_key) or row


def _enrichment_key(key: str, links: dict) -> str:
    """Return the canonical fiche whose enrichment applies to ``key``.

    ``same`` aliases resolve through the root; a subfund (and aliases folded into
    it) resolves to its parent for the admin enrichment picker.  This is kept
    explicit because merely checking the candidate row's ``enriched_at`` would
    offer an already-covered alias again.
    """
    if not key:
        return key
    root = investor_links.resolve_root(key, links)
    root_link = links.get(root)
    if root_link and root_link.get("relation") == "subfund":
        return investor_links.parent_of(root, links) or root
    return root


def _hide_enriched_admin_rows(db, rows: list[dict]) -> list[dict]:
    """Hide enriched canonical fiches and their linked aliases from form search."""
    links = investor_links.load_links(db)
    keys = {r.get("canonical_key") for r in rows if r.get("canonical_key")}
    effective = {_enrichment_key(key, links) for key in keys}
    canonical = rows_by_keys(db, effective, "canonical_key, enriched_at") if effective else {}
    return [
        r for r in rows
        if not r.get("enriched_at")
        and not canonical.get(_enrichment_key(r.get("canonical_key"), links), {}).get("enriched_at")
    ]


def search_investors_admin(db, q: str, limit: int = 20, scope: str = "duplicates") -> list[dict]:
    """Every investor row (enriched or not) whose name matches `q` -- for Julien's admin picker, where
    seeing the raw rows (including a name-only one with existing round links) is the point: picking the
    existing canonical row is exactly what avoids creating a duplicate.

    `n_rounds` rides along (Julien, 2026-10-10): canonical_key() sometimes keeps near-duplicates apart
    on purpose or by heuristic miss (e.g. "Auriga Cyber Ventures" / "Auriga Cyber Ventures II" are
    genuinely different fund vehicles, but a bare "Auriga" mention that never got merged is just noise) --
    the round count is the fastest way for a human to tell which row is the real firm to attach a website
    to, without changing the dedup algorithm itself.
    """
    q = (q or "").strip()
    if len(q) < 2:
        return []
    pattern = "%" + _like_literal(q) + "%"
    rows = (
        db.table("investors")
        .select("id, name, canonical_key, type, website, slug, enriched_at, favicon_url, favicon_bg")
        .ilike("name", pattern)
        # Form search hides rows already covered by an enriched canonical fiche;
        # fetch a bounded surplus so enriched matches do not starve the results.
        .limit(limit * 5 if scope == "form" else limit)
        .execute()
        .data
        or []
    )
    if scope not in {"form", "duplicates"}:
        raise ValueError("Scope de recherche investisseur inconnu.")
    exclusions = active_investor_exclusions(db)
    links = investor_links.load_links(db)
    for row in rows:
        key = row.get("canonical_key")
        effective = _enrichment_key(key, links) if key else key
        row["excluded"] = bool(key and (key in exclusions or effective in exclusions))
        if row["excluded"]:
            row["exclusion"] = exclusions.get(key) or exclusions.get(effective)
    if scope == "form":
        rows = [r for r in rows if not r["excluded"]]
        rows = _hide_enriched_admin_rows(db, rows)
    rows = rows[:limit]
    if rows:
        ids = [r["id"] for r in rows]
        links = db.table("round_investors").select("investor_id").in_("investor_id", ids).execute().data or []
        counts: dict = {}
        for link in links:
            counts[link["investor_id"]] = counts.get(link["investor_id"], 0) + 1
        for r in rows:
            r["n_rounds"] = counts.get(r["id"], 0)
        rows.sort(key=lambda r: r["n_rounds"], reverse=True)
        _attach_link_state(db, rows)
    return rows


def _attach_link_state(db, rows: list[dict]) -> None:
    """Each picker row gets `link` (investor_links.py) when the owner already decided it: {"relation": "same",
    "parent_key", "parent_name"} reads "-> fusionné dans X", "subfund" reads "sous-fonds de X" -- so he never
    enriches the alias instead of the firm, and sees at once what is already merged."""
    links = investor_links.load_links(db)
    if not links:
        return
    targets = {}
    for r in rows:
        link = links.get(r.get("canonical_key"))
        if not link:
            continue
        key = r["canonical_key"]
        parent = (investor_links.resolve_root(key, links) if link["relation"] == "same"
                  else investor_links.parent_of(key, links))
        targets[key] = (link["relation"], parent)
    if not targets:
        return
    parent_rows = rows_by_keys(db, [p for _rel, p in targets.values()], "canonical_key, name, type")
    names = {k: row.get("name") for k, row in parent_rows.items()}
    types = {k: row.get("type") for k, row in parent_rows.items()}
    for r in rows:
        if r.get("canonical_key") in targets:
            relation, parent = targets[r["canonical_key"]]
            r["link"] = {"relation": relation, "parent_key": parent, "parent_name": names.get(parent) or parent,
                          **({"parent_type": types[parent]} if types.get(parent) else {})}


def search_investors_public(db, q: str, limit: int = 10) -> list[dict]:
    """Investors to surface from the main /api/search: ONLY a row Julien enriched by hand (enriched_at
    set, i.e. he gave it a website). Being linked to >=1 funding round used to be enough on its own too,
    but Julien (2026-10-10) wants nothing in search until he's actually given it a site -- a round link
    alone still means "mentioned in a news item", not "a page worth landing on".
    """
    matches = search_investors_admin(db, q, limit=limit * 3)
    links = investor_links.load_links(db)
    if not links:
        return [m for m in matches if m.get("enriched_at")][:limit]
    return _public_with_links(db, matches, links)[:limit]


def _public_with_links(db, matches: list[dict], links: dict) -> list[dict]:
    """investor_links.py applied to the public search: a 'same' child never shows as itself -- a match on its
    name ("a16z") returns the firm it is folded into ("Andreessen Horowitz"), once. Subfunds keep their own rows.

    Which row qualifies stays "enriched by hand" (enriched_at): the root when it is enriched; otherwise an enriched
    'same' child of it (the one that matched, else any), shown under the ROOT's name with that child's
    slug/favicon -- its /investor/{slug} renders the root's data anyway (get_page_investor), so the firm is
    findable as soon as one of its spellings has been enriched."""
    root_of = {m["canonical_key"]: investor_links.resolve_root(m["canonical_key"], links)
               for m in matches if m.get("canonical_key")}
    by_key = {m["canonical_key"]: m for m in matches if m.get("canonical_key")}
    missing = [k for k in set(root_of.values()) if k not in by_key]
    if missing:
        cols = "id, name, canonical_key, type, website, slug, enriched_at, favicon_url, favicon_bg"
        by_key.update(rows_by_keys(db, missing, cols))
    # roots that are not enriched themselves: look for an enriched alias among their 'same' children
    alias_keys = {}
    for root_key in set(root_of.values()):
        root = by_key.get(root_key)
        if root is not None and not root.get("enriched_at"):
            alias_keys[root_key] = investor_links.children_of(root_key, links)["same"]
    extra = [k for ks in alias_keys.values() for k in ks if k not in by_key]
    if extra:
        cols = "id, name, canonical_key, type, website, slug, enriched_at, favicon_url, favicon_bg"
        by_key.update(rows_by_keys(db, extra, cols))

    out, seen = [], set()
    for m in matches:
        key = m.get("canonical_key")
        root_key = root_of.get(key, key)
        if root_key in seen:
            continue
        root = by_key.get(root_key) or m
        shown = root if root.get("enriched_at") else None
        if shown is None:
            candidates = [m] + [by_key[k] for k in alias_keys.get(root_key, []) if k in by_key]
            shown = next((c for c in candidates if c.get("enriched_at")
                          and investor_links.resolve_root(c.get("canonical_key"), links) == root_key), None)
        if shown is None:
            continue
        seen.add(root_key)
        entry = dict(shown)
        entry["name"] = root.get("name") or shown.get("name")
        out.append(entry)
    return out


class CanonicalInvestorCollision(ValueError):
    """A hand-entered site conflicts with an enriched investor sharing its normalized name."""

    def __init__(self, existing: dict):
        self.existing = existing
        super().__init__(
            f"Le nom canonique correspond déjà à {existing.get('name') or 'une autre fiche'} "
            f"({existing.get('website') or 'site inconnu'})."
        )


def _distinct_key(db, name: str, website: str) -> str:
    """Stable full-name key for an owner-confirmed homonym, with a domain fallback on collision."""
    base = re.sub(r"[^a-z0-9]", "", slugify_name(name))
    domain = normalize_domain(website)
    candidates = [base, f"{base}-{re.sub(r'[^a-z0-9]', '', domain)}"] if base else []
    for candidate in candidates:
        if not candidate:
            continue
        rows = db.table("investors").select("id, website").eq("canonical_key", candidate).limit(2).execute().data or []
        if not rows:
            return candidate
        if domain and any(normalize_domain(row.get("website") or "") == domain for row in rows):
            return candidate
    suffix = 2
    while True:
        candidate = f"{base or 'manual-investor'}-{suffix}"
        if not (db.table("investors").select("id").eq("canonical_key", candidate).limit(1).execute().data or []):
            return candidate
        suffix += 1


def find_or_create_investor(
    db, name: str | None, investor_id: int | None = None, type: str | None = None,
    website: str | None = None, canonical_collision_confirmed: bool = False,
) -> dict:
    """Match an existing investor, or create one.

    A website from a hand-entered fund is a disambiguating signal only when its
    canonical-name row already has a different enriched domain. The owner must
    explicitly confirm that it is a separate firm; otherwise the old row is
    protected from an accidental website overwrite.
    """
    if investor_id is not None:
        rows = db.table("investors").select("*").eq("id", investor_id).limit(1).execute().data or []
        if not rows:
            raise ValueError("Investisseur introuvable.")
        return resolve_row(db, rows[0])
    name = (name or "").strip()
    if not name:
        raise ValueError("Nom manquant.")
    key = canonical_key(name)
    if key:
        existing = db.table("investors").select("*").eq("canonical_key", key).limit(1).execute().data or []
        if existing:
            row = existing[0]
            old_domain = normalize_domain(row.get("website") or "")
            new_domain = normalize_domain(website or "")
            if old_domain and new_domain and old_domain != new_domain:
                if not canonical_collision_confirmed:
                    raise CanonicalInvestorCollision(row)
                key = _distinct_key(db, name, website or "")
                same = db.table("investors").select("*").eq("canonical_key", key).limit(1).execute().data or []
                if same:
                    return resolve_row(db, same[0])
            else:
                return resolve_row(db, row)
    else:
        # canonical_key() refuses junk-shaped names ("20+ unicorn founders"); a name Julien typed by
        # hand into the admin form is a real investor regardless, it just needs *some* unique key for
        # the column's own constraint -- namespaced so it can never collide with a real canonical_key.
        key = f"manual-{slugify_name(name)}"
    row = {"name": name, "canonical_key": key, "created_at": datetime.now(timezone.utc).isoformat()}
    if website:
        row["website"] = website
    if type:
        row["type"] = type
    inserted = db.table("investors").insert(row).execute().data
    if not inserted:
        raise RuntimeError("Création de l'investisseur impossible.")
    return inserted[0]


def find_duplicate_website_domain(
    db, website: str, investor_id: int | None = None, name: str | None = None
) -> dict | None:
    """Find another investor fiche whose website has the same normalized domain.

    This is deliberately an advisory check, not a merge or identity rule: the
    same site can legitimately represent multiple vehicles.  ``investor_id``
    (or the existing canonical row for ``name``) identifies the current fiche;
    its canonical root and every ``same`` row resolving to that root are
    excluded so re-enriching either side with its own www/bare-host variant is
    not reported as a duplicate.
    """
    domain = normalize_domain(website or "")
    if not domain:
        return None

    current_id = investor_id
    current_key = None
    if name:
        current_key = canonical_key(name.strip()) or None

    links = investor_links.load_links(db)
    from storage import select_all
    rows = select_all(
        lambda: db.table("investors").select("id, name, canonical_key, website, slug"),
        ("id",),
        page_size=_POSTGREST_PAGE_SIZE,
    )
    if current_id is not None:
        current_row = next((row for row in rows if row.get("id") == current_id), None)
        current_key = (current_row or {}).get("canonical_key") or current_key
    current_root = investor_links.resolve_root(current_key, links) if current_key else None

    matches = [
        {"id": row.get("id"), "name": row.get("name"), "website": row.get("website"), "slug": row.get("slug"),
         "canonical_key": row.get("canonical_key")}
        for row in rows
        if row.get("id") != current_id
        and (
            not current_root
            or investor_links.resolve_root(row.get("canonical_key"), links) != current_root
        )
        and row.get("website")
        and normalize_domain(row["website"]) == domain
    ]
    # A fiche already merged into another match is the same choice twice.
    keys = {m["canonical_key"] for m in matches}
    matches = [m for m in matches
               if (root := investor_links.resolve_root(m["canonical_key"], links)) == m["canonical_key"] or root not in keys]
    if not matches:
        return None
    return {"domain": domain, "investors": matches}


async def enrich_investor(db, investor: dict, website: str, user_id: int | None, type: str | None = None) -> dict:
    """Scrape `website` for LinkedIn + favicon ONLY and store them on the investor row, with a unique
    slug and enriched_at=now. Never calls extractor.extract() / Mistral / Jev (migration 042's comment):
    zero LLM cost here, by design. If `type` is given it is written alongside the enrichment fields."""
    import main as main_module  # lazy: main.py pulls in playwright/boto3 -- no reason to pay that import
    # cost for callers of this module that only ever search (web/routes/api.py's /api/search).

    website = (website or "").strip()
    if not website:
        raise ValueError("URL manquante.")
    # A 'same' child (investor_links.py) is enriched AS its root: "a16z" picked by hand enriches Andreessen
    # Horowitz, whose page the alias redirects to anyway.
    investor = resolve_row(db, investor)
    if not website.startswith(("http://", "https://")):
        website = "https://" + website
    net_security.validate_outbound_url(website)  # UnsafeURLError is a ValueError -> 400 in the route, before any scrape

    domain = normalize_domain(website)
    try:
        _markdown, _logo_candidates, linkedin_url = await main_module.scrape(website)
    except (main_module.ScrapeBlocked, main_module.ScrapeEmpty):
        # A blocked investor site should not prevent saving the URL and the fields
        # that do not depend on page content. Keep the favicon chain independent.
        linkedin_url = None
    except Exception as error:
        if "ERR_HTTP2_PROTOCOL_ERROR" not in str(error):
            raise
        # Chromium's HTTP/2 stream failure is best-effort here; the URL and independent favicon can still be saved.
        print(f"[investors] site scrape unavailable for {domain}: {error.__class__.__name__}: {error}", flush=True)
        linkedin_url = None
    favicon_url = main_module.fetch_and_save_favicon(domain, website) if domain else None
    favicon_bg = favicon_tone.background_for_url(favicon_url) if favicon_url else None
    slug = unique_slug(db, investor["name"], exclude_id=investor.get("id"))

    updates = {
        "website": website,
        "slug": slug,
        "enriched_at": datetime.now(timezone.utc).isoformat(),
        "added_by_user_id": user_id,
    }
    if type:
        updates["type"] = type
    if linkedin_url:
        updates["linkedin_url"] = linkedin_url
    if favicon_url:
        updates["favicon_url"] = favicon_url
    if favicon_bg:
        updates["favicon_bg"] = favicon_bg
    if not investor.get("logo_url"):  # a logo uploaded by hand is never replaced
        try:
            logo = await asyncio.to_thread(investor_logo.detect, website, investor["name"])
            if logo:
                updates["logo_url"] = await asyncio.to_thread(save_logo_file, slug, logo["content"], logo["ext"])
                updates["logo_bg"] = logo["bg"]
        except Exception as e:  # best effort: a logo never blocks the enrichment
            print(f"[investors] logo for {domain} unavailable: {type(e).__name__}: {e}", flush=True)

    updated = db.table("investors").update(updates).eq("id", investor["id"]).execute().data
    if not updated:
        # The update matched zero rows (stale id after a merge, RLS, a row deleted from under us...).
        # Silently falling back to `investor` patched in-memory with `updates` used to make the API return
        # a row that LOOKED enriched -- the admin form showed "Enregistré" and the website Julien just
        # typed, while nothing was actually written to the investors table: the next page load (a fresh
        # read) showed no website at all (Julien, 2026-10-12). Surface the failure instead of faking it.
        raise RuntimeError(
            f"Écriture en base sans effet pour l'investisseur #{investor['id']} ({investor.get('name')}) "
            "-- rien n'a été enregistré."
        )
    row = dict(updated[0])
    row.update(updates)
    return row


async def enrich_angel(
    db, investor: dict, linkedin_url: str | None, user_id: int | None, type: str | None = None
) -> dict:
    """Enrich a business-angel investor WITHOUT scraping: store linkedin_url, type='angel', a unique
    slug and enriched_at=now directly. Called instead of enrich_investor when the admin form's type is
    'angel', because angels have no company website to scrape -- only a LinkedIn profile URL (optional).
    Also used for a fund (type vc/cvc/...) with no website, only a LinkedIn page: pass ``type``
    (defaults to 'angel').\n
    Zero LLM cost by the same contract as enrich_investor (never imports extractor.extract()).\n    """
    investor = resolve_row(db, investor)
    linkedin_url = (linkedin_url or "").strip() or None
    slug = unique_slug(db, investor["name"], exclude_id=investor.get("id"))

    updates: dict = {
        "type": type or "angel",
        "slug": slug,
        "enriched_at": datetime.now(timezone.utc).isoformat(),
        "added_by_user_id": user_id,
    }
    if linkedin_url:
        updates["linkedin_url"] = linkedin_url

    updated = db.table("investors").update(updates).eq("id", investor["id"]).execute().data
    if not updated:
        raise RuntimeError(
            f"Écriture en base sans effet pour l'investisseur #{investor['id']} ({investor.get('name')}) "
            "-- rien n'a été enregistré."
        )
    row = dict(updated[0])
    row.update(updates)
    return row


def search_investors_unenriched(
    db, type_filter: str | None = None, limit: int = 200, offset: int = 0
) -> list[dict]:
    """Investors referenced in at least one round_investors row but with enriched_at IS NULL, sorted
    by round-count desc. Powers the /api/investors/unenriched backlog section in the admin form.

    Uses the unenriched_investors() Postgres function (migration 046) instead of loading all
    round_investors rows in Python: PostgREST's default max-rows cap (1 000) silently truncated
    the 20 k+ round_investors table, leaving most investors uncounted.
    """
    # The existing RPC aggregates the projection, while this reader applies the
    # owner-owned investor_links side table without a migration. Fetch a bounded
    # surplus, then paginate after filtering so a linked/enriched parent cannot
    # leave holes in the backlog returned to the UI.
    fetch_limit = min(max(limit * 10, 5000), 10000)
    rows = (
        db.rpc(
            "unenriched_investors",
            {"p_type": type_filter, "p_limit": fetch_limit, "p_offset": 0},
        )
        .execute()
        .data
        or []
    )
    links = investor_links.load_links(db)
    ids = [r["id"] for r in rows if r.get("id") is not None]
    metadata = {}
    if ids:
        metadata = {
            r["id"]: r
            for r in db.table("investors")
            .select("id, canonical_key, enriched_at")
            .in_("id", ids)
            .execute().data or []
        }
    effective = {
        _enrichment_key(meta["canonical_key"], links)
        for meta in metadata.values()
        if meta.get("canonical_key")
    }
    canonical = rows_by_keys(db, effective, "canonical_key, enriched_at") if effective else {}
    exclusions = active_investor_exclusions(db)
    visible = [
        r for r in rows
        if not metadata.get(r.get("id"), {}).get("enriched_at")
        and not canonical.get(
            _enrichment_key(metadata.get(r.get("id"), {}).get("canonical_key"), links), {}
        ).get("enriched_at")
        and not (
            metadata.get(r.get("id"), {}).get("canonical_key") in exclusions
            or _enrichment_key(metadata.get(r.get("id"), {}).get("canonical_key"), links) in exclusions
        )
    ]
    page = [
        {"id": r["id"], "name": r["name"], "type": r.get("type"),
         "canonical_key": metadata.get(r["id"], {}).get("canonical_key"),
         "n_rounds": r.get("n_rounds", 0)}
        for r in visible[offset:offset + limit]
    ]
    # One bounded RPC for the whole visible page, never one request per backlog row.
    # Older fakes (and a pre-047 local database) keep the historical response shape.
    if page and hasattr(db, "rpc"):
        previews = db.rpc(
            "unenriched_investor_investments",
            {"p_investor_ids": [r["id"] for r in page], "p_per_investor": 5},
        ).execute().data or []
        if previews and all("investor_id" in row for row in previews):
            by_investor = {
                row.get("investor_id"): (row.get("investments") or [])[:5]
                for row in previews
            }
            for row in page:
                row["investments"] = by_investor.get(row["id"], [])
    return page


LOGO_MAX_BYTES = 1_000_000


def set_logo(db, investor: dict, content: bytes) -> dict:
    """Owner-uploaded logo (SVG, PNG, JPEG, WebP) -> R2 + investors.logo_url. Shown on startup fiches in place of
    the name. The type comes from the bytes (main._magic_bytes_match; for SVG the _is_safe_svg scan), never the
    filename. Raises ValueError (-> 400) otherwise."""
    import main as main_module  # lazy, as in enrich_investor: main.py pulls in playwright/boto3
    if not content or len(content) > LOGO_MAX_BYTES:
        raise ValueError("Fichier vide ou trop lourd (1 Mo max).")
    ext = next((e for e in ("png", "jpg", "webp", "svg") if main_module._magic_bytes_match(e, content)), None)
    if ext is None:
        raise ValueError("Logo refusé : SVG, PNG, JPEG ou WebP uniquement (SVG sans script ni référence externe).")
    logo = {"logo_url": save_logo_file(investor["slug"], content, ext), "logo_bg": investor_logo.backdrop(content, ext)}
    db.table("investors").update(logo).eq("id", investor["id"]).execute()
    return logo


def save_logo_file(slug: str, content: bytes, ext: str) -> str:
    import main as main_module
    url = main_module._save_asset(f"investors/{slug}", "", content, ext)
    return url + f"?v={int(time.time())}"  # same key on re-upload: bust browser/CDN caches


def get_investor_by_slug(db, slug: str) -> dict | None:
    rows = db.table("investors").select("*").eq("slug", slug).limit(1).execute().data or []
    return rows[0] if rows else None


def get_page_investor(db, slug: str) -> tuple[dict | None, str | None]:
    """-> (row whose page this is, slug to redirect to or None). A 'same' child (investor_links.py) is not a page
    of its own: its slug serves its root. When the root has a slug the caller redirects (302) there; when it has
    none yet (never enriched -- slugs are only minted by enrich_investor, and a GET never writes), the root's
    data is served at the child's URL instead, so the alias link still lands on the firm."""
    investor = get_investor_by_slug(db, slug)
    if investor is None:
        return None, None
    root = resolve_row(db, investor)
    if root is investor or root.get("canonical_key") == investor.get("canonical_key"):
        return investor, None
    root_slug = root.get("slug")
    return root, (root_slug if root_slug and root_slug != slug else None)


def redirect_slug_for(db, slug: str) -> str | None:
    """The /investor/{slug} page route's question: should this URL 302 to the firm's own page?"""
    _row, redirect = get_page_investor(db, slug)
    return redirect


def _round_counts(db, ids) -> dict:
    """-> {investor_id: [round_id, ...]} over round_investors (one in_() read; a group is a handful of rows)."""
    ids = sorted(set(ids))
    out: dict = {}
    if not ids:
        return out
    for link in db.table("round_investors").select("investor_id, round_id").in_("investor_id", ids).execute().data or []:
        out.setdefault(link["investor_id"], []).append(link["round_id"])
    return out


def get_investor_relations(db, investor: dict, links: dict | None = None) -> dict:
    """investor_links.py as the page shows it: "parent" (a subfund's "Fait partie de" link), "vehicles" (a firm's
    subfunds/programs: name, slug, round count -- counted over the vehicle and its own aliases) and
    "also_known_as" (names folded into this page by 'same' links)."""
    out = {"parent": None, "vehicles": [], "also_known_as": []}
    links = investor_links.load_links(db) if links is None else links
    key = investor.get("canonical_key")
    if not links or not key:
        return out
    parent_key = investor_links.parent_of(key, links)
    kids = investor_links.children_of(key, links)
    group = investor_links.group_of(key, links)
    alias_keys = [k for k, via in group.items() if via is None and k != key]
    vehicle_groups = {v: [k for k, via in investor_links.group_of(v, links).items() if via is None]
                      for v in kids["subfund"]}
    wanted = set(alias_keys) | {k for ks in vehicle_groups.values() for k in ks}
    if parent_key:
        wanted.add(parent_key)
    if not wanted:
        return out
    rows = rows_by_keys(db, wanted, "id, name, canonical_key, slug")
    if parent_key and parent_key in rows:
        out["parent"] = {"name": rows[parent_key]["name"], "slug": rows[parent_key].get("slug")}
    out["also_known_as"] = sorted(rows[k]["name"] for k in alias_keys if k in rows)
    if vehicle_groups:
        rounds_by_id = _round_counts(db, [rows[k]["id"] for ks in vehicle_groups.values() for k in ks if k in rows])
        vehicles = []
        for v, ks in vehicle_groups.items():
            if v not in rows:
                continue   # a decided link to a firm a publish has since dropped: nothing to show
            rids = {rid for k in ks if k in rows for rid in rounds_by_id.get(rows[k]["id"], [])}
            vehicles.append({"name": rows[v]["name"], "slug": rows[v].get("slug"), "n_rounds": len(rids)})
        out["vehicles"] = sorted(vehicles, key=lambda x: (-x["n_rounds"], x["name"].lower()))
    return out


def get_investor_alias_contexts(db, investor: dict, links: dict | None = None) -> list[dict]:
    """Return the stored citation context for same-linked aliases on this page, in one sidecar read."""
    links = investor_links.load_links(db) if links is None else links
    key = investor.get("canonical_key")
    if not key or not links:
        return []
    aliases = {child for child, via in investor_links.group_of(key, links).items()
               if via is None and child != key and links.get(child, {}).get("relation") == "same"}
    if not aliases:
        return []
    contexts = investor_links.load_alias_contexts(db)
    return [contexts[alias] for alias in sorted(aliases) if alias in contexts]


def get_investor_page_data(db, investor: dict) -> dict:
    """Portfolio (left column: startups backed) + latest rounds (right column's "derniers
    investissements") for one investor, built from round_investors -> funding_rounds -> compspro -- no
    new table (migration 042's comment). Two flat queries + a python-side join: the same shape
    web/routes/api.py's api_graph/api_graph_all already use for a Supabase read that would otherwise
    need a cross-table filter PostgREST can't express in one call.

    investor_links.py (migration 043): the page covers the investor's whole group -- every row folded into it by
    'same' links (counted as its own) and every subfund under it, whose rounds carry `via` = the vehicle's name
    ("via a16z speedrun"). A round several members took part in shows once (direct wins over via; lead if any
    member led); the portfolio dedupes startups across the group as before.
    """
    investor_id = investor["id"]
    observed_startup_ids = _accepted_observation_startup_ids(db, investor.get("slug"))
    links = investor_links.load_links(db)
    key = investor.get("canonical_key")
    group = investor_links.group_of(key, links) if (links and key) else {}
    via_by_id: dict = {investor_id: None}
    if len(group) > 1:
        members = rows_by_keys(db, list(group), "id, name, canonical_key")
        names = {k: r["name"] for k, r in members.items()}
        for k, r in members.items():
            via = group.get(k)
            via_by_id[r["id"]] = names.get(via, via) if via else None
        via_by_id[investor_id] = None
        links_rows = (
            db.table("round_investors").select("round_id, is_lead, investor_id")
            .in_("investor_id", sorted(via_by_id)).execute().data
            or []
        )
    else:
        links_rows = (
            db.table("round_investors").select("round_id, is_lead").eq("investor_id", investor_id).execute().data
            or []
        )
    if not links_rows and not observed_startup_ids:
        return {"portfolio": [], "rounds": [], "news": [], "exits": []}
    is_lead_by_round: dict = {}
    via_by_round: dict = {}
    for link in links_rows:
        rid = link["round_id"]
        is_lead_by_round[rid] = is_lead_by_round.get(rid, False) or bool(link.get("is_lead"))
        via = via_by_id.get(link.get("investor_id", investor_id))
        if rid not in via_by_round:
            via_by_round[rid] = via
        elif via_by_round[rid] is None or via is None:
            via_by_round[rid] = None   # the firm itself took part: no "via"
        elif via < via_by_round[rid]:
            via_by_round[rid] = via    # two vehicles on one round: deterministic label
    round_ids = sorted(is_lead_by_round)

    rounds = (
        db.table("funding_rounds")
        .select("id, startup_id, round_type, announced_date, amount, currency, amount_eur_approx, confidence, retracted_at")
        .in_("id", round_ids)
        .execute()
        .data
        or []
    ) if round_ids else []
    # Display rule shared with the rest of the app (migration 027's comment): only confirmed, non-retracted
    # rounds are shown as facts.
    rounds = [r for r in rounds if not r.get("retracted_at") and r.get("confidence") == "confirmed"]
    startup_ids = sorted(
        {r["startup_id"] for r in rounds if r.get("startup_id")} | observed_startup_ids
    )
    startups = (
        (
            db.table("compspro")
            .select("id, name, domain, sectors, flaticon_url, favicon_bg")
            .in_("id", startup_ids)
            .execute()
            .data
            or []
        )
        if startup_ids
        else []
    )
    by_id = {s["id"]: s for s in startups if is_admitted(s)}

    # Several projections can describe the same event. Never use funding_news rows as investments:
    # they are articles, not deals. Only collapse rounds with an identical dated event, type and
    # known amount/currency; without these anchors distinct investments cannot safely be conflated.
    # No persisted fact or source is modified. Merge the participation metadata across projections.
    events: dict = {}
    for r in sorted(rounds, key=lambda r: (r.get("announced_date") or "", r["id"]), reverse=True):
        sid = r.get("startup_id")
        if sid not in by_id:
            continue
        date, amount = r.get("announced_date"), r.get("amount")
        event = ((sid, date, r["round_type"], str(amount), r.get("currency"))
                 if date and amount is not None else ("round", r["id"]))
        if event not in events:
            events[event] = {
                "round_type": r["round_type"], "announced_date": date,
                "is_lead": False, "via": via_by_round.get(r["id"]),
                # whole-round size in euros (the page's amounts and median), never this investor's ticket
                "amount_eur_approx": r.get("amount_eur_approx"),
                "startup": by_id[sid],
            }
        entry = events[event]
        if entry["amount_eur_approx"] is None:
            entry["amount_eur_approx"] = r.get("amount_eur_approx")
        entry["is_lead"] = entry["is_lead"] or is_lead_by_round.get(r["id"], False)
        via = via_by_round.get(r["id"])
        if entry["via"] is None or via is None:
            entry["via"] = None
        else:
            entry["via"] = min(entry["via"], via)
    rounds_out = sorted(events.values(), key=lambda x: x["announced_date"] or "", reverse=True)
    seen: set = set()
    portfolio = []
    for r in rounds_out:
        sid = r["startup"]["id"]
        if sid in seen:
            continue
        seen.add(sid)
        portfolio.append({**r["startup"], "latest_round_date": r["announced_date"]})
    for sid in sorted(observed_startup_ids):
        if sid in seen or sid not in by_id:
            continue
        seen.add(sid)
        portfolio.append({**by_id[sid], "latest_round_date": None})

    # Exits: confirmed (closed) then announced acquisitions, both confirmed, non-retracted, not owner-rejected,
    # whose target is in the displayed portfolio; then accepted fund-declared exits. Never inferred otherwise.
    displayed_by_id = {startup["id"]: startup for startup in portfolio}
    acquisition_exits: dict = {}
    if displayed_by_id:
        acquisition_rows = (
            db.table("acquisitions")
            .select("target_startup_id, acquirer_name, acquirer_key, target_key, announced_date, status, confidence, retracted_at")
            .in_("target_startup_id", list(displayed_by_id))
            .execute()
            .data
            or []
        )
        rejected = rejected_pairs(db)
        for acquisition in acquisition_rows:
            kind = {"closed": "confirmed", "announced": "announced"}.get(acquisition.get("status"))
            if (
                not kind
                or acquisition.get("confidence") != "confirmed"
                or acquisition.get("retracted_at")
                or acquisition.get("target_startup_id") not in displayed_by_id
                or is_rejected(acquisition, rejected)
            ):
                continue
            # ``target_startup_id`` is the persisted whole-startup boundary; unlinked asset/unit claims cannot enter.
            target = displayed_by_id[acquisition["target_startup_id"]]
            entry = {
                "target": {"id": target["id"], "name": target["name"], "domain": target.get("domain")},
                "acquirer": acquisition.get("acquirer_name"),
                "date": acquisition.get("announced_date"),
                "kind": kind,
            }
            # One entry per company: confirmed beats announced, then the latest date.
            previous = acquisition_exits.get(target["id"])
            rank = (kind == "confirmed", entry["date"] or "")
            if previous is None or rank > (previous["kind"] == "confirmed", previous["date"] or ""):
                acquisition_exits[target["id"]] = entry
    fund_exits: dict = {}
    for observation in _accepted_exit_observations(db, investor.get("slug")):
        target = displayed_by_id.get(observation.get("startup_id"))
        if target and target["id"] in acquisition_exits:
            continue
        name = target["name"] if target else str(observation.get("company_name") or "").strip()
        key = target["id"] if target else name.casefold()
        if not name or key in fund_exits:
            continue
        fund_exits[key] = {
            "target": ({"id": target["id"], "name": target["name"], "domain": target.get("domain")}
                       if target else {"id": None, "name": name, "domain": None}),
            "acquirer": observation.get("acquirer_name"),
            "date": None,
            "kind": "fund",
        }
    order = {"confirmed": 0, "announced": 1, "fund": 2}
    exits_out = sorted(list(acquisition_exits.values()) + list(fund_exits.values()), key=lambda row: row["target"]["name"])
    exits_out.sort(key=lambda row: row["date"] or "", reverse=True)
    exits_out.sort(key=lambda row: order[row["kind"]])

    # "Dernières news" (Julien, 2026-10-10, option a): no dedicated investor-news scraping (that is the
    # paused, Mistral-costed funding/news pipeline) -- instead, free-ride on funding_news already attached
    # to the portfolio's startups. A news item here reads as "this investor's startup was in the news",
    # not "news about this investor" -- close enough for the empty state it replaces, and zero extra cost.
    news_out = []
    if startup_ids:
        news_rows = (
            db.table("funding_news")
            .select("title, url, publisher_host, published_date, kind, startup_id")
            .in_("startup_id", startup_ids)
            .order("published_date", desc=True)
            .limit(8 * FETCH_FACTOR)
            .execute()
            .data
            or []
        )
        # filtered before the cut so a hidden site page ("/about") does not leave the list short
        news_out = [
            {**n, "startup_name": by_id[n["startup_id"]]["name"]}
            for n in news_rows
            if n.get("startup_id") in by_id and not is_path_title(n.get("title"))
            # an undated 'other' item is a crawled site page ("/news", "Blog"), not news; undated funding stays
            and not (n.get("kind") == "other" and not n.get("published_date"))
        ][:8]

    return {"portfolio": portfolio, "rounds": rounds_out, "news": news_out, "exits": exits_out}
