"""Owner-decided investor links (migration 043, Julien 2026-10-10): "same firm under another name" and
"vehicle/program of".

`investors`, `investor_aliases` and `round_investors` are a PROJECTION funding/publish.py deletes and
re-inserts from the SQLite store on Julien's Mac -- investor ids change on every publish. A merge can therefore
never be a rewrite of those rows: the owner's decision is stored here, keyed on canonical_key (the stable natural
key the funding pipeline itself dedups on, funding/store.canonical_key), in two side tables publish.py never
touches, and every READER applies it (investors.py: page data, search, admin picker, enrichment).

Two relations:
  - 'same'    : the child is the parent under another name ("a16z" -> "Andreessen Horowitz"). It is folded into
                the parent entirely: its rounds, portfolio and news count on the parent's page, its own
                /investor/{slug} redirects there, it is hidden from search (searching its name finds the parent).
  - 'subfund' : the child is a vehicle/program of the parent ("a16z speedrun" -> "Andreessen Horowitz"). It keeps
                its own page (with a "Fait partie de" link), and its rounds ALSO appear on the parent's page,
                labelled "via <child>".

Resolution: a key's ROOT follows 'same' links only (a same-child of a subfund resolves to the subfund, which keeps
its own page). A page's GROUP is every key whose upward walk (both relations) reaches it; each member is labelled
with the nearest subfund on that walk ("via ..."), or nothing when it is folded by 'same' links only.

Write-time rules (set_link): the parent is re-pointed to its root (linking to "a16z" when "a16z" is merged into
"Andreessen Horowitz" stores "Andreessen Horowitz"), and a link that would close a cycle is refused. Undo =
delete_link (the row goes, the two firms are separate again).

Reads fail open (table not there yet, Supabase down): no links, i.e. every page as it was before the feature.
Writes raise: the owner asked for it, and a silent no-op would bring the duplicate back on the next load.
"""
import logging
import threading
import time


logger = logging.getLogger(__name__)

LINKS_TABLE = "investor_links"
DISMISSED_TABLE = "investor_link_dismissed"
RELATIONS = ("same", "subfund")
PAGE = 1000          # PostgREST's own cap per request
TTL_S = 60.0         # small in-process cache: the links table is a few hundred rows, read on every investor page
MAX_DEPTH = 32       # cycle/depth guard on every upward walk

_lock = threading.Lock()
_cache: dict = {}    # "links" / "dismissed" -> (monotonic_at, value)


def invalidate() -> None:
    """Drop the cached links/dismissals (called after every write; tests call it between cases)."""
    with _lock:
        _cache.clear()


def _client_or_default(client):
    if client is None:
        from storage import _client
        client = _client()
    return client


def _read_all(client, table: str, columns: str, order: str) -> list[dict]:
    """The whole table, paged past PostgREST's 1000-row cap. .execute() directly, not storage._execute (retries
    up to 20 s apart): this sits on page loads, and one failed attempt answers "no links" at once."""
    rows, start = [], 0
    c = _client_or_default(client)
    while True:
        query = c.table(table).select(columns)
        if hasattr(query, "order"):
            query = query.order(order)
        if hasattr(query, "range"):
            query = query.range(start, start + PAGE - 1)
        batch = (query.execute().data or [])
        rows.extend(batch)
        if len(batch) < PAGE:
            return rows
        start += PAGE


def _cached(name: str, loader):
    now = time.monotonic()
    with _lock:
        hit = _cache.get(name)
        if hit and now - hit[0] < TTL_S:
            return hit[1]
    value = loader()
    with _lock:
        _cache[name] = (now, value)
    return value


def load_links(client=None) -> dict:
    """-> {child_key: {"parent_key": ..., "relation": ...}}. Fail-open: {} on any error (not cached, so the next
    load retries)."""
    try:
        return _cached("links", lambda: {
            r["child_key"]: {"parent_key": r["parent_key"], "relation": r["relation"]}
            for r in _read_all(client, LINKS_TABLE, "child_key, parent_key, relation", "child_key")
            if r.get("child_key") and r.get("parent_key") and r.get("relation") in RELATIONS
        })
    except Exception as e:
        logger.warning("[investor_links] links unreadable, none applied: %s: %s", type(e).__name__, e)
        return {}


