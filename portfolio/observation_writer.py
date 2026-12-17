"""Guarded writer for an approved portfolio observation dry-run artifact.

The default mode validates the artifact and performs no I/O beyond reading the
local JSON file.  Database mutation is available only with the explicit
``--write`` flag and is limited to idempotent upserts of the
``portfolio_observations`` table.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import portfolio_observations

DEFAULT_BATCH_SIZE = 100
MAX_BATCH_SIZE = 500
DEFAULT_MAX_INPUT_BYTES = 20 * 1024 * 1024
MAX_INPUT_BYTES = 64 * 1024 * 1024
_REPORT_SCHEMA_VERSION = 1
_REPORT_TYPE = "portfolio_observations_dry_run"
_TABLE = "portfolio_observations"
_OBSERVATION_FIELDS = frozenset({
    "observation_key",
    "fund_key",
    "startup_key",
    "presence_status",
    "review_status",
    "source_url",
    "evidence_quote",
    "evidence_hash",
    "first_seen",
    "last_seen",
    "last_checked",
})
_COUNT_FIELDS = frozenset({
    "results",
    "observations",
    "matched",
    "needs_review",
    "unknown",
    "rejected",
    "collision",
})
_STATUS_FIELDS = ("matched", "needs_review", "unknown", "rejected", "collision")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class WriterError(ValueError):
    """The artifact or write parameters are unsafe or malformed."""


class WriterWriteError(RuntimeError):
    """A permitted sidecar write failed."""


def _read_json(path: str | Path, max_input_bytes: int) -> dict[str, Any]:
    if type(max_input_bytes) is not int or not 1 <= max_input_bytes <= MAX_INPUT_BYTES:
        raise WriterError(
            f"max-input-bytes must be a positive integer no greater than {MAX_INPUT_BYTES}"
        )
    input_path = Path(path)
    try:
        with input_path.open("rb") as handle:
            raw = handle.read(max_input_bytes + 1)
        if len(raw) > max_input_bytes:
            raise WriterError(f"input exceeds max-input-bytes ({max_input_bytes})")
        value = json.loads(raw.decode("utf-8"))
    except WriterError:
        raise
    except (OSError, UnicodeError, ValueError, OverflowError, RecursionError, MemoryError) as exc:
        raise WriterError(f"invalid JSON input {input_path}: {exc}") from exc
    if not isinstance(value, dict):
        raise WriterError("dry-run artifact must be a JSON object")
    return value


def _nonnegative_int(value: object, field: str, container: str = "counts") -> int:
    if type(value) is not int or value < 0:
        raise WriterError(f"invalid {container}.{field}")
    return value


def _validate_timestamp(value: object, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise WriterError(f"invalid {field}")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise WriterError(f"invalid {field}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise WriterError(f"invalid {field}: timezone required")


def _validate_samples(samples: object, observations_by_key: dict[str, dict]) -> None:
    if (
        not isinstance(samples, dict)
        or any(not isinstance(status, str) for status in samples)
        or set(samples) != set(_STATUS_FIELDS)
    ):
        raise WriterError("invalid samples schema")
    for status in _STATUS_FIELDS:
        rows = samples[status]
        if not isinstance(rows, list):
            raise WriterError(f"invalid samples.{status}")
        for index, row in enumerate(rows, 1):
            if (
                not isinstance(row, dict)
                or any(not isinstance(field, str) for field in row)
                or set(row) != _OBSERVATION_FIELDS
            ):
                raise WriterError(f"invalid samples.{status}[{index}]")
            key = row["observation_key"]
            if not isinstance(key, str):
                raise WriterError(f"invalid samples.{status}[{index}].observation_key")
            if key not in observations_by_key or observations_by_key[key] != row:
                raise WriterError(f"sample {status}[{index}] is not an observation")


def validate_report(report: object) -> list[dict[str, Any]]:
    """Validate every artifact guard and return exact normalized DB rows."""
    if not isinstance(report, dict):
        raise WriterError("dry-run artifact must be a JSON object")
    if type(report.get("schema_version")) is not int or report["schema_version"] != _REPORT_SCHEMA_VERSION:
        raise WriterError("invalid schema_version")
    if report.get("report_type") != _REPORT_TYPE:
        raise WriterError("invalid report_type")
    if report.get("dry_run") is not True:
        raise WriterError("dry_run must be true")
    if report.get("read_only") is not True:
        raise WriterError("read_only must be true")
    if report.get("db_write") is not False:
        raise WriterError("db_write must be false")
    versions = report.get("artifact_schema_versions")
    if (
        not isinstance(versions, dict)
        or set(versions) != {"detail", "match"}
        or type(versions["detail"]) is not int
        or versions["detail"] != 1
        or type(versions["match"]) is not int
        or versions["match"] != 2
    ):
        raise WriterError("invalid artifact_schema_versions")
    fund_key = report.get("fund_key")
    if not isinstance(fund_key, str) or not fund_key.strip():
        raise WriterError("invalid fund_key")
    checked_at = report.get("checked_at")
    _validate_timestamp(checked_at, "checked_at")

    counts = report.get("counts")
    summary = report.get("summary")
    if not isinstance(counts, dict) or set(counts) != _COUNT_FIELDS:
        raise WriterError("invalid counts schema")
    if not isinstance(summary, dict) or set(summary) != _COUNT_FIELDS:
        raise WriterError("summary does not match counts")
    parsed_counts = {field: _nonnegative_int(counts[field], field) for field in _COUNT_FIELDS}
    parsed_summary = {
        field: _nonnegative_int(summary[field], field, "summary")
        for field in _COUNT_FIELDS
    }
    if parsed_summary != parsed_counts:
        raise WriterError("summary does not match counts")
    if parsed_counts["results"] != parsed_counts["observations"]:
        raise WriterError("counts results and observations differ")
    if sum(parsed_counts[field] for field in _STATUS_FIELDS) != parsed_counts["results"]:
        raise WriterError("counts status totals do not match results")

    raw_observations = report.get("observations")
    if not isinstance(raw_observations, list):
        raise WriterError("observations list is required")
    if len(raw_observations) != parsed_counts["observations"]:
        raise WriterError("counts.observations does not match observations")

    normalized: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(raw_observations, 1):
        if not isinstance(row, dict) or set(row) != _OBSERVATION_FIELDS:
            raise WriterError(f"observation {index} is not a normalized observation")
        try:
            expected = portfolio_observations.normalize_observation({
                field: row[field]
                for field in _OBSERVATION_FIELDS
                if field not in {"observation_key", "evidence_hash"}
            })
        except (KeyError, TypeError, ValueError) as exc:
            raise WriterError(f"observation {index} is not normalized: {exc}") from exc
        if expected != row:
            raise WriterError(f"observation {index} is not normalized")
        key = row["observation_key"]
        if not isinstance(key, str) or not _SHA256.fullmatch(key):
            raise WriterError(f"invalid observation_key at observation {index}")
        if key in by_key:
            raise WriterError(f"duplicate observation_key: {key}")
        if row["fund_key"] != " ".join(fund_key.split()).casefold():
            raise WriterError(f"observation {index} fund_key differs from report")
        by_key[key] = row
        normalized.append(row)

    _validate_samples(report.get("samples"), by_key)
    return normalized


def _execute_write(query: object) -> object:
    """Use the app's non-retrying write convention, with a test seam."""
    if not hasattr(query, "request"):
        return query.execute()  # type: ignore[attr-defined]
    from storage import _execute

    return _execute(query)


