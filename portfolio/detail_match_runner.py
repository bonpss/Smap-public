"""Read-only matching of portfolio detail artifacts to compspro rows.

The detail artifact is produced by :mod:`portfolio.detail_canary`.  This module
never writes to Supabase: the optional database source uses the existing
paginated, lightweight read facade only.
"""
from __future__ import annotations

import argparse
import glob
import ipaddress
import json
import os
import re
import tempfile
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urlsplit

from funding.homonyms import norm_name

from .match import _domain

DEFAULT_MAX_INPUT_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_OUTPUT_BYTES = 5 * 1024 * 1024
_STATUSES = ("matched", "needs_review", "rejected", "unknown", "collision")


class DetailMatchError(ValueError):
    """The detail artifact or compspro projection is malformed."""


_HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


def _external_website_domain(value: object) -> str:
    """Return a host key only for a strict, absolute HTTP(S) URL.

    ``urlsplit`` deliberately tolerates some malformed input and may defer
    errors until ``hostname`` or ``port`` is accessed. Validate the raw text
    first, then keep every parser-derived access inside the failure boundary.
    """
    if not isinstance(value, str) or not value:
        return ""
    if any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme.casefold() not in {"http", "https"} or not parsed.netloc:
            return ""
        if "@" in parsed.netloc:
            return ""
        host = parsed.hostname
        port = parsed.port
    except (TypeError, UnicodeError, ValueError):
        return ""
    if not host:
        return ""

    # A colon in an authority is a port separator, except inside a bracketed
    # IPv6 literal. Reject empty, repeated, or unbracketed port forms.
    authority = parsed.netloc
    if authority.startswith("["):
        closing = authority.find("]")
        if closing < 0 or authority[closing + 1:] == ":":
            return ""
        suffix = authority[closing + 1:]
        if suffix and not suffix.startswith(":"):
            return ""
        if suffix == ":" or (suffix.startswith(":") and port is None):
            return ""
    elif ":" in authority and (authority.count(":") != 1 or authority.endswith(":") or port is None):
        return ""

    try:
        ipaddress.ip_address(host)
    except ValueError:
        try:
            ascii_host = host.encode("idna").decode("ascii")
        except UnicodeError:
            return ""
        labels = ascii_host.rstrip(".").split(".")
        if (not labels or len(ascii_host) > 253 or
                any(not _HOST_LABEL.fullmatch(label) for label in labels)):
            return ""

    host = host.casefold()
    return host.removeprefix("www.")


def _safe_domain(value: object) -> str:
    """Keep malformed compspro domains from escaping the read-only matcher."""
    try:
        return _domain(value)
    except (TypeError, UnicodeError, ValueError):
        return ""


def _read_json(path: Path, max_input_bytes: int) -> object:
    try:
        with path.open("rb") as handle:
            raw = handle.read(max_input_bytes + 1)
        if len(raw) > max_input_bytes:
            raise DetailMatchError(f"input exceeds max-input-bytes ({max_input_bytes}): {path}")
        return json.loads(raw.decode("utf-8"))
    except DetailMatchError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DetailMatchError(f"invalid detail artifact {path}: {exc}") from exc


def _validate_detail(path: Path, value: object) -> dict:
    if not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("results"), list):
        raise DetailMatchError(f"invalid detail artifact {path}: expected schema_version 1 and results list")
    results = []
    for index, raw in enumerate(value["results"], 1):
        if not isinstance(raw, dict) or not isinstance(raw.get("candidate"), dict):
            raise DetailMatchError(f"invalid detail result {index} in {path}")
        candidate = raw["candidate"]
        if any(not isinstance(candidate.get(key), str) or not candidate[key].strip()
               for key in ("name", "startup_url", "evidence_quote")):
            raise DetailMatchError(f"invalid detail result {index} in {path}")
        website = raw.get("external_website")
        if website is not None and (not isinstance(website, str) or not website.strip()):
            raise DetailMatchError(f"invalid external website in detail result {index} in {path}")
        errors = raw.get("errors", [])
        if not isinstance(errors, list):
            raise DetailMatchError(f"invalid errors in detail result {index} in {path}")
        results.append({**raw, "candidate": dict(candidate),
                       "external_website": website if isinstance(website, str) else None})
    return {**value, "results": results}


def _validate_startups(rows: object) -> list[dict]:
    if isinstance(rows, dict):
        rows = rows.get("startups")
    if not isinstance(rows, list):
        raise DetailMatchError("compspro JSON must be a list or an object with startups list")
    result = []
    seen_ids = set()
    for index, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or not isinstance(row.get("id"), (str, int))
                or isinstance(row.get("id"), bool) or not str(row["id"]).strip()
                or not isinstance(row.get("name"), str) or not row["name"].strip()):
            raise DetailMatchError(f"invalid compspro row {index}")
        domain = row.get("domain")
        if domain is not None and not isinstance(domain, str):
            raise DetailMatchError(f"invalid compspro row {index}")
        id_key = str(row["id"]).strip()
        if id_key in seen_ids:
            raise DetailMatchError(f"duplicate compspro id in row {index}")
        seen_ids.add(id_key)
        result.append({"id": row["id"], "name": row["name"].strip(),
                       "domain": domain.strip() if domain else None})
    return sorted(result, key=lambda row: (str(row["id"]), row["name"].casefold(), str(row["domain"] or "")))