def load_dismissed(client=None) -> set:
    """-> {(key_a, key_b)} with key_a < key_b: pairs the owner answered "Différent". Fail-open: empty set."""
    try:
        return _cached("dismissed", lambda: {
            pair_key(r["key_a"], r["key_b"])
            for r in _read_all(client, DISMISSED_TABLE, "key_a, key_b", "key_a")
            if r.get("key_a") and r.get("key_b")
        })
    except Exception as e:
        logger.warning("[investor_links] dismissals unreadable, none applied: %s: %s", type(e).__name__, e)
        return set()


def pair_key(a: str, b: str) -> tuple:
    return (a, b) if a < b else (b, a)


# ── resolution (pure functions over a links dict) ─────────────────────────────

def resolve_root(key: str, links: dict) -> str:
    """Follow 'same' links up to the firm this key is folded into (itself when it is not a 'same' child).
    Guarded: a cycle (only possible from hand-edited rows -- set_link refuses them) stops at the last key seen
    before repeating."""
    seen = {key}
    for _ in range(MAX_DEPTH):
        link = links.get(key)
        if not link or link["relation"] != "same":
            return key
        nxt = link["parent_key"]
        if nxt in seen:
            return key
        seen.add(nxt)
        key = nxt
    return key


def _walk_up(key: str, links: dict):
    """Yield (child, link) up the chain, both relations, cycle/depth guarded."""
    seen = {key}
    for _ in range(MAX_DEPTH):
        link = links.get(key)
        if not link:
            return
        yield key, link
        key = link["parent_key"]
        if key in seen:
            return
        seen.add(key)


def top_of(key: str, links: dict) -> str:
    """The key at the very top of the chain, following both relations."""
    top = key
    for _child, link in _walk_up(key, links):
        top = link["parent_key"]
    return top


def parent_of(key: str, links: dict) -> str | None:
    """For a subfund: its parent firm (resolved to its root). None for anything else."""
    link = links.get(key)
    if not link or link["relation"] != "subfund":
        return None
    return resolve_root(link["parent_key"], links)


def subfund_ancestors(key: str, links: dict) -> list:
    """The firms above `key` through subfund links, nearest first (each resolved to its root), cycle guarded."""
    out, current = [], resolve_root(key, links)
    while (parent := parent_of(current, links)) and parent not in out and parent != key:
        out.append(parent)
        current = parent
    return out


def group_of(key: str, links: dict) -> dict:
    """-> {member_key: via_key or None} for the page of `key` (assumed a root): `key` itself, everything folded
    into it by 'same' links (via None), and every subfund under it (directly or nested) with the keys folded into
    that subfund (via = the nearest subfund on the way up, so the label is the most specific vehicle)."""
    members: dict[str, str | None] = {key: None}
    for child in links:
        via = None
        for node, link in _walk_up(child, links):
            if via is None and link["relation"] == "subfund":
                via = node
            if link["parent_key"] == key:
                members[child] = via
                break
    return members


def children_of(parent_key: str, links: dict) -> dict:
    """-> {"same": [keys folded into parent_key], "subfund": [direct subfund keys of parent_key]} (parent_key
    resolved to its root first; direct links only on both lists -- group_of is the transitive view)."""
    root = resolve_root(parent_key, links)
    out = {"same": [], "subfund": []}
    for child, link in links.items():
        if resolve_root(link["parent_key"], links) == root and child != root:
            out[link["relation"]].append(child)
    return out


def check_link(child_key: str, parent_key: str, relation: str, links: dict) -> str:
    """Validate a link against the current ones and return the parent to store (re-pointed to its root).
    Raises ValueError with a French message the endpoint shows as a 400."""
    child_key = (child_key or "").strip()
    parent_key = (parent_key or "").strip()
    if relation not in RELATIONS:
        raise ValueError("Relation inconnue.")
    if not child_key or not parent_key:
        raise ValueError("Clé manquante.")
    others = {k: v for k, v in links.items() if k != child_key}   # the child's own current link is replaced
    parent = resolve_root(parent_key, others)
    if parent == child_key:
        raise ValueError("Un investisseur ne peut pas être rattaché à lui-même.")
    # A cycle = walking up from the (re-pointed) parent, either relation, reaches the child.
    if parent == child_key or any(link["parent_key"] == child_key for _n, link in _walk_up(parent, others)):
        raise ValueError("Ce lien créerait une boucle.")
    return parent