def _default_client() -> object:
    from storage import _client

    return _client()


def upsert_observations(rows: list[dict[str, Any]], *, batch_size: int,
                        client: object | None = None) -> tuple[int, int]:
    """Upsert only the portfolio observation sidecar in bounded batches."""
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or not 1 <= batch_size <= MAX_BATCH_SIZE:
        raise WriterError(f"batch-size must be between 1 and {MAX_BATCH_SIZE}")
    if not rows:
        return 0, 0
    client = _default_client() if client is None else client
    upserted = 0
    batches = 0
    for start in range(0, len(rows), batch_size):
        batch = rows[start:start + batch_size]
        try:
            query = client.table(_TABLE).upsert(batch, on_conflict="observation_key")
            _execute_write(query)
        except Exception as exc:
            raise WriterWriteError(
                f"portfolio_observations upsert failed in batch {batches + 1}: {exc}"
            ) from exc
        upserted += len(batch)
        batches += 1
    return upserted, batches


def run(path: str | Path, *, write: bool = False,
        batch_size: int = DEFAULT_BATCH_SIZE,
        max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
        client: object | None = None) -> dict[str, Any]:
    if not isinstance(write, bool):
        raise WriterError("write must be boolean")
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or not 1 <= batch_size <= MAX_BATCH_SIZE:
        raise WriterError(f"batch-size must be between 1 and {MAX_BATCH_SIZE}")
    rows = validate_report(_read_json(path, max_input_bytes))
    if not write:
        return {
            "validated": len(rows),
            "would_upsert": len(rows),
            "upserted": 0,
            "batches": 0,
            "write": False,
        }
    upserted, batches = upsert_observations(rows, batch_size=batch_size, client=client)
    return {
        "validated": len(rows),
        "would_upsert": len(rows),
        "upserted": upserted,
        "batches": batches,
        "write": True,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate or explicitly upsert a portfolio observation dry-run artifact"
    )
    parser.add_argument("--input", required=True, help="approved portfolio observation dry-run JSON")
    parser.add_argument("--write", action="store_true", help="perform sidecar upserts; default is validation only")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--max-input-bytes", type=int, default=DEFAULT_MAX_INPUT_BYTES)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run(
            args.input,
            write=args.write,
            batch_size=args.batch_size,
            max_input_bytes=args.max_input_bytes,
        )
    except WriterWriteError as exc:
        print(f"portfolio-observation-writer: {exc}", file=sys.stderr)
        return 1
    except (WriterError, OSError, ValueError) as exc:
        print(f"portfolio-observation-writer: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
