"""Dry-run-first Linkup backfill for missing startup LinkedIn URLs.

The default mode reads eligible compspro rows, pays at most one Linkup Search
call per row, and writes a JSON proposal artifact. ``--apply`` only consumes
that artifact; it never searches again and updates rows that are still NULL and
not manually locked. This pass never fetches LinkedIn or calls Jev/Mistral.
"""
from __future__ import annotations

import argparse
import json
import math
import re
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import unquote, urlsplit

import linkup_search
import pricing
from funding.homonyms import domain_stem, norm_name
from storage import (
    MANUAL_FIELDS_COLUMN,
    _client,
    _select_compspro_with_lock,
    locked_fields,
)

FIELD = "linkedin_url"
SCHEMA_VERSION = 1
DEFAULT_ARTIFACT = "backfill_linkedin_linkup.json"
PAGE_SIZE = 1000
ID_BATCH_SIZE = 200
MIN_SLUG_SCORE = 0.55
_LINKEDIN_HOST = "linkedin.com"
_PATH_RE = re.compile(r"^/(company|showcase|school)/([^/]+)(?:/.*)?$", re.I)
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$", re.I)
_KIND_PRIORITY = {"company": 0, "showcase": 1, "school": 2}


def linkedin_query(name: str, domain: str | None = None) -> str:
    """Ask explicitly for LinkedIn organization pages, not an official website."""
    suffix = f" {domain}" if domain else ""
    return (f'"{name}" LinkedIn company page{suffix} '
            "(linkedin.com/company OR linkedin.com/showcase OR linkedin.com/school)")


def _domain_key(domain: str | None, website: str | None = None) -> str:
    raw = (domain or "").strip()
    if not raw:
        raw = (website or "").strip()
    if not raw:
        return ""
    parsed = urlsplit(raw if "://" in raw else f"https://{raw}")
    host = parsed.hostname or raw.split("/")[0]
    return norm_name(domain_stem(host))


def _identity_domain(domain: str | None, website: str | None = None) -> str:
    raw = (domain or "").strip() or (website or "").strip()
    if not raw:
        return ""
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", raw) and not raw.lower().startswith(("http://", "https://")):
        return ""
    parsed = urlsplit(raw if "://" in raw else f"https://{raw}")
    return (parsed.hostname or raw.split("/")[0]).lower().rstrip(".")


def _same_identity(row: dict, proposal: dict) -> bool:
    return (
        row.get("name") == proposal["name"]
        and row.get("website") == proposal["website"]
        and _identity_domain(row.get("domain"), row.get("website"))
        == _identity_domain(proposal["domain"], proposal["website"])
    )


def _guard_equal(query, column: str, value):
    return query.is_(column, "null") if value is None else query.eq(column, value)


def _slug_key(slug: str) -> str:
    return norm_name(unquote(slug))


def _similarity(slug_key: str, target_key: str) -> float:
    if not slug_key or not target_key:
        return 0.0
    if slug_key == target_key:
        return 1.0
    return round(SequenceMatcher(None, slug_key, target_key).ratio(), 4)


def slug_score(slug: str, name: str, domain: str | None = None, website: str | None = None) -> dict:
    """Score one LinkedIn slug against both the startup name and domain stem."""
    key = _slug_key(slug)
    name_score = _similarity(key, norm_name(name))
    domain_score = _similarity(key, _domain_key(domain, website))
    return {
        "score": max(name_score, domain_score),
        "name_score": name_score,
        "domain_score": domain_score,
    }


def _canonical_linkedin_url(raw_url: str) -> dict | None:
    """Return a canonical organization URL, or None for non-organization URLs."""
    try:
        parsed = urlsplit(raw_url.strip())
    except ValueError:
        return None
    try:
        host = parsed.hostname
        has_credentials = parsed.username or parsed.password
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or has_credentials or host is None or not (
        host.lower().rstrip(".") == _LINKEDIN_HOST
        or host.lower().rstrip(".").endswith(f".{_LINKEDIN_HOST}")
    ):
        return None
    try:
        if parsed.port not in (None, 80, 443):
            return None
    except ValueError:
        return None
    match = _PATH_RE.fullmatch(parsed.path or "")
    if not match:
        return None
    kind, raw_slug = match.groups()
    slug = unquote(raw_slug).strip().lower()
    if not slug or "/" in slug or not _SLUG_RE.fullmatch(slug):
        return None
    kind = kind.lower()
    return {
        "kind": kind,
        "slug": slug,
        "url": f"https://www.linkedin.com/{kind}/{slug}",
    }