def load_startups_from_storage() -> list[dict]:
    from storage import get_compspro_match_rows
    return _validate_startups(get_compspro_match_rows())


def _match(result: dict, startups: list[dict]) -> dict:
    candidate = result["candidate"]
    name_key = norm_name(candidate["name"])
    website = result.get("external_website")
    website_domain = _external_website_domain(website)
    invalid_website = website is not None and not website_domain
    by_domain = {}
    by_name = {}
    for row in startups:
        domain = _safe_domain(row.get("domain"))
        if domain:
            by_domain.setdefault(domain, []).append(row)
        normalized = norm_name(row.get("name"))
        if normalized:
            by_name.setdefault(normalized, []).append(row)
    domain_hits = by_domain.get(website_domain, []) if website_domain else []
    name_hits = by_name.get(name_key, []) if name_key else []
    domain_hit_details = [
        {"id": row["id"], "name": row["name"], "domain": row.get("domain")}
        for row in domain_hits
    ]
    if invalid_website:
        status, hits = "unknown", []
    elif len(domain_hits) > 1 or len(name_hits) > 1 and not domain_hits:
        status, hits = "collision", domain_hits or name_hits
    elif len(domain_hits) == 1:
        hit = domain_hits[0]
        status = "matched" if not name_key or hit in name_hits else "needs_review"
        hits = domain_hits
    elif name_hits and not website_domain:
        status, hits = ("matched", name_hits) if len(name_hits) == 1 else ("collision", name_hits)
    elif name_hits and website_domain:
        status, hits = "rejected", name_hits
    else:
        status, hits = "unknown", []
    return {"name": candidate["name"], "startup_url": candidate["startup_url"],
            "external_website": result.get("external_website"), "status": status,
            "candidate_keys": sorted(str(row["id"]) for row in hits),
            "candidate_key": hits[0]["id"] if status == "matched" else None,
            "domain_hits": domain_hit_details,
            "errors": result.get("errors", [])}


def match_detail_artifact(path: str | Path, *, startups: list[dict], sample_limit: int = 5,
                          max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES) -> dict:
    if sample_limit < 0 or max_input_bytes <= 0:
        raise ValueError("match limits are invalid")
    artifact = _validate_detail(Path(path), _read_json(Path(path), max_input_bytes))
    rows = _validate_startups(startups)
    items = [_match(item, rows) for item in artifact["results"]]
    counts = {status: sum(item["status"] == status for item in items) for status in _STATUSES}
    return {"schema_version": 2, "read_only": True, "counts": {**counts, "results": len(items)},
            "summary": {**counts, "results": len(items)},
            "samples": {status: [item for item in items if item["status"] == status][:sample_limit]
                        for status in _STATUSES},
            "results": items}


def run(artifact_specs: Iterable[str | Path], *, startups_json=None, supabase: bool = False,
        output: str | Path | None = None, sample_limit: int = 5,
        max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES) -> dict:
    if startups_json is not None and supabase:
        raise DetailMatchError("choose --startups-json or --supabase, not both")
    if startups_json is None and not supabase:
        raise DetailMatchError("matching source is required: --startups-json or --supabase")
    if max_output_bytes <= 0:
        raise ValueError("match limits are invalid")
    paths = sorted(Path(item).expanduser().resolve() for spec in artifact_specs
                   for item in (glob.glob(str(spec)) if glob.has_magic(str(spec)) else [str(spec)]) )
    if len(paths) != 1:
        raise DetailMatchError("exactly one detail artifact is required")
    output_path = Path(output).expanduser().resolve() if output is not None else None
    if output_path == paths[0]:
        raise DetailMatchError("output path is also the input artifact")
    rows = load_startups_from_storage() if supabase else _validate_startups(_read_json(Path(startups_json), max_input_bytes))
    report = match_detail_artifact(paths[0], startups=rows, sample_limit=sample_limit,
                                   max_input_bytes=max_input_bytes)
    if output_path is not None:
        payload = (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
        if len(payload) > max_output_bytes:
            raise DetailMatchError(
                f"output exceeds max-output-bytes ({max_output_bytes}): {output_path}"
            )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, output_path)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Portfolio detail to compspro matcher (read-only)")
    parser.add_argument("artifact", help="portfolio detail JSON artifact")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--startups-json")
    source.add_argument("--supabase", action="store_true")
    parser.add_argument("--output", required=True)
    parser.add_argument("--sample-limit", type=int, default=5)
    parser.add_argument("--max-input-bytes", type=int, default=DEFAULT_MAX_INPUT_BYTES)
    parser.add_argument("--max-output-bytes", type=int, default=DEFAULT_MAX_OUTPUT_BYTES)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run([args.artifact], startups_json=args.startups_json, supabase=args.supabase,
                     output=args.output, sample_limit=args.sample_limit,
                     max_input_bytes=args.max_input_bytes, max_output_bytes=args.max_output_bytes)
    except (DetailMatchError, ValueError, OSError) as exc:
        print(f"detail-match-runner: {exc}", file=__import__("sys").stderr)
        return 2
    print(json.dumps(report["summary"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
