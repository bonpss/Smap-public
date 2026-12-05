"""Build a validated portfolio_observations payload without database writes.

The CLI consumes the two local VPS artifacts produced by the portfolio canary and
matcher.  It intentionally imports only the observation contract; it does not
import storage, call a model, or write to Supabase.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import portfolio_observations

DEFAULT_MAX_INPUT_BYTES = 5 * 1024 * 1024
MAX_INPUT_BYTES = 64 * 1024 * 1024
DEFAULT_SAMPLE_LIMIT = 5
DEFAULT_MAX_RESULTS = 1000
_DETAIL_SCHEMA_VERSION = 1
_MATCH_SCHEMA_VERSION = 2
_STATUSES = ("matched", "needs_review", "unknown", "rejected", "collision")
_REVIEW_STATUSES = frozenset({"unreviewed", "reviewed", "accepted", "rejected"})
_MISSING = object()


class ObservationDryRunError(ValueError):
    """An input artifact, join, timestamp, or output contract is invalid."""


def _require_limit(value: object, field: str, minimum: int, maximum: int | None = None) -> int:
    if (type(value) is not int or value < minimum or
            (maximum is not None and value > maximum)):
        qualifier = "non-negative" if minimum == 0 else "positive"
        bound = f" no greater than {maximum}" if maximum is not None else ""
        raise ObservationDryRunError(
            f"dry-run limit {field} must be a {qualifier} integer{bound}"
        )
    return value


def _require_schema_version(value: object, expected: int, artifact: str, path: Path) -> None:
    if type(value) is not int or value != expected:
        raise ObservationDryRunError(
            f"invalid {artifact} artifact {path}: expected schema_version {expected}"
        )


def _read_json(path: str | Path, max_input_bytes: int) -> object:
    max_input_bytes = _require_limit(max_input_bytes, "max_input_bytes", 1, MAX_INPUT_BYTES)
    path = Path(path)
    try:
        with path.open("rb") as handle:
            raw = handle.read(max_input_bytes + 1)
        if len(raw) > max_input_bytes:
            raise ObservationDryRunError(
                f"input exceeds max-input-bytes ({max_input_bytes}): {path}"
            )
        return json.loads(raw.decode("utf-8"))
    except ObservationDryRunError:
        raise
    except (OSError, UnicodeError, ValueError, OverflowError, RecursionError, MemoryError) as exc:
        raise ObservationDryRunError(f"invalid JSON input {path}: {exc}") from exc


def _required_text(value: object, field: str, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ObservationDryRunError(f"invalid {field} in {location}")
    return value


def _candidate(value: object, location: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ObservationDryRunError(f"invalid candidate in {location}")
    return {
        field: _required_text(value.get(field), field, location)
        for field in ("name", "startup_url", "evidence_quote")
    }


def _optional_website(value: object, location: str) -> str | None:
    if value is None:
        return None
    return _required_text(value, "external_website", location)


def _stable_candidate_key(value: dict) -> str | None:
    """Return an artifact-provided candidate key when both sides expose one."""
    sources = [value]
    nested = value.get("candidate")
    if isinstance(nested, dict):
        sources.append(nested)
    for source in sources:
        for field in ("stable_candidate_key", "candidate_key", "candidate_id", "key"):
            candidate_key = source.get(field)
            if candidate_key is not None:
                if isinstance(candidate_key, bool) or not isinstance(candidate_key, (str, int)):
                    raise ObservationDryRunError(f"invalid {field} in match result")
                text = str(candidate_key).strip()
                if text:
                    return text
    return None


def _canonical_join_url(value: str, location: str) -> str:
    try:
        # Keep the source URL from the detail candidate; this helper is only for
        # joining and hashing, while normalize_observation owns output canonicalization.
        return portfolio_observations._canonical_url(value)  # noqa: SLF001
    except ValueError as exc:
        raise ObservationDryRunError(f"invalid startup_url in {location}: {exc}") from exc


def _join_key(candidate: dict[str, str]) -> tuple[str, str]:
    return (_canonical_join_url(candidate["startup_url"], "candidate"),
            " ".join(candidate["name"].split()).casefold())


def _validate_detail(value: object, path: Path) -> list[dict]:
    if not isinstance(value, dict):
        raise ObservationDryRunError(
            f"invalid detail artifact {path}: expected schema_version {_DETAIL_SCHEMA_VERSION}"
        )
    _require_schema_version(value.get("schema_version"), _DETAIL_SCHEMA_VERSION, "detail", path)
    results = value.get("results")
    if not isinstance(results, list):
        raise ObservationDryRunError(f"invalid detail artifact {path}: results list required")
    validated = []
    seen_pairs: set[tuple[str, str]] = set()
    seen_stable: set[str] = set()
    for index, raw in enumerate(results, 1):
        location = f"detail result {index}"
        if not isinstance(raw, dict):
            raise ObservationDryRunError(f"invalid {location}")
        candidate = _candidate(raw.get("candidate"), location)
        pair = _join_key(candidate)
        if pair in seen_pairs:
            raise ObservationDryRunError(f"duplicate candidate in detail artifact: {pair[0]}")
        seen_pairs.add(pair)
        stable_key = _stable_candidate_key(raw)
        if stable_key is not None and stable_key in seen_stable:
            raise ObservationDryRunError(f"duplicate stable candidate key in {location}")
        if stable_key is not None:
            seen_stable.add(stable_key)
        errors = raw.get("errors", [])
        if not isinstance(errors, list):
            raise ObservationDryRunError(f"invalid errors in {location}")
        validated.append({
            "candidate": candidate,
            "external_website": _optional_website(raw.get("external_website"), location),
            "stable_candidate_key": stable_key,
        })
    return validated


def _match_candidate(raw: dict, location: str) -> dict[str, str]:
    nested = raw.get("candidate")
    source = nested if isinstance(nested, dict) else raw
    return {
        field: _required_text(source.get(field), field, location)
        for field in ("name", "startup_url")
    }


def _candidate_id(raw: dict, status: str, location: str) -> str | None:
    direct = raw.get("candidate_key")
    if direct is not None:
        if isinstance(direct, bool) or not isinstance(direct, (str, int)) or not str(direct).strip():
            raise ObservationDryRunError(f"invalid candidate key in {location}")
        return str(direct).strip()
    keys = raw.get("candidate_keys", [])
    if keys is None:
        keys = []
    if not isinstance(keys, list):
        raise ObservationDryRunError(f"invalid candidate_keys in {location}")
    if any(isinstance(item, bool) or not isinstance(item, (str, int)) or not str(item).strip()
           for item in keys):
        raise ObservationDryRunError(f"invalid candidate_keys in {location}")
    if status in {"matched", "needs_review"}:
        if len(keys) != 1:
            raise ObservationDryRunError(
                f"{status} result requires exactly one candidate key in {location}"
            )
        return str(keys[0]).strip()
    return None


def _validate_match(value: object, path: Path) -> list[dict]:
    if not isinstance(value, dict):
        raise ObservationDryRunError(
            f"invalid match report {path}: expected schema_version {_MATCH_SCHEMA_VERSION}"
        )
    _require_schema_version(value.get("schema_version"), _MATCH_SCHEMA_VERSION, "match report", path)
    if "read_only" in value and value["read_only"] is not True:
        raise ObservationDryRunError("match report must be read_only")
    results = value.get("results")
    if not isinstance(results, list):
        # v2 is deliberately a full report. A samples-only report cannot account
        # for all candidates and must not be turned into observations.
        raise ObservationDryRunError("invalid match report: full results list required")
    validated = []
    seen_pairs: set[tuple[str, str]] = set()
    seen_stable: set[str] = set()
    for index, raw in enumerate(results, 1):
        location = f"match result {index}"
        if not isinstance(raw, dict):
            raise ObservationDryRunError(f"invalid {location}")
        status = raw.get("status")
        if status == "rejected_candidate":
            status = "rejected"
        if status not in _STATUSES:
            raise ObservationDryRunError(f"invalid status in {location}")
        candidate = _match_candidate(raw, location)
        pair = _join_key(candidate)
        if pair in seen_pairs:
            raise ObservationDryRunError(f"duplicate candidate in match report: {pair[0]}")
        seen_pairs.add(pair)
        stable_key = _stable_candidate_key(raw)
        if stable_key is not None and stable_key in seen_stable:
            raise ObservationDryRunError(f"duplicate stable candidate key in {location}")
        if stable_key is not None:
            seen_stable.add(stable_key)
        website = _optional_website(raw["external_website"], location) if "external_website" in raw else _MISSING
        review_value = raw.get("review_status", raw.get("review_decision"))
        if review_value is not None and (not isinstance(review_value, str) or review_value not in _REVIEW_STATUSES):
            raise ObservationDryRunError(f"invalid review decision in {location}")
        validated.append({
            "candidate": candidate,
            "external_website": website,
            "status": status,
            "candidate_id": _candidate_id(raw, status, location),
            "stable_candidate_key": stable_key,
            "review_status": review_value,
            "domain_confirmed": raw.get("domain_confirmed") is True,
        })
    return validated


def _join(detail: list[dict], matches: list[dict]) -> list[dict]:
    if len(detail) != len(matches):
        raise ObservationDryRunError(
            f"invalid join: detail has {len(detail)} results but match report has {len(matches)}"
        )
    by_pair: dict[tuple[str, str], dict] = {}
    by_stable: dict[str, dict] = {}
    for row in detail:
        by_pair[_join_key(row["candidate"])] = row
        if row["stable_candidate_key"] is not None:
            by_stable[row["stable_candidate_key"]] = row
    used: set[int] = set()
    joined = []
    for index, match in enumerate(matches, 1):
        pair = _join_key(match["candidate"])
        detail_row = None
        if match["stable_candidate_key"] is not None:
            detail_row = by_stable.get(match["stable_candidate_key"])
        if detail_row is None:
            detail_row = by_pair.get(pair)
        if detail_row is None or id(detail_row) in used:
            raise ObservationDryRunError(f"invalid join at match result {index}")
        if _join_key(detail_row["candidate"]) != pair:
            raise ObservationDryRunError(f"invalid join at match result {index}: candidate mismatch")
        if match["external_website"] is not _MISSING:
            if match["external_website"] != detail_row["external_website"]:
                raise ObservationDryRunError(f"invalid join at match result {index}: website mismatch")
        used.add(id(detail_row))
        joined.append({
            **detail_row,
            **match,
            # Evidence is authoritative in the detail artifact. The matcher
            # only carries identity/status fields and must not replace it.
            "candidate": {**detail_row["candidate"], **match["candidate"]},
            "external_website": (
                detail_row["external_website"]
                if match["external_website"] is _MISSING
                else match["external_website"]
            ),
        })
    if len(used) != len(detail):
        raise ObservationDryRunError("invalid join: match report omitted a detail result")
    return joined


def _timestamp(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ObservationDryRunError(f"{field} is required and must include a timezone")
    try:
        parsed = portfolio_observations._timestamp(value, field)  # noqa: SLF001
    except ValueError as exc:
        raise ObservationDryRunError(str(exc)) from exc
    return portfolio_observations._iso(parsed)  # noqa: SLF001


def _normalized_host(value: str, location: str) -> str:
    if any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise ObservationDryRunError(f"invalid external website in {location}")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
    except (TypeError, UnicodeError, ValueError) as exc:
        raise ObservationDryRunError(f"invalid external website in {location}") from exc
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.netloc or not host:
        raise ObservationDryRunError(f"invalid external website in {location}")
    if parsed.username or parsed.password:
        raise ObservationDryRunError(f"invalid external website in {location}")
    try:
        host = host.rstrip(".").encode("idna").decode("ascii").casefold()
    except UnicodeError as exc:
        raise ObservationDryRunError(f"invalid external website in {location}") from exc
    if not host:
        raise ObservationDryRunError(f"invalid external website in {location}")
    # Keep non-default ports in the identity; the ordinary host case remains
    # compatible with the matcher report's normalized domain semantics.
    if port is not None and not ((parsed.scheme.casefold(), port) in {("http", 80), ("https", 443)}):
        host = f"{host}:{port}"
    return host.removeprefix("www.")


def _review_status(row: dict, *, accept_domain_review: bool) -> str:
    status = row["status"]
    explicit = row.get("review_status")
    if status == "needs_review":
        if accept_domain_review:
            return "accepted"
        if explicit in {"unreviewed", "reviewed", "rejected"}:
            return explicit
        return "unreviewed"
    if explicit in _REVIEW_STATUSES:
        return explicit
    return "reviewed" if status == "matched" else "unreviewed"


def _startup_key(row: dict, *, accept_domain_review: bool) -> str:
    status = row["status"]
    if status in {"matched", "needs_review"} and row["candidate_id"] is not None:
        return f"compspro:{row['candidate_id']}"
    website = row["external_website"]
    candidate = row["candidate"]
    if website:
        return f"domain:{_normalized_host(website, 'match result')}"
    canonical_url = _canonical_join_url(candidate["startup_url"], "candidate")
    digest = hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()
    return f"portfolio:{digest}"


def _observation(row: dict, fund_key: str, checked_at: str, first_seen: str, last_seen: str,
                 *, accept_domain_review: bool) -> dict:
    candidate = row["candidate"]
    raw = {
        "fund_key": fund_key,
        "startup_key": _startup_key(row, accept_domain_review=accept_domain_review),
        "presence_status": "observed",
        "review_status": _review_status(row, accept_domain_review=accept_domain_review),
        "source_url": candidate["startup_url"],
        "evidence_quote": row["candidate"]["evidence_quote"],
        "first_seen": first_seen,
        "last_seen": last_seen,
        "last_checked": checked_at,
    }
    # This is the single contract call for each input result. The returned dict
    # is intentionally not augmented with matcher metadata.
    return portfolio_observations.normalize_observation(raw)


def build_report(detail_path: str | Path, match_path: str | Path, *, fund_key: str,
                 checked_at: str, first_seen: str | None = None, last_seen: str | None = None,
                 sample_limit: int = DEFAULT_SAMPLE_LIMIT,
                 max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
                 max_results: int = DEFAULT_MAX_RESULTS,
                 accept_domain_review: bool = False) -> dict:
    if not isinstance(fund_key, str) or not fund_key.strip():
        raise ObservationDryRunError("fund_key is required")
    sample_limit = _require_limit(sample_limit, "sample_limit", 0)
    max_input_bytes = _require_limit(max_input_bytes, "max_input_bytes", 1, MAX_INPUT_BYTES)
    max_results = _require_limit(max_results, "max_results", 1)
    checked = _timestamp(checked_at, "checked_at")
    first = _timestamp(first_seen, "first_seen") if first_seen is not None else checked
    last = _timestamp(last_seen, "last_seen") if last_seen is not None else checked
    if not first <= last <= checked:
        raise ObservationDryRunError("chronology first_seen/last_seen/checked_at invalid")
    normalized_fund = " ".join(fund_key.split()).casefold()
    detail_path = Path(detail_path)
    match_path = Path(match_path)
    if detail_path.resolve(strict=False) == match_path.resolve(strict=False):
        raise ObservationDryRunError("detail and match inputs must differ")
    detail = _validate_detail(_read_json(detail_path, max_input_bytes), detail_path)
    if len(detail) > max_results:
        raise ObservationDryRunError(f"results exceed max-results ({max_results})")
    matches = _validate_match(_read_json(match_path, max_input_bytes), match_path)
    if len(matches) > max_results:
        raise ObservationDryRunError(f"results exceed max-results ({max_results})")
    joined = _join(detail, matches)
    ordered = sorted(
        [
            (
                _observation(row, normalized_fund, checked, first, last,
                             accept_domain_review=accept_domain_review),
                row,
            )
            for row in joined
        ],
        key=lambda pair: (pair[0]["source_url"], pair[0]["startup_key"], pair[0]["observation_key"]),
    )
    # Sort on stable normalized output fields so byte output is independent of
    # source artifact order. The input rows are still all validated and normalized.
    observations = [observation for observation, _ in ordered]
    status_counts = Counter(row["status"] for _, row in ordered)
    counts = {"results": len(joined), "observations": len(observations)}
    counts.update({status: status_counts.get(status, 0) for status in _STATUSES})
    samples = {
        status: [observation for observation, row in ordered if row["status"] == status][:sample_limit]
        for status in _STATUSES
    }
    return {
        "schema_version": 1,
        "report_type": "portfolio_observations_dry_run",
        "dry_run": True,
        "read_only": True,
        "db_write": False,
        "fund_key": normalized_fund,
        "checked_at": checked,
        "artifact_schema_versions": {"detail": _DETAIL_SCHEMA_VERSION, "match": _MATCH_SCHEMA_VERSION},
        "counts": counts,
        "summary": counts,
        "samples": samples,
        "observations": observations,
    }


def _atomic_write(path: Path, report: dict) -> None:
    payload = (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        raise ObservationDryRunError(f"cannot write report {path}: {exc}") from exc
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def run(detail_path: str | Path, match_path: str | Path, *, fund_key: str,
        checked_at: str, output: str | Path | None = None, first_seen: str | None = None,
        last_seen: str | None = None, sample_limit: int = DEFAULT_SAMPLE_LIMIT,
        max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES, max_results: int = DEFAULT_MAX_RESULTS,
        accept_domain_review: bool = False) -> dict:
    output_path = Path(output).expanduser().resolve() if output is not None else None
    input_paths = {Path(detail_path).expanduser().resolve(), Path(match_path).expanduser().resolve()}
    if output_path is not None and output_path in input_paths:
        raise ObservationDryRunError("output path is also an input artifact")
    report = build_report(detail_path, match_path, fund_key=fund_key, checked_at=checked_at,
                          first_seen=first_seen, last_seen=last_seen, sample_limit=sample_limit,
                          max_input_bytes=max_input_bytes, max_results=max_results,
                          accept_domain_review=accept_domain_review)
    if output_path is not None:
        _atomic_write(output_path, report)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build a read-only portfolio_observations dry-run payload"
    )
    parser.add_argument("--detail-artifact", required=True)
    parser.add_argument("--match-report", required=True)
    parser.add_argument("--fund-key", required=True)
    parser.add_argument("--checked-at", help="timezone-aware UTC timestamp (required)")
    parser.add_argument("--first-seen")
    parser.add_argument("--last-seen")
    parser.add_argument("--output", required=True)
    parser.add_argument("--sample-limit", type=int, default=DEFAULT_SAMPLE_LIMIT)
    parser.add_argument("--max-input-bytes", type=int, default=DEFAULT_MAX_INPUT_BYTES)
    parser.add_argument("--max-results", type=int, default=DEFAULT_MAX_RESULTS)
    parser.add_argument("--accept-domain-review", action="store_true",
                        help="mark needs_review domain matches accepted")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.checked_at:
        print("portfolio-observation-dry-run: --checked-at is required", file=sys.stderr)
        return 2
    try:
        report = run(
            args.detail_artifact, args.match_report, fund_key=args.fund_key,
            checked_at=args.checked_at, first_seen=args.first_seen, last_seen=args.last_seen,
            output=args.output, sample_limit=args.sample_limit,
            max_input_bytes=args.max_input_bytes, max_results=args.max_results,
            accept_domain_review=args.accept_domain_review,
        )
    except (ObservationDryRunError, OSError, ValueError) as exc:
        print(f"portfolio-observation-dry-run: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"dry_run": True, "counts": report["counts"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