def filter_linkedin_results(name: str, domain: str | None, results: list[dict] | None,
                            website: str | None = None) -> tuple[list[dict], list[dict]]:
    """Keep only LinkedIn organization pages, deduplicated and ranked by slug."""
    candidates, rejected, seen = [], [], {}
    for order, result in enumerate(results or []):
        raw_url = str(result.get("url") or "") if isinstance(result, dict) else ""
        parsed = _canonical_linkedin_url(raw_url)
        if parsed is None:
            rejected.append({"url": raw_url, "result_order": order, "reason": "not an organization URL"})
            continue
        scores = slug_score(parsed["slug"], name, domain, website)
        if scores["score"] < MIN_SLUG_SCORE:
            rejected.append({
                "url": raw_url, "result_order": order,
                "reason": f"slug score {scores['score']:.4f} below {MIN_SLUG_SCORE:.2f}",
            })
            continue
        result_name = str(result.get("name") or result.get("title") or "")
        proof = str(result.get("snippet") or result.get("content") or "")
        if not result_name.strip() and not proof.strip():
            rejected.append({"url": raw_url, "result_order": order, "reason": "missing provider evidence"})
            continue
        dedupe_key = parsed["slug"]
        candidate = {
            **parsed,
            **scores,
            "raw_url": raw_url,
            "result_order": order,
            "result_name": result_name,
            "proof": proof,
        }
        previous = seen.get(dedupe_key)
        if previous is not None:
            rejected.append({"url": raw_url, "result_order": order, "reason": "duplicate slug"})
            if (candidate["score"], -_KIND_PRIORITY[candidate["kind"]], -order) > (
                previous["score"], -_KIND_PRIORITY[previous["kind"]], -previous["result_order"]
            ):
                candidates[candidates.index(previous)] = candidate
                seen[dedupe_key] = candidate
            continue
        seen[dedupe_key] = candidate
        candidates.append(candidate)
    candidates.sort(key=lambda item: (-item["score"], -item["name_score"], -item["domain_score"],
                                      _KIND_PRIORITY[item["kind"]], item["result_order"]))
    return candidates, rejected


def select_pending(client, limit: int | None = None) -> list[dict]:
    """Select NULL, website-backed, unlocked rows with stable pagination."""
    rows = []
    offset = 0
    while limit is None or len(rows) < limit:
        end = offset + PAGE_SIZE - 1
        response = _select_compspro_with_lock(
            client,
            "id, name, domain, website, linkedin_url",
            lambda q, start=offset, stop=end: q.is_(FIELD, "null").neq("website", "")
            .order("id").range(start, stop),
        )
        batch = response.data or []
        rows.extend(row for row in batch if (row.get("website") or "").strip() and FIELD not in locked_fields(row))
        if len(batch) < PAGE_SIZE or (limit is not None and len(rows) >= limit):
            break
        offset += PAGE_SIZE
    return rows[:limit] if limit is not None else rows


def _proposal(row: dict, candidate: dict, query: str) -> dict:
    return {
        "id": row["id"],
        "name": row.get("name") or "",
        "domain": row.get("domain"),
        "website": row.get("website") or "",
        "query": query,
        "linkedin_url": candidate["url"],
        "kind": candidate["kind"],
        "slug": candidate["slug"],
        "score": candidate["score"],
        "name_score": candidate["name_score"],
        "domain_score": candidate["domain_score"],
        "result_order": candidate["result_order"],
        "result_url": candidate["raw_url"],
        "result_name": candidate["result_name"],
        "proof": candidate["proof"],
    }