def load_alias_contexts(client=None) -> dict:
    """Return citation context keyed by alias, failing open before migration 071 exists."""
    try:
        if client is None:
            client = _client_or_default(None)
        if hasattr(client, "table"):
            rows = (client.table("investor_alias_contexts")
                    .select("alias_key, title_text, startup_id, compspro(id, name, domain)").execute().data or [])
            return {r["alias_key"]: {
                "alias_key": r["alias_key"], "title_text": r.get("title_text"),
                "startup": ((r.get("compspro") or [{}])[0] if isinstance(r.get("compspro"), list)
                            else r.get("compspro"))
            } for r in rows if r.get("alias_key")}
        conn = client
        if conn is None:
            return {}
        rows = conn.execute("""select c.alias_key, c.title_text, c.startup_id,
                                     s.name, s.domain
                                from investor_alias_contexts c
                                left join compspro s on s.id = c.startup_id""").fetchall()
        return {r["alias_key"]: {"alias_key": r["alias_key"], "title_text": r["title_text"],
                                  "startup": ({"id": r["startup_id"], "name": r["name"], "domain": r["domain"]}
                                              if r["startup_id"] else None)} for r in rows}
    except Exception as exc:
        logger.warning("[investor_links] alias contexts unreadable, none applied: %s: %s", type(exc).__name__, exc)
        return {}


def set_alias_context(alias_key: str, parent_key: str, title_text: str | None = None,
                      startup_id=None, user_id=None, client=None) -> dict:
    """Save owner citation context, only for an explicit same-linked angel alias."""
    client = _client_or_default(client)
    alias_key, parent_key = (alias_key or "").strip(), (parent_key or "").strip()
    title_text = (title_text or "").strip() or None
    link = load_links(client).get(alias_key)
    if not link or link.get("parent_key") != parent_key or link.get("relation") != "same":
        raise ValueError("Lien same explicite requis.")
    rows = client.table("investors").select("canonical_key, type").in_("canonical_key", [alias_key, parent_key]).execute().data or []
    if len({r.get("canonical_key") for r in rows}) != 2 or any(r.get("type") != "angel" for r in rows):
        raise ValueError("Les deux identités doivent être des business angels.")
    startup = None
    if startup_id:
        startup_rows = client.table("compspro").select("id, name, domain").eq("id", startup_id).execute().data or []
        if not startup_rows:
            raise ValueError("Startup associée introuvable.")
        startup = startup_rows[0]
    payload = {"alias_key": alias_key, "title_text": title_text, "startup_id": startup_id,
               "decided_by_user_id": user_id}
    client.table("investor_alias_contexts").upsert(payload, on_conflict="alias_key").execute()
    saved = client.table("investor_alias_contexts").select("alias_key, title_text, startup_id").eq("alias_key", alias_key).execute().data or []
    if not saved:
        raise RuntimeError("Écriture du contexte sans effet.")
    row = saved[0]
    return {"alias_key": row["alias_key"], "title_text": row.get("title_text"), "startup": startup}


