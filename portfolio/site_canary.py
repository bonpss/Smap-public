"""Bounded, read-only checks of external websites from a matcher report.

The canary performs at most one GET per selected website. It never follows
links in the returned document, accesses storage, or invokes an LLM.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import net_security

DEFAULT_MAX_INPUT_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_OUTPUT_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True)
class SiteLimits:
    max_bytes: int = 512 * 1024
    max_redirects: int = 4
    max_requests: int = 10
    timeout: float = 15.0


class SiteCanaryError(ValueError):
    """The matcher report or canary limits are malformed."""


class _TitleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_title = False
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() == "title" and not self._in_title:
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._parts.append(data)

    def value(self) -> str | None:
        title = " ".join(" ".join(self._parts).split())
        return title[:512] if title else None


def _read_json(path: Path, max_input_bytes: int) -> object:
    try:
        with path.open("rb") as handle:
            raw = handle.read(max_input_bytes + 1)
        if len(raw) > max_input_bytes:
            raise SiteCanaryError(f"input exceeds max-input-bytes ({max_input_bytes}): {path}")
        return json.loads(raw.decode("utf-8"))
    except SiteCanaryError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SiteCanaryError(f"invalid matcher report {path}: {exc}") from exc


def _required_text(value: object, field: str, index: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SiteCanaryError(f"invalid matcher result {index}: {field} must be a non-empty string")
    return value


def _validate_report(value: object, path: Path) -> list[dict]:
    if not isinstance(value, dict) or value.get("schema_version") != 2:
        raise SiteCanaryError(f"invalid matcher report {path}: expected schema_version 2")
    if value.get("read_only") is not True or not isinstance(value.get("results"), list):
        raise SiteCanaryError(f"invalid matcher report {path}: expected read_only report and results list")

    validated: list[dict] = []
    statuses = {"matched", "needs_review", "rejected", "unknown", "collision"}
    for index, raw in enumerate(value["results"], 1):
        if not isinstance(raw, dict):
            raise SiteCanaryError(f"invalid matcher result {index}: expected object")
        name = _required_text(raw.get("name"), "name", index)
        startup_url = _required_text(raw.get("startup_url"), "startup_url", index)
        status = raw.get("status")
        if not isinstance(status, str) or status not in statuses:
            raise SiteCanaryError(f"invalid matcher result {index}: invalid status")
        website = raw.get("external_website")
        if website is not None and (not isinstance(website, str) or not website.strip()):
            raise SiteCanaryError(f"invalid matcher result {index}: external_website")
        validated.append({
            "name": name,
            "startup_url": startup_url,
            "external_website": website,
            "status": status,
        })
    return validated


# This mirrors the detail matcher boundary: reject parser-tolerated whitespace,
# credentials, malformed authorities, invalid ports, and non-HTTP schemes before
# handing a URL to the shared outbound validator.
def _canonical_http_url(value: object) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("malformed external website URL")
    if any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise ValueError("malformed external website URL")
    try:
        parsed = urlsplit(value)
        if parsed.scheme.casefold() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("malformed external website URL")
        if parsed.username or parsed.password or "@" in parsed.netloc:
            raise ValueError("malformed external website URL")
        host = parsed.hostname
        port = parsed.port
    except (TypeError, UnicodeError, ValueError) as exc:
        raise ValueError("malformed external website URL") from exc
    if not host:
        raise ValueError("malformed external website URL")

    authority = parsed.netloc
    if authority.startswith("["):
        closing = authority.find("]")
        if closing < 0:
            raise ValueError("malformed external website URL")
        suffix = authority[closing + 1:]
        if suffix and not suffix.startswith(":"):
            raise ValueError("malformed external website URL")
        if suffix == ":" or (suffix.startswith(":") and port is None):
            raise ValueError("malformed external website URL")
    elif ":" in authority and (
        authority.count(":") != 1 or authority.endswith(":") or port is None
    ):
        raise ValueError("malformed external website URL")

    try:
        ascii_host = host.encode("idna").decode("ascii").casefold()
    except UnicodeError as exc:
        raise ValueError("malformed external website URL") from exc
    if not ascii_host or len(ascii_host.rstrip(".")) > 253:
        raise ValueError("malformed external website URL")
    labels = ascii_host.rstrip(".").split(".")
    label_pattern = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
    if ":" not in ascii_host and any(not label_pattern.fullmatch(label) for label in labels):
        raise ValueError("malformed external website URL")
    if (parsed.scheme.casefold(), port) in {("http", 80), ("https", 443)}:
        port = None
    netloc = f"[{ascii_host}]" if ":" in ascii_host else ascii_host
    if port is not None:
        netloc += f":{port}"
    return urlunsplit((parsed.scheme.casefold(), netloc, parsed.path or "/", parsed.query, ""))


def _default_fetch(url: str, limits: SiteLimits) -> object:
    response = net_security.safe_get(
        url,
        max_bytes=limits.max_bytes,
        timeout=limits.timeout,
        max_redirects=limits.max_redirects,
        headers={"User-Agent": "SMAP-site-canary/1.0"},
    )
    return response


def _response_field(response: object, field: str, default: object = None) -> object:
    if isinstance(response, dict):
        return response.get(field, default)
    return getattr(response, field, default)


def _title(body: bytes) -> str | None:
    parser = _TitleParser()
    try:
        parser.feed(body.decode("utf-8", "replace"))
        parser.close()
    except (IndexError, UnicodeError, ValueError):
        return None
    return parser.value()


def _atomic_json(path: Path, value: dict, max_output_bytes: int) -> None:
    payload = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if len(payload) > max_output_bytes:
        raise SiteCanaryError(f"max-output-bytes exceeded ({max_output_bytes})")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _valid_limit(value: object, name: str, *, allow_zero: bool = True) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or (value < 0 if allow_zero else value <= 0):
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _new_result(item: dict) -> dict:
    return {
        "name": item["name"],
        "website": item["external_website"],
        "startup_url": item["startup_url"],
        "status": "pending",
        "final_url": None,
        "http_status": None,
        "bytes": 0,
        "redirects": 0,
        "title": None,
        "error": None,
    }


def run(
    input_path: str | Path,
    output_path: str | Path,
    *,
    max_candidates: int = 10,
    max_requests: int | None = None,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    limits: SiteLimits | None = None,
    fetch=None,
) -> dict:
    _valid_limit(max_candidates, "max-candidates")
    _valid_limit(max_input_bytes, "max-input-bytes", allow_zero=False)
    _valid_limit(max_output_bytes, "max-output-bytes", allow_zero=False)
    if max_requests is not None:
        _valid_limit(max_requests, "max-requests")
    limits = limits or SiteLimits()
    _valid_limit(limits.max_bytes, "max-bytes")
    _valid_limit(limits.max_redirects, "max-redirects")
    _valid_limit(limits.max_requests, "max-requests")
    request_budget = limits.max_requests if max_requests is None else max_requests

    input_path = Path(input_path)
    output_path = Path(output_path)
    if input_path.resolve(strict=False) == output_path.resolve(strict=False):
        raise SiteCanaryError("input and output paths must differ")
    items = _validate_report(_read_json(input_path, max_input_bytes), input_path)
    selected = [
        item for item in items
        if item["status"] == "unknown" and item["external_website"] is not None
    ][:max_candidates]

    results = [_new_result(item) for item in selected]
    remaining_bytes = limits.max_bytes
    remaining_requests = request_budget
    remaining_redirects = limits.max_redirects
    redirects_failed = False
    fetch = fetch or _default_fetch

    for result in results:
        if remaining_requests <= 0 or remaining_bytes <= 0 or redirects_failed:
            result["status"] = "budget_exhausted"
            result["error"] = "max-requests or max-bytes exhausted"
            continue

        website = result["website"]
        try:
            url = _canonical_http_url(website)
        except ValueError:
            result["status"] = "unsafe_url"
            result["error"] = "malformed external website URL"
            continue
        try:
            net_security.validate_outbound_url(url)
        except (TypeError, ValueError):
            result["status"] = "unsafe_url"
            result["error"] = "unsafe outbound URL"
            continue

        remaining_requests -= 1
        try:
            response = fetch(
                url,
                SiteLimits(
                    max_bytes=remaining_bytes,
                    max_redirects=remaining_redirects,
                    max_requests=1,
                    timeout=limits.timeout,
                ),
            )
            redirects = _response_field(response, "redirects", 0)
            if isinstance(redirects, bool) or not isinstance(redirects, int) or redirects < 0:
                raise ValueError("invalid redirect count")
            result["redirects"] = redirects
            if redirects > remaining_redirects:
                remaining_redirects = 0
                redirects_failed = True
                result["status"] = "unsafe_url"
                result["error"] = "unsafe redirect"
                continue
            remaining_redirects -= redirects

            body = _response_field(response, "content", _response_field(response, "body", b""))
            if isinstance(body, str):
                body = body.encode("utf-8")
            if not isinstance(body, (bytes, bytearray)):
                raise TypeError("invalid response body")
            consumed = len(body)
            if consumed > remaining_bytes:
                result["bytes"] = remaining_bytes
                remaining_bytes = 0
                result["status"] = "byte_budget_exhausted"
                result["error"] = "max-bytes exceeded"
                continue
            result["bytes"] = consumed
            remaining_bytes -= consumed

            raw_final = _response_field(response, "url", url) or url
            try:
                final_url = _canonical_http_url(raw_final)
                net_security.validate_outbound_url(final_url)
            except (TypeError, ValueError) as exc:
                if isinstance(exc, net_security.UnsafeURLError):
                    result["error"] = "unsafe redirect"
                else:
                    result["error"] = "malformed final URL"
                result["status"] = "unsafe_url"
                if result["redirects"]:
                    redirects_failed = True
                continue
            result["final_url"] = final_url
            status = _response_field(response, "status_code", _response_field(response, "status", None))
            if isinstance(status, bool) or not isinstance(status, int):
                result["status"] = "fetch_error"
                result["error"] = "invalid HTTP status"
                continue
            result["http_status"] = status
            if status != 200:
                result["status"] = "http_error"
                result["error"] = f"HTTP status {status}"
                continue
            result["status"] = "ok"
            result["title"] = _title(bytes(body))
        except Exception as exc:  # noqa: BLE001 - bound one site fetch
            consumed = getattr(exc, "bytes_consumed", 0)
            if isinstance(consumed, int) and not isinstance(consumed, bool) and consumed >= 0:
                charged = min(consumed, remaining_bytes)
                result["bytes"] = charged
                remaining_bytes -= charged

            redirects = getattr(exc, "redirects", 0)
            if isinstance(redirects, int) and not isinstance(redirects, bool) and redirects >= 0:
                result["redirects"] = redirects
                if redirects > remaining_redirects:
                    remaining_redirects = 0
                    redirects_failed = True
                else:
                    remaining_redirects -= redirects
            if isinstance(exc, net_security.UnsafeURLError):
                result["status"] = "unsafe_url"
                result["error"] = "unsafe redirect" if result["redirects"] else "unsafe outbound URL"
                if result["redirects"]:
                    redirects_failed = True
            elif isinstance(exc, ValueError) and str(exc) == "invalid redirect count":
                result["status"] = "fetch_error"
                result["error"] = "invalid redirect count"
            else:
                result["status"] = "fetch_error"
                result["error"] = type(exc).__name__

    report = {
        "schema_version": 1,
        "read_only": True,
        "dry_run": True,
        "selected": len(selected),
        "successful": sum(item["status"] == "ok" for item in results),
        "errors": sum(item["error"] is not None for item in results),
        "bytes": sum(item["bytes"] for item in results),
        "requests": request_budget - remaining_requests,
        "redirects": sum(item["redirects"] for item in results),
        "results": results,
    }
    _atomic_json(output_path, report, max_output_bytes)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Bounded read-only external website canary")
    parser.add_argument("--input", required=True, help="schema v2 portfolio detail match report")
    parser.add_argument("--output", required=True, help="separate local JSON report")
    parser.add_argument("--max-candidates", type=int, default=10)
    parser.add_argument("--max-requests", type=int, default=10)
    parser.add_argument("--max-bytes", type=int, default=512 * 1024)
    parser.add_argument("--max-redirects", type=int, default=4)
    parser.add_argument("--max-input-bytes", type=int, default=DEFAULT_MAX_INPUT_BYTES)
    parser.add_argument("--max-output-bytes", type=int, default=DEFAULT_MAX_OUTPUT_BYTES)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run(
            args.input,
            args.output,
            max_candidates=args.max_candidates,
            max_requests=args.max_requests,
            max_input_bytes=args.max_input_bytes,
            max_output_bytes=args.max_output_bytes,
            limits=SiteLimits(
                max_bytes=args.max_bytes,
                max_redirects=args.max_redirects,
                max_requests=args.max_requests,
            ),
        )
    except (SiteCanaryError, ValueError, OSError) as exc:
        print(f"site-canary: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({key: report[key] for key in (
        "selected", "successful", "errors", "bytes", "requests", "redirects"
    )}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
