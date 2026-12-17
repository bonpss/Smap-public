"""Offline/read-only matching of portfolio runner artifacts.

This module only reads local JSON and, with ``--supabase``, calls the existing
storage read path for ``compspro``. It never imports a writer and never mutates
Supabase. No scheduler, paid model, or network fetch is used here.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .match import propose_matches
from net_security import validate_outbound_url, UnsafeURLError
from portfolio_observations import _canonical_url


DEFAULT_MAX_INPUT_BYTES = 1 * 1024 * 1024


class ArtifactError(ValueError):
    """An artifact is missing, malformed, duplicated, or unsafe to consume."""


class StartupError(ValueError):
    """The local or database startup projection is malformed or duplicated."""


@dataclass(frozen=True)
class LoadedArtifact:
    path: Path
    data: dict


def _read_json(path: Path, max_input_bytes: int) -> tuple[bytes, object]:
    try:
        with path.open("rb") as handle:
            raw = handle.read(max_input_bytes + 1)
        if len(raw) > max_input_bytes:
            raise ArtifactError(f"artifact exceeds max-input-bytes ({max_input_bytes}): {path}")
        return raw, json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ArtifactError(f"invalid artifact {path}: {exc}") from exc


def _candidate(value: object, artifact: Path, index: int) -> dict:
    if not isinstance(value, dict):
        raise ArtifactError(f"invalid candidate {index} in {artifact}")
    url_only = value.get("url_only") is True and value.get("name") is None
    if "url_only" in value and not url_only:
        raise ArtifactError(f"invalid candidate {index} in {artifact}")
    required = ("startup_url", "evidence_quote") if url_only else ("name", "startup_url", "evidence_quote")
    if any(not isinstance(value.get(key), str) or not value[key].strip() for key in required):
        raise ArtifactError(f"invalid candidate {index} in {artifact}")
    if url_only:
        try:
            validate_outbound_url(value["startup_url"])
        except (UnsafeURLError, ValueError) as exc:
            raise ArtifactError(f"unsafe URL-only candidate {index} in {artifact}") from exc
    return {**{key: value[key].strip() for key in required},
            **({"name": None, "url_only": True} if url_only else {})}


def _normalize_candidate_key(candidate: dict) -> tuple[str, str, str]:
    """Return candidate identity after the contract's name and URL normalization."""
    try:
        startup_url = _canonical_url(candidate["startup_url"])
    except ValueError:
        startup_url = candidate["startup_url"].casefold()
    return (" ".join((candidate["name"] or "").split()).casefold(), startup_url,
            candidate["evidence_quote"])


def _deduplicate_candidates(candidates: list[dict], artifact: Path, *, strict_identity: bool = True) -> tuple[list[dict], int]:
    """Collapse pagination repeats, but fail closed on identity conflicts."""
    result = []
    seen_identity = set()
    name_by_url = {}
    url_by_name = {}
    removed = 0
    for candidate in candidates:
        exact_key = _normalize_candidate_key(candidate)
        name, startup_url = exact_key[:2]
        if (strict_identity and
                ((startup_url in name_by_url and name_by_url[startup_url] != name) or
                 (name and name in url_by_name and url_by_name[name] != startup_url))):
            raise ArtifactError(f"conflicting candidate identity in artifact {artifact}")
        name_by_url[startup_url] = name
        if name:
            url_by_name[name] = startup_url
        identity = exact_key[:2]
        if identity in seen_identity:
            removed += 1
            continue
        seen_identity.add(identity)
        result.append(candidate)
    return result, removed


def _validate_artifact(path: Path, data: object, *, strict_candidate_identity: bool = True) -> dict:
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("funds"), list):
        raise ArtifactError(f"invalid artifact {path}: expected schema_version 1 and funds list")
    funds = []
    seen = set()
    for fund_index, raw_fund in enumerate(data["funds"], 1):
        if not isinstance(raw_fund, dict) or not isinstance(raw_fund.get("candidates"), list):
            raise ArtifactError(f"invalid fund {fund_index} in {path}")
        for key in ("fund_id", "url", "name"):
            value = raw_fund.get(key)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ArtifactError(f"invalid fund {fund_index} in {path}")
        identity = (raw_fund.get("fund_id") or "", raw_fund.get("url") or "", raw_fund.get("name") or "")
        if identity in seen:
            raise ArtifactError(f"duplicate fund in artifact {path}")
        seen.add(identity)
        candidates = [_candidate(item, path, index) for index, item in enumerate(raw_fund["candidates"], 1)]
        candidates, removed = _deduplicate_candidates(candidates, path,
                                                       strict_identity=strict_candidate_identity)
        funds.append({**raw_fund, "candidates": candidates,
                      "deduplicated_candidates": removed})
    return {**data, "funds": funds}