def canonicalize_round_investors(
    investors: list[dict], links: dict | None = None, canonical_metadata: dict | None = None,
    alias_contexts: dict | None = None
) -> dict:
    """Canonicalise one round for display without changing any stored funding row.

    ``investors`` is the reader's raw relation: each item has ``name``,
    ``canonical_key``, ``slug``, ``enriched_at`` and ``is_lead``.  ``canonical_metadata``
    supplies the canonical row when only a same-alias appears in the round.  Only an
    explicit ``same`` link groups identities.  A ``subfund`` stays a separate
    identity unless its parent is also present in this round; in that case the
    parent is the visible entry and the vehicle is retained in ``vehicles``
    metadata on that entry.

    This function is deliberately pure.  Callers load links for every page
    read, then pass the snapshot here, so no canonicalised round can become a
    second cache of investor-link decisions.
    """
    links = links or {}
    canonical_metadata = canonical_metadata or {}
    alias_contexts = alias_contexts or {}
    groups = {}
    for position, raw in enumerate(investors or []):
        row = dict(raw or {})
        key = row.get("canonical_key")
        group_key = resolve_root(key, links) if key else ("__row__", position)
        group = groups.setdefault(group_key, {"key": group_key, "rows": [], "vehicles": []})
        group["rows"].append(row)

    def lead(row):
        return bool(row.get("is_lead") or row.get("role") == "lead")

    def profile(group):
        rows = group["rows"]
        key = group["key"]
        canonical = next((row for row in rows
                          if row.get("canonical_key") == key or (not row.get("canonical_key") and isinstance(key, tuple))), None)
        canonical = canonical or canonical_metadata.get(key)
        chosen = canonical or rows[0]
        slug = canonical.get("slug") if canonical and canonical.get("enriched_at") else None
        if not slug and isinstance(key, str):
            # A subfund without its own page links to the nearest ancestor firm's page, which lists its rounds "via" it.
            for ancestor in subfund_ancestors(key, links):
                meta = canonical_metadata.get(ancestor) or {}
                if meta.get("slug") and meta.get("enriched_at"):
                    slug = meta["slug"]
                    break
        visible = {
            "name": chosen.get("name") or key,
            "slug": slug,
            "is_lead": any(lead(row) for row in rows),
        }
        if canonical and canonical.get("logo_url"):
            visible["logo_url"] = canonical["logo_url"]
            if canonical.get("logo_bg"):
                visible["logo_bg"] = canonical["logo_bg"]
        if group["vehicles"]:
            visible["vehicles"] = sorted(group["vehicles"], key=lambda row: row["name"])
        contexts = []
        for row in rows:
            context = alias_contexts.get(row.get("canonical_key"))
            if context:
                context = dict(context)
                context.setdefault("alias_key", row.get("canonical_key"))
                contexts.append(context)
        if contexts:
            visible["alias_contexts"] = contexts
        return visible

    def parent_group_key(key):
        """Find the nearest present parent, following subfund ancestry."""
        seen = set()
        current = key
        while current not in seen:
            seen.add(current)
            parent = parent_of(current, links)
            if parent is None:
                return None
            if parent in groups:
                return parent
            current = parent
        return None

    # Fold a vehicle into a visible parent only when both identities occur in
    # this round.  A vehicle on its own remains its own visible investment.
    for key in list(groups):
        if key not in groups or not isinstance(key, str):
            continue
        parent = parent_group_key(key)
        if parent is None or parent == key:
            continue
        vehicle = profile(groups[key])
        groups[parent]["vehicles"].append({
            "canonical_key": key,
            "name": vehicle["name"],
            "slug": vehicle["slug"],
            "is_lead": vehicle["is_lead"],
        })
        groups[parent]["rows"].extend(groups[key]["rows"])
        del groups[key]

    profiles = [profile(group) for group in groups.values()]
    profiles.sort(key=lambda row: (not row["is_lead"], row["name"]))
    return {
        "leads": [row["name"] for row in profiles if row["is_lead"]],
        "investors": [row["name"] for row in profiles if not row["is_lead"]],
        "investor_profiles": profiles,
    }


def set_link(child_key: str, parent_key: str, relation: str, user_id=None, client=None) -> dict:
    """Upsert the owner's decision (child_key is the primary key: a new verdict replaces the old one). Raises."""
    links = load_links(client)
    parent = check_link(child_key, parent_key, relation, links)
    row = {"child_key": child_key.strip(), "parent_key": parent, "relation": relation,
           "decided_by_user_id": user_id}
    from storage import _execute
    _execute(_client_or_default(client).table(LINKS_TABLE).upsert(row, on_conflict="child_key"))
    invalidate()
    return {"child_key": row["child_key"], "parent_key": parent, "relation": relation}


def delete_link(child_key: str, client=None) -> None:
    """Undo: the child is a separate firm again. Raises."""
    from storage import _execute
    _execute(_client_or_default(client).table(LINKS_TABLE).delete().eq("child_key", child_key))
    invalidate()


def dismiss_pair(key_a: str, key_b: str, user_id=None, client=None) -> dict:
    """"Différent": the pair is never suggested again. Upsert on (key_a, key_b), ordered. Raises."""
    key_a, key_b = (key_a or "").strip(), (key_b or "").strip()
    if not key_a or not key_b or key_a == key_b:
        raise ValueError("Paire invalide.")
    a, b = pair_key(key_a, key_b)
    from storage import _execute
    _execute(_client_or_default(client).table(DISMISSED_TABLE).upsert(
        {"key_a": a, "key_b": b, "decided_by_user_id": user_id}, on_conflict="key_a,key_b"))
    invalidate()
    return {"key_a": a, "key_b": b}