def run_dry_run(client, output: str | Path, limit: int | None = None,
                max_cost_usd: float | None = None) -> dict:
    """Search eligible rows without telemetry or database writes and save the artifact."""
    enabled = linkup_search.enabled()
    if enabled and (max_cost_usd is None or not math.isfinite(max_cost_usd) or max_cost_usd < 0):
        raise ValueError("an explicit finite non-negative --max-cost is required when Linkup is enabled")
    cap = max_cost_usd if max_cost_usd is not None else 0.0
    rows = select_pending(client, limit)
    price = pricing.compute_cost_usd(linkup_search.MODEL, 0, 0)
    estimated_cost = round(len(rows) * price, 6) if enabled else 0.0
    if enabled and estimated_cost > cap:
        raise ValueError(f"estimated Linkup cost ${estimated_cost:.6f} exceeds cap ${cap:.6f}")
    artifact = {
        "schema_version": SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "provider": "linkup_search",
        "model": linkup_search.MODEL,
        "linkup_enabled": enabled,
        "selected_count": len(rows),
        "price_per_call_usd": price,
        "max_cost_usd": cap if enabled else None,
        "estimated_cost_usd": estimated_cost,
        "proposals": [],
        "no_candidate": [],
        "errors": [],
    }
    if artifact["linkup_enabled"]:
        for row in rows:
            query = linkedin_query(row.get("name") or "", row.get("domain") or _domain_key(None, row.get("website")))
            try:
                results = linkup_search.search(row.get("name") or "", query=query, log_usage=False)
                if results is None:
                    raise RuntimeError("Linkup returned no result")
                candidates, _rejected = filter_linkedin_results(
                    row.get("name") or "", row.get("domain"), results, row.get("website")
                )
                if candidates:
                    artifact["proposals"].append(_proposal(row, candidates[0], query))
                else:
                    artifact["no_candidate"].append(row["id"])
            except Exception as exc:
                artifact["errors"].append({"id": row["id"], "error": f"{type(exc).__name__}: {exc}"})
    else:
        artifact["no_candidate"] = [row["id"] for row in rows]
    artifact["proposed_count"] = len(artifact["proposals"])
    artifact["no_candidate_count"] = len(artifact["no_candidate"])
    artifact["error_count"] = len(artifact["errors"])
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(artifact, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"dry-run: {len(rows)} row(s), {len(artifact['proposals'])} proposal(s), "
          f"estimated Linkup cost ${artifact['estimated_cost_usd']:.3f}")
    print(f"artifact -> {path}")
    return artifact


def _load_artifact(path: str | Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("invalid LinkedIn Linkup artifact schema")
    proposals = data.get("proposals")
    if not isinstance(proposals, list):
        raise ValueError("artifact proposals must be a list")
    seen = set()
    for proposal in proposals:
        if not isinstance(proposal, dict) or not proposal.get("id") or proposal["id"] in seen:
            raise ValueError("artifact contains an invalid or duplicate proposal id")
        required = {"name", "domain", "website", "kind", "slug", "score", "name_score", "domain_score",
                    "result_url", "result_name", "proof"}
        if not required.issubset(proposal):
            raise ValueError(f"artifact proposal {proposal.get('id')} lacks identity evidence")
        if (not isinstance(proposal["name"], str)
                or proposal["domain"] is not None and not isinstance(proposal["domain"], str)
                or not isinstance(proposal["website"], str)
                or not isinstance(proposal["result_name"], str)
                or not isinstance(proposal["proof"], str)
                or not proposal["result_name"].strip() and not proposal["proof"].strip()):
            raise ValueError(f"artifact proposal {proposal['id']} has invalid evidence fields")
        seen.add(proposal["id"])
        canonical = _canonical_linkedin_url(str(proposal.get("linkedin_url") or ""))
        source = _canonical_linkedin_url(str(proposal.get("result_url") or ""))
        if canonical is None or canonical["url"] != proposal["linkedin_url"] or source is None:
            raise ValueError(f"invalid LinkedIn organization URL for {proposal['id']}")
        if source["url"] != proposal["linkedin_url"]:
            raise ValueError(f"artifact evidence URL does not match proposal for {proposal['id']}")
        if proposal["kind"] != canonical["kind"] or proposal["slug"] != canonical["slug"]:
            raise ValueError(f"artifact candidate identity does not match URL for {proposal['id']}")
        expected = slug_score(proposal["slug"], proposal["name"], proposal["domain"], proposal["website"])
        for field in ("score", "name_score", "domain_score"):
            value = proposal[field]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"artifact proposal {proposal['id']} has invalid {field}")
            if abs(float(value) - expected[field]) > 1e-4:
                raise ValueError(f"artifact proposal {proposal['id']} has invalid {field}")
        if expected["score"] < MIN_SLUG_SCORE:
            raise ValueError(f"artifact proposal {proposal['id']} is below the slug score floor")
    return data