def _artifact_paths(specs: Iterable[str]) -> list[Path]:
    paths: list[Path] = []
    for spec in specs:
        matches = [Path(item) for item in glob.glob(spec)] if glob.has_magic(spec) else [Path(spec)]
        if not matches:
            raise ArtifactError(f"artifact path/glob has no matches: {spec}")
        paths.extend(matches)
    canonical = [path.expanduser().resolve() for path in paths]
    if len(set(canonical)) != len(canonical):
        raise ArtifactError("duplicate artifact path")
    return sorted(canonical, key=lambda item: str(item))


def load_artifacts(specs: Iterable[str], *, max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
                   strict_candidate_identity: bool = True) -> list[LoadedArtifact]:
    if max_input_bytes <= 0:
        raise ValueError("max_input_bytes must be positive")
    paths = _artifact_paths(specs)
    loaded = []
    digests = set()
    seen_funds = set()
    seen_candidates = set()
    for path in paths:
        if not path.is_file():
            raise ArtifactError(f"artifact is not a file: {path}")
        raw, parsed = _read_json(path, max_input_bytes)
        digest = hashlib.sha256(raw).hexdigest()
        if digest in digests:
            raise ArtifactError(f"duplicate artifact content: {path}")
        digests.add(digest)
        data = _validate_artifact(path, parsed, strict_candidate_identity=strict_candidate_identity)
        for fund in data["funds"]:
            fund_key = (str(fund.get("fund_id") or ""), str(fund.get("url") or ""))
            if not any(fund_key):
                raise ArtifactError(f"invalid fund identity in {path}")
            if fund_key in seen_funds:
                raise ArtifactError(f"duplicate fund across artifacts: {path}")
            seen_funds.add(fund_key)
            for item in fund["candidates"]:
                candidate_key = _normalize_candidate_key(item)[:2]
                if strict_candidate_identity and candidate_key in seen_candidates:
                    raise ArtifactError(f"duplicate candidate across funds/artifacts: {path}")
                seen_candidates.add(candidate_key)
        loaded.append(LoadedArtifact(path, data))
    if not loaded:
        raise ArtifactError("at least one artifact is required")
    return loaded


def _validate_startups(rows: object) -> list[dict]:
    if isinstance(rows, dict):
        rows = rows.get("startups")
    if not isinstance(rows, list):
        raise StartupError("startups JSON must be a list or an object with startups list")
    result = []
    seen_ids = set()
    seen_domains = set()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not isinstance(row.get("id"), (str, int)) or isinstance(row.get("id"), bool) or not str(row.get("id")).strip() or not isinstance(row.get("name"), str):
            raise StartupError(f"invalid startup {index}")
        startup = {key: row.get(key) for key in ("id", "name", "domain")}
        startup["name"] = startup["name"].strip()
        if not startup["name"] or startup["id"] in seen_ids:
            raise StartupError(f"duplicate or invalid startup {index}")
        if startup["domain"] is not None and not isinstance(startup["domain"], str):
            raise StartupError(f"invalid startup {index}")
        domain = (startup.get("domain") or "").strip().casefold().removeprefix("www.")
        if domain and domain in seen_domains:
            raise StartupError(f"duplicate startup domain {domain}")
        seen_ids.add(startup["id"])
        if domain:
            seen_domains.add(domain)
        result.append(startup)
    return sorted(result, key=lambda row: (str(row["id"]), row["name"].casefold(), str(row.get("domain") or "")))


