"""Pure, conservative identity proposals for portfolio entries."""
from __future__ import annotations

from urllib.parse import urlsplit

from funding.homonyms import norm_name
from net_security import validate_outbound_url, UnsafeURLError


def _domain(value):
    """Return a strict host key, accepting only an explicit www/bare alias."""
    if not value:
        return ""
    text = str(value).strip()
    parsed = urlsplit(text if "://" in text else "https://" + text)
    if parsed.scheme.casefold() not in {"http", "https"} or parsed.username or parsed.password:
        return ""
    try:
        host = parsed.hostname
        parsed.port
    except ValueError:
        return ""
    if not host:
        return ""
    host = host.casefold()
    return host[4:] if host.startswith("www.") else host


def _site_key(value):
    """Return the exact site identity used for fund-scope URLs.

    Unlike a registrable domain, this preserves hosted tenants. HTTP/HTTPS and
    their default ports are equivalent, as are an explicit ``www.`` prefix and
    the bare host; non-default ports remain distinct.
    """
    if not value:
        return None
    text = str(value).strip()
    parsed = urlsplit(text if "://" in text else "https://" + text)
    scheme = parsed.scheme.casefold()
    if scheme not in {"http", "https"} or parsed.username or parsed.password:
        return None
    try:
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not host:
        return None
    host = host.casefold()
    if host.startswith("www."):
        host = host[4:]
    if (scheme, port) in {("http", 80), ("https", 443)}:
        port = None
    return host, port


def propose_matches(entries, compspro, aliases=(), *, source_url=None):
    """Return one proposal per entry; input rows are never mutated or persisted.

    ``aliases`` may contain ``name`` + ``canonical_key`` (or ``alias`` + that key).
    A domain match is accepted only when unique. A name/alias match is accepted only
    when unique; collisions are explicitly ``rejected_candidate`` rather than guessed.
    When ``source_url`` is supplied, a candidate URL on the same exact host as that
    fund scope (with only explicit www/bare and HTTP/HTTPS default-port aliases) is
    treated as an internal profile/evidence URL: its path is not used as the startup
    domain. URLs on external hosts retain strict domain matching.
    """
    rows = [dict(row) for row in compspro or []]
    source_site = _site_key(source_url)
    by_domain, by_name = {}, {}
    for row in rows:
        key = row.get("id", row.get("canonical_key"))
        domain = _domain(row.get("domain") or row.get("website"))
        name = norm_name(row.get("name"))
        if domain: by_domain.setdefault(domain, []).append((key, row))
        if name: by_name.setdefault(name, []).append((key, row))
    for alias in aliases or []:
        name = norm_name(alias.get("name") or alias.get("alias"))
        key = alias.get("canonical_key", alias.get("startup_key"))
        target = next((r for r in rows if r.get("id", r.get("canonical_key")) == key), None)
        if name and target is not None: by_name.setdefault(name, []).append((key, target))
    output = []
    for entry in entries or []:
        name = entry.get("name") or ""
        candidate_url = entry.get("startup_url") or entry.get("domain")
        url_only = entry.get("url_only") is True and entry.get("name") is None
        if url_only:
            try:
                validate_outbound_url(candidate_url)
            except (UnsafeURLError, ValueError, TypeError):
                candidate_url = None
        domain = _domain(candidate_url)
        internal_url = bool(source_site and _site_key(candidate_url) == source_site)
        if internal_url:
            domain = ""
        name_hits = {k: r for k, r in by_name.get(norm_name(name), [])}
        domain_hits = {k: r for k, r in by_domain.get(domain, [])} if domain else {}
        if len(domain_hits) == 1:
            domain_key = next(iter(domain_hits))
            if url_only:
                # Domain identity is unique, but an observation needs a name citation.
                status, hits = "needs_review", domain_hits
            elif not norm_name(name) or domain_key not in name_hits:
                status, hits = "rejected_candidate", domain_hits
            else:
                status, hits = "matched", domain_hits
        elif len(domain_hits) > 1:
            status, hits = "rejected_candidate", domain_hits
        elif not url_only and len(name_hits) == 1:
            status, hits = "matched", name_hits
        elif not url_only and len(name_hits) > 1:
            status, hits = "rejected_candidate", name_hits
        else:
            status, hits = "unknown", {}
        if domain and not domain_hits and name_hits:
            status = "rejected_candidate"
        output.append({**entry, "status": status,
                       **({"review_reason": "url_only_no_name_evidence"} if status == "needs_review" else {}),
                       "candidate_keys": sorted(str(k) for k in hits),
                       "candidate": next(iter(hits.values()), None) if status == "matched" else None})
    return output

match_entries = propose_matches
