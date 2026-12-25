"""Read-only, bounded VPS runner for an explicit VC portfolio scope.

This module has no database, scheduler, LLM, or secret access. It reads a scope,
uses the existing SSRF-safe crawler/parser, and atomically writes one JSON file.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import inspect
import tempfile
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .crawl import CrawlLimits, crawl_portfolio
from .parse import parse_portfolio_page


DEFAULT_MAX_INPUT_BYTES = 1 * 1024 * 1024


class ScopeError(ValueError):
    """The explicit input scope is missing, malformed, or unsafe."""


class RunError(RuntimeError):
    """The run could not produce a valid artifact."""


def _canonical_url(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ScopeError("fund url is required")
    raw = value.strip()
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise ScopeError(f"invalid fund url: {raw}") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ScopeError(f"unsafe fund url: {raw}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ScopeError(f"invalid fund url: {raw}") from exc
    scheme = parsed.scheme.lower()
    if (scheme, port) in {("http", 80), ("https", 443)}:
        port = None
    host = parsed.hostname.lower()
    host_display = f"[{host}]" if ":" in host else host
    netloc = host_display if port is None else f"{host_display}:{port}"
    return urlunsplit((scheme, netloc, parsed.path or "/", parsed.query, ""))


def _record(raw: object, index: int) -> dict[str, object]:
    if not isinstance(raw, dict):
        raise ScopeError(f"fund {index} must be an object")
    url_value = raw.get("urls", raw.get("url", raw.get("portfolio_url", raw.get("start_url"))))
    if isinstance(url_value, str):
        url_values = [item for item in url_value.split(";") if item.strip()]
    elif isinstance(url_value, list):
        url_values = url_value
    else:
        url_values = [url_value]
    urls = [_canonical_url(item) for item in url_values]
    if not urls:
        raise ScopeError(f"fund {index} needs an explicit portfolio URL")
    if len(set(urls)) != len(urls):
        raise ScopeError("duplicate fund URL in scope")
    record: dict[str, str] = {"url": urls[0]}
    if len(urls) > 1 or isinstance(raw.get("urls"), list):
        record["urls"] = urls
    fund_id = raw.get("fund_id", raw.get("id"))
    if fund_id is not None:
        if not isinstance(fund_id, (str, int)) or not str(fund_id).strip():
            raise ScopeError(f"fund {index} has invalid fund_id")
        record["fund_id"] = str(fund_id).strip()
    if raw.get("name") is not None:
        if not isinstance(raw["name"], str) or not raw["name"].strip():
            raise ScopeError(f"fund {index} has invalid name")
        record["name"] = raw["name"].strip()
    return record


class _JSONStream:
    """Incrementally decode one JSON document without buffering its arrays."""

    def __init__(self, handle, max_value_bytes: int):
        self.handle = handle
        self.max_value_bytes = max_value_bytes
        self.decoder = json.JSONDecoder()
        self.buffer = ""
        self.eof = False

    def _fill(self):
        if not self.eof:
            chunk = self.handle.read(64 * 1024)
            if chunk:
                self.buffer += chunk
            else:
                self.eof = True

    def _decode(self):
        while True:
            self.buffer = self.buffer.lstrip()
            try:
                value, end = self.decoder.raw_decode(self.buffer)
            except json.JSONDecodeError:
                if self.eof:
                    raise ScopeError("invalid JSON scope")
                self._fill()
                if len(self.buffer.encode("utf-8")) > self.max_value_bytes:
                    raise ScopeError(f"JSON value exceeds max-input-bytes ({self.max_value_bytes})")
                continue
            if len(self.buffer[:end].encode("utf-8")) > self.max_value_bytes:
                raise ScopeError(f"JSON value exceeds max-input-bytes ({self.max_value_bytes})")
            self.buffer = self.buffer[end:]
            return value

    def _take(self, expected: str):
        self.buffer = self.buffer.lstrip()
        while not self.buffer:
            if self.eof:
                raise ScopeError("invalid JSON scope")
            self._fill()
            self.buffer = self.buffer.lstrip()
        if self.buffer[0] != expected:
            raise ScopeError("invalid JSON scope")
        self.buffer = self.buffer[1:]

    def values(self):
        self.buffer = self.buffer.lstrip()
        self._fill()
        self.buffer = self.buffer.lstrip()
        if self.buffer.startswith("["):
            yield from self._array()
        elif self.buffer.startswith("{"):
            self.buffer = self.buffer[1:]
            found_funds = False
            self.buffer = self.buffer.lstrip()
            if self.buffer.startswith("}"):
                self.buffer = self.buffer[1:]
            else:
                while True:
                    key = self._decode()
                    self._take(":")
                    if key == "funds":
                        if found_funds:
                            raise ScopeError("invalid JSON scope")
                        found_funds = True
                        yield from self._array()
                    else:
                        self._decode()
                    self.buffer = self.buffer.lstrip()
                    if self.buffer.startswith("}"):
                        self.buffer = self.buffer[1:]
                        break
                    self._take(",")
            if not found_funds:
                raise ScopeError("scope must contain a funds list")
        else:
            raise ScopeError("scope must contain a funds list")
        if self.buffer.strip() or not self.eof:
            self._fill()
            if self.buffer.strip():
                raise ScopeError("invalid JSON scope")

    def _array(self):
        self._take("[")
        self.buffer = self.buffer.lstrip()
        if self.buffer.startswith("]"):
            self.buffer = self.buffer[1:]
            return
        while True:
            yield self._decode()
            self.buffer = self.buffer.lstrip()
            if self.buffer.startswith("]"):
                self.buffer = self.buffer[1:]
                return
            self._take(",")


def _bounded_csv_lines(handle, max_input_bytes: int):
    row_bytes = 0
    in_quotes = False
    for line in handle:
        line_bytes = len(line.encode("utf-8"))
        if line_bytes > max_input_bytes:
            raise ScopeError(f"CSV field/row exceeds max-input-bytes ({max_input_bytes})")
        row_bytes += line_bytes
        if row_bytes > max_input_bytes:
            raise ScopeError(f"CSV field/row exceeds max-input-bytes ({max_input_bytes})")
        position = 0
        while position < len(line):
            if line[position] == '"':
                if position + 1 < len(line) and line[position + 1] == '"':
                    position += 2
                    continue
                in_quotes = not in_quotes
            position += 1
        yield line
        if not in_quotes:
            row_bytes = 0


def _iter_scope_values(path: Path, max_input_bytes: int):
    if path.suffix.lower() == ".csv":
        handle = path.open(newline="", encoding="utf-8")
        previous_field_limit = csv.field_size_limit(max_input_bytes)
        try:
            reader = csv.DictReader(_bounded_csv_lines(handle, max_input_bytes))
            headers = reader.fieldnames
            if not headers:
                raise ScopeError("CSV scope must have a header")
            if not {"url", "portfolio_url", "start_url"}.intersection(headers):
                raise ScopeError("CSV scope must have a portfolio URL column")
            for row in reader:
                row_size = sum(len(str(value or "").encode("utf-8")) for value in row.values())
                if row_size > max_input_bytes:
                    raise ScopeError(f"CSV field/row exceeds max-input-bytes ({max_input_bytes})")
                yield row
        except csv.Error as exc:
            raise ScopeError(f"invalid CSV scope: {exc}") from exc
        finally:
            csv.field_size_limit(previous_field_limit)
            handle.close()
        return
    with path.open(encoding="utf-8") as handle:
        yield from _JSONStream(handle, max_input_bytes).values()


def load_scope(path: str | Path, *, max_funds: int = 100,
               max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES) -> list[dict[str, str]]:
    """Stream, normalize, and validate a JSON/CSV scope up to ``max_funds``."""
    path = Path(path)
    if max_funds <= 0:
        raise ValueError("max_funds must be positive")
    if max_input_bytes <= 0:
        raise ValueError("max_input_bytes must be positive")
    try:
        raw_funds = _iter_scope_values(path, max_input_bytes)
        return _validate_scope(raw_funds, max_funds=max_funds)
    except FileNotFoundError as exc:
        raise ScopeError(f"scope not found: {path}") from exc
    except (OSError, UnicodeError, json.JSONDecodeError, csv.Error) as exc:
        raise ScopeError(f"cannot read scope: {path}") from exc


def _validate_scope(raw_funds, *, max_funds: int | None = None) -> list[dict[str, str]]:
    """Normalize entries in order, checking duplicates before returning."""
    funds = []
    urls = set()
    for index, row in enumerate(raw_funds, 1):
        if max_funds is not None and index > max_funds:
            raise ScopeError(f"scope exceeds max-funds; max-funds is {max_funds}")
        fund = _record(row, index)
        fund_urls = fund.get("urls", [fund["url"]])
        if any(url in urls for url in fund_urls):
            raise ScopeError("duplicate fund URL in scope")
        urls.update(fund_urls)
        funds.append(fund)
    return funds


def _candidate(entry: object) -> dict[str, object] | None:
    if not isinstance(entry, dict):
        return None
    result = {}
    url_only = entry.get("url_only") is True and entry.get("name") is None
    if entry.get("url_only") is not None and not url_only:
        return None
    for key in ("startup_url", "evidence_quote") if url_only else ("name", "startup_url", "evidence_quote"):
        value = entry.get(key)
        if not isinstance(value, str) or not value.strip():
            return None
        result[key] = value.strip()
    if url_only:
        result.update(name=None, url_only=True)
    return result


def _atomic_json(path: Path, value: dict, max_bytes: int) -> None:
    payload = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if len(payload) > max_bytes:
        raise RunError(f"artifact exceeds max bytes ({max_bytes})")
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
        raise RunError(f"cannot write artifact {path}: {exc}") from exc
    except Exception:
        raise
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


_EXPECTED_CRAWL_OR_PARSE_ERRORS = (ConnectionError, OSError, TimeoutError, TypeError, UnicodeError, ValueError)


def run(scope_path: str | Path | list[dict], output_path: str | Path, *, max_funds: int = 100,
        max_candidates: int = 1000, max_artifact_bytes: int = 5 * 1024 * 1024,
        max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
        limits: CrawlLimits | None = None, fetch=None) -> dict:
    if max_funds <= 0 or max_candidates < 0 or max_artifact_bytes <= 0 or max_input_bytes <= 0:
        raise ValueError("runner limits must be positive (max_candidates may be zero)")
    funds = (_validate_scope(scope_path, max_funds=max_funds) if isinstance(scope_path, list)
             else load_scope(scope_path, max_funds=max_funds, max_input_bytes=max_input_bytes))
    limits = limits or CrawlLimits()
    if min(limits.max_pages, limits.max_depth, limits.max_bytes,
           limits.max_redirects, limits.max_requests) < 0:
        raise ValueError("crawl limits must be non-negative")
    diagnostics = []
    candidate_count = 0
    unexpected_errors = []
    for fund in funds:
        remaining_pages = limits.max_pages
        remaining_bytes = limits.max_bytes
        remaining_requests = limits.max_requests
        remaining_redirects = limits.max_redirects
        errors = []
        candidates = []
        seen_candidates = set()
        pages_succeeded = 0
        attempts = 0
        for explicit_url in fund.get("urls", [fund["url"]]):
            if remaining_pages <= 0 or remaining_bytes <= 0 or remaining_requests <= 0:
                # This specific scope-guess was never even attempted (fund-wide budget
                # already spent on earlier guesses in the list) -- distinct from crawl.py's
                # own BudgetExhausted (mid-pagination, inside a single URL's own crawl),
                # which stays hard below since it means a real listing was genuinely cut short.
                errors.append({"url": explicit_url, "error": "BudgetExhausted", "guess_skipped": True})
                continue
            try:
                crawl_limits = replace(
                    limits, max_pages=remaining_pages, max_bytes=remaining_bytes,
                    max_requests=remaining_requests, max_redirects=remaining_redirects,
                )
                crawl_kwargs = {"limits": crawl_limits, "discover_paths": False}
                if fetch is not None:
                    crawl_kwargs["fetch"] = fetch
                if "discover_paths" not in inspect.signature(crawl_portfolio).parameters:
                    raise RunError("crawler lacks explicit-scope mode")
                crawled = crawl_portfolio(explicit_url, **crawl_kwargs)
                errors.extend(crawled.errors)
                pages_succeeded += len(crawled.pages)
                attempts += len(crawled.visited)
                remaining_pages -= len(crawled.visited)
                request_used = getattr(crawled, "requests_used", 0)
                if not request_used and crawled.visited:
                    request_used = len(crawled.visited)
                remaining_requests -= request_used
                remaining_redirects -= getattr(crawled, "redirects_used", 0)
                bytes_used = getattr(crawled, "bytes_used", 0)
                if not bytes_used:
                    bytes_used = sum(len(page.get("body", b"")) for page in crawled.pages)
                remaining_bytes -= bytes_used
                for page in crawled.pages:
                    try:
                        for entry in parse_portfolio_page(page["body"], page["url"]):
                            item = _candidate(entry)
                            key = (item.get("name"), item["startup_url"], item["evidence_quote"]) if item is not None else None
                            if item is not None and key not in seen_candidates and candidate_count < max_candidates:
                                seen_candidates.add(key)
                                candidates.append(item)
                                candidate_count += 1
                    except _EXPECTED_CRAWL_OR_PARSE_ERRORS as exc:
                        errors.append({"url": page.get("url", explicit_url), "error": type(exc).__name__})
                    except Exception as exc:
                        errors.append({"url": page.get("url", explicit_url), "error": type(exc).__name__})
                        unexpected_errors.append(exc)
            except RunError:
                raise
            except _EXPECTED_CRAWL_OR_PARSE_ERRORS as exc:
                errors.append({"url": explicit_url, "error": type(exc).__name__})
            except Exception as exc:
                errors.append({"url": explicit_url, "error": type(exc).__name__})
                unexpected_errors.append(exc)
        item = dict(fund)
        # A bare {"url", "status": 404} entry means one of several speculatively guessed
        # listing paths (see _portfolio_scope_urls) simply doesn't exist on this site -- normal
        # and expected now that several paths are probed per fund, not a real fetch/parse
        # failure. Only a "hard" error (anything carrying an "error" key, or a non-404 status)
        # should demote the fund's status; 404-only noise stays in `errors` for visibility but
        # doesn't block "ok". A "BudgetExhausted" entry on a LATER guess, once an earlier guess
        # in this same fund's url list already produced real pages, is the same kind of
        # soft/expected noise: the fund's real listing was already found and parsed, the
        # remaining guesses were simply never worth spending the rest of the budget on (e.g.
        # alphastar.capital: venture/ succeeds with 19 real candidates, root is then a
        # redundant fallback that runs out of its now-shared budget -- that must not demote
        # a fund that already has real candidates to "partial" and block the whole queue write).
        hard_errors = [e for e in errors
                       if ("error" in e or e.get("status") != 404)
                       and not (e.get("guess_skipped") and pages_succeeded)]
        item.update({"fetch_attempts": attempts, "successful_pages": pages_succeeded,
                     "pages_succeeded": pages_succeeded,
                     "status": "ok" if pages_succeeded and not hard_errors else ("partial" if pages_succeeded else "error"),
                     "errors": errors, "parsed_candidates": len(candidates),
                     "candidate_samples": [{"name": x["name"], "url": x["startup_url"],
                                            **({"url_only": True} if x.get("url_only") else {})} for x in candidates],
                     "candidates": candidates})
        diagnostics.append(item)

    summary = {
        "funds": len(diagnostics),
        "funds_succeeded": sum(item["pages_succeeded"] > 0 for item in diagnostics),
        "funds_failed": sum(item["pages_succeeded"] == 0 for item in diagnostics),
        "fetch_attempts": sum(item["fetch_attempts"] for item in diagnostics),
        "pages_succeeded": sum(item["pages_succeeded"] for item in diagnostics),
        "candidates": candidate_count,
    }
    if diagnostics and summary["funds_succeeded"] == 0:
        failures = []
        for item in diagnostics[:5]:
            reasons = [str(error.get("error") or error.get("status") or "unknown")
                       for error in item.get("errors", [])[:3]]
            failures.append(f"{item.get('name') or item.get('fund_id') or 'fund'}: {', '.join(reasons) or 'unknown'}")
        raise RunError(f"all funds failed ({'; '.join(failures)[:256]})")
    artifact = {"schema_version": 1, "summary": summary, "funds": diagnostics}
    if unexpected_errors:
        _atomic_json(Path(output_path), artifact, max_artifact_bytes)
        raise RunError(f"unexpected runner error: {type(unexpected_errors[0]).__name__}")
    _atomic_json(Path(output_path), artifact, max_artifact_bytes)
    return artifact


class _RefuseWrite(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        parser.error("--write-db is refused: this runner is read-only and has no database access")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read-only bounded VC portfolio crawler")
    parser.add_argument("--scope", required=True, help="explicit .json or .csv fund scope")
    parser.add_argument("--output", required=True, help="local JSON artifact path")
    parser.add_argument("--max-funds", type=int, default=100)
    parser.add_argument("--max-candidates", type=int, default=1000)
    parser.add_argument("--max-artifact-bytes", type=int, default=5 * 1024 * 1024)
    parser.add_argument("--max-input-bytes", type=int, default=DEFAULT_MAX_INPUT_BYTES)
    parser.add_argument("--max-pages", type=int, default=8)
    parser.add_argument("--max-depth", type=int, default=2)
    parser.add_argument("--max-bytes", type=int, default=512 * 1024)
    parser.add_argument("--max-redirects", type=int, default=4)
    parser.add_argument("--max-requests", type=int, default=64)
    parser.add_argument("--write-db", action=_RefuseWrite, nargs=0, help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.write_db:
        parser.error("--write-db is refused: this runner is read-only and has no database access")
    try:
        artifact = run(args.scope, args.output, max_funds=args.max_funds,
                       max_candidates=args.max_candidates, max_artifact_bytes=args.max_artifact_bytes,
                       max_input_bytes=args.max_input_bytes,
                       limits=CrawlLimits(args.max_pages, args.max_depth, args.max_bytes,
                                          args.max_redirects, args.max_requests))
    except (ScopeError, RunError, ValueError) as exc:
        print(f"runner: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(artifact["summary"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