def load_startups_json(path: str | Path | list[dict], *,
                       max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES) -> list[dict]:
    if isinstance(path, list):
        return _validate_startups(path)
    if max_input_bytes <= 0:
        raise ValueError("max_input_bytes must be positive")
    try:
        with Path(path).open("rb") as handle:
            raw = handle.read(max_input_bytes + 1)
        if len(raw) > max_input_bytes:
            raise StartupError(f"startups JSON exceeds max-input-bytes ({max_input_bytes}): {path}")
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise StartupError(f"invalid startups JSON {path}: {exc}") from exc
    return _validate_startups(value)


def load_startups_from_storage() -> list[dict]:
    # Import only the read facade. The facade uses stable id/name/domain pagination.
    from storage import get_compspro_match_rows
    return _validate_startups(get_compspro_match_rows())


def _report(artifacts: list[LoadedArtifact], startups: list[dict], sample_limit: int) -> dict:
    if sample_limit < 0:
        raise ValueError("sample_limit must be non-negative")
    funds = []
    total = {"matched": 0, "needs_review": 0, "unknown": 0, "rejected_candidate": 0}
    deduplicated_candidates = 0
    all_candidates = 0
    for artifact in artifacts:
        for fund in artifact.data["funds"]:
            proposals = propose_matches(fund["candidates"], startups, source_url=fund.get("url"))
            counts = {status: sum(item["status"] == status for item in proposals)
                      for status in total}
            samples = {status: [item for item in proposals if item["status"] == status][:sample_limit]
                       for status in counts}
            for status, count in counts.items():
                total[status] += count
            all_candidates += len(proposals)
            removed = int(fund.get("deduplicated_candidates", 0))
            deduplicated_candidates += removed
            funds.append({"artifact": str(artifact.path), "fund_id": fund.get("fund_id"),
                          "name": fund.get("name"), "url": fund.get("url"),
                          "deduplicated_candidates": removed,
                          "counts": counts, "samples": samples})
    return {"schema_version": 1, "read_only": True,
            "summary": {**total, "funds": len(funds), "candidates": all_candidates,
                        "deduplicated_candidates": deduplicated_candidates},
            "funds": funds}


def _atomic_write(path: Path, report: dict) -> None:
    payload = (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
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
        raise ArtifactError(f"cannot write report {path}: {exc}") from exc
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def match_artifacts(artifact_specs: Iterable[str | Path], *, startups: list[dict], sample_limit: int = 5,
                    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES) -> dict:
    return _report(load_artifacts((str(path) for path in artifact_specs), max_input_bytes=max_input_bytes),
                   _validate_startups(startups), sample_limit)


def run(artifact_specs: Iterable[str], *, startups_json=None, supabase: bool = False,
        output: str | Path | None = None, sample_limit: int = 5,
        max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES) -> dict:
    if startups_json is not None and supabase:
        raise StartupError("choose --startups-json or --supabase, not both")
    if startups_json is None and not supabase:
        raise StartupError("matching source is required: --startups-json or --supabase")
    paths = _artifact_paths(artifact_specs)
    if output is not None:
        output_path = Path(output).expanduser().resolve()
        if output_path in paths:
            raise ArtifactError(f"output path is also an input artifact: {output_path}")
    startups = (load_startups_json(startups_json, max_input_bytes=max_input_bytes)
                if startups_json is not None else load_startups_from_storage())
    report = match_artifacts(paths, startups=startups, sample_limit=sample_limit,
                             max_input_bytes=max_input_bytes)
    if output is not None:
        _atomic_write(Path(output), report)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Portfolio artifact matcher (read-only)")
    parser.add_argument("artifacts", nargs="+", help="JSON paths or globs produced by portfolio.runner")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--startups-json", help="local startup rows for reproducible offline matching")
    source.add_argument("--supabase", action="store_true", help="read compspro only; no DB writes")
    parser.add_argument("--output", required=True, help="local JSON report, written atomically")
    parser.add_argument("--sample-limit", type=int, default=5)
    parser.add_argument("--max-input-bytes", type=int, default=DEFAULT_MAX_INPUT_BYTES)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run(args.artifacts, startups_json=args.startups_json, supabase=args.supabase,
                     output=args.output, sample_limit=args.sample_limit,
                     max_input_bytes=args.max_input_bytes)
    except (ArtifactError, StartupError, ValueError) as exc:
        print(f"match_runner: {exc}", file=__import__("sys").stderr)
        return 2
    print(json.dumps(report["summary"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