def _select_ids(client, ids: list[str]) -> list[dict]:
    rows = []
    for start in range(0, len(ids), ID_BATCH_SIZE):
        batch_ids = ids[start:start + ID_BATCH_SIZE]
        rows.extend(_select_compspro_with_lock(
            client,
            "id, name, domain, website, linkedin_url",
            lambda q, batch_ids=batch_ids: q.in_("id", batch_ids),
        ).data or [])
    return rows


def apply_artifact(client, artifact_path: str | Path) -> dict:
    """Apply exact artifact IDs with NULL and manual-lock guards, then read back."""
    artifact = _load_artifact(artifact_path)
    proposals = artifact["proposals"]
    ids = [proposal["id"] for proposal in proposals]
    report = {"updated": [], "skipped_filled": [], "skipped_locked": [], "skipped_identity_mismatch": [],
              "skipped_missing": [], "not_updated": []}
    if not ids:
        return report
    current = _select_ids(client, ids)
    by_id = {row["id"]: row for row in current}
    attempted = {}
    for proposal in proposals:
        row = by_id.get(proposal["id"])
        if row is None:
            report["skipped_missing"].append(proposal["id"])
            continue
        if row.get(FIELD) is not None:
            report["skipped_filled"].append(proposal["id"])
            continue
        if FIELD in locked_fields(row):
            report["skipped_locked"].append(proposal["id"])
            continue
        if not _same_identity(row, proposal):
            report["skipped_identity_mismatch"].append(proposal["id"])
            continue
        query = client.table("compspro").update({FIELD: proposal["linkedin_url"]}).eq("id", proposal["id"]).is_(FIELD, "null")
        for column in ("name", "domain", "website"):
            query = _guard_equal(query, column, row.get(column))
        if MANUAL_FIELDS_COLUMN in row:
            query = query.not_.contains(MANUAL_FIELDS_COLUMN, [FIELD])
        query.execute()
        attempted[proposal["id"]] = proposal
    if attempted:
        readback = _select_ids(client, list(attempted))
        for row in readback:
            proposal = attempted.get(row["id"])
            if proposal and row.get(FIELD) == proposal["linkedin_url"] and _same_identity(row, proposal):
                report["updated"].append(row)
            else:
                report["not_updated"].append(row["id"])
        report["not_updated"].extend(set(attempted) - {row["id"] for row in readback})
    report["updated"].sort(key=lambda row: row["id"])
    report["skipped_filled"].sort()
    report["skipped_locked"].sort()
    report["skipped_identity_mismatch"].sort()
    report["skipped_missing"].sort()
    report["not_updated"] = sorted(set(report["not_updated"]))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Dry-run-first LinkedIn URL discovery with Linkup Search.")
    parser.add_argument("--limit", type=int, default=None, help="maximum eligible rows")
    parser.add_argument("--out", default=DEFAULT_ARTIFACT, help="dry-run JSON artifact path")
    parser.add_argument("--max-cost", type=float, help="maximum estimated Linkup spend in USD")
    parser.add_argument("--dry-run", action="store_true", help="explicitly select the default dry-run mode")
    parser.add_argument("--apply", action="store_true", help="apply a previously written artifact")
    parser.add_argument("--from-artifact", help="artifact to consume with --apply")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 0:
        parser.error("--limit must be non-negative")
    if args.max_cost is not None and (not math.isfinite(args.max_cost) or args.max_cost < 0):
        parser.error("--max-cost must be finite and non-negative")
    if args.apply and args.dry_run:
        parser.error("--apply and --dry-run are mutually exclusive")
    if args.apply:
        if not args.from_artifact:
            parser.error("--apply requires --from-artifact")
        report = apply_artifact(_client(), args.from_artifact)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return report
    if args.from_artifact:
        parser.error("--from-artifact requires --apply")
    if linkup_search.enabled() and args.max_cost is None:
        parser.error("--max-cost is required when Linkup is enabled")
    return run_dry_run(_client(), args.out, args.limit, args.max_cost)


if __name__ == "__main__":
    main()
