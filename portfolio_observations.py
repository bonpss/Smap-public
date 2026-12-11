"""Pure contract and normalization helpers for VC portfolio observations.

This module deliberately has no network, model, or database dependency. It turns one
source observation into a stable, bounded payload suitable for a later sidecar writer.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from urllib.parse import SplitResult, urlsplit, urlunsplit

MAX_EVIDENCE_CHARS = 2000
MAX_IDENTITY_CHARS = 500
PRESENCE_STATUSES = frozenset({"observed", "absent", "not_observed"})
REVIEW_STATUSES = frozenset({"unreviewed", "reviewed", "accepted", "rejected"})


def _text(value: object, field: str, *, max_chars: int = MAX_IDENTITY_CHARS) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} doit être un texte")
    value = " ".join(value.split())
    if not value:
        raise ValueError(f"{field} ne peut pas être vide")
    if len(value) > max_chars:
        raise ValueError(f"{field} dépasse {max_chars} caractères")
    return value


def _identity(value: object, field: str) -> str:
    return _text(value, field).casefold()


def _canonical_url(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ValueError("source_url doit être un texte non vide")
    if any(char.isspace() or ord(char) < 0x20 for char in value):
        raise ValueError("source_url contient des espaces ou caractères de contrôle")
    if re.search(r"%(?![0-9A-Fa-f]{2})", value):
        raise ValueError("source_url contient un encodage invalide")
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise ValueError("source_url invalide") from exc
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise ValueError("source_url doit être une URL HTTP(S)")
    if parts.username or parts.password:
        raise ValueError("source_url avec identifiants interdite")
    host = parts.hostname.casefold()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("source_url contient un port invalide") from exc
    default_port = (parts.scheme.lower() == "http" and port == 80) or (
        parts.scheme.lower() == "https" and port == 443
    )
    netloc = host if port is None or default_port else f"{host}:{port}"
    path = _remove_dot_segments(_normalize_percent_encoding(parts.path or "/"))
    query = _normalize_percent_encoding(parts.query)
    return urlunsplit(SplitResult(parts.scheme.lower(), netloc, path, query, ""))


_UNRESERVED = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~")


def _normalize_percent_encoding(value: str) -> str:
    output = []
    index = 0
    while index < len(value):
        if value[index] == "%":
            byte = int(value[index + 1:index + 3], 16)
            char = chr(byte)
            output.append(char if char in _UNRESERVED else f"%{value[index + 1:index + 3].upper()}")
            index += 3
        else:
            output.append(value[index])
            index += 1
    return "".join(output)


def _remove_dot_segments(path: str) -> str:
    segments = []
    for segment in path.split("/"):
        if segment == ".":
            continue
        if segment == "..":
            if segments and segments[-1] not in ("", ".."):
                segments.pop()
            continue
        segments.append(segment)
    return "/".join(segments)


def _timestamp(value: object, field: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{field} invalide") from exc
    else:
        raise ValueError(f"{field} doit être un timestamp")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} doit porter un timezone")
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    timespec = "microseconds" if value.microsecond else "seconds"
    return value.isoformat(timespec=timespec).replace("+00:00", "Z")


def normalize_observation(raw: dict) -> dict:
    """Validate and normalize one observation without performing any I/O.

    ``absent`` means an explicit negative portfolio observation and
    ``not_observed`` means that the source did not establish presence. Neither
    status is an acquisition or exit signal; no exit field is produced.
    """
    if not isinstance(raw, dict):
        raise ValueError("observation doit être un objet")
    fund_key = _identity(raw.get("fund_key"), "fund_key")
    startup_key = _identity(raw.get("startup_key"), "startup_key")
    presence_status = raw.get("presence_status")
    if presence_status not in PRESENCE_STATUSES:
        raise ValueError("presence_status invalide")
    review_status = raw.get("review_status")
    if review_status not in REVIEW_STATUSES:
        raise ValueError("review_status invalide")
    source_url = _canonical_url(raw.get("source_url"))
    evidence_quote = raw.get("evidence_quote")
    if not isinstance(evidence_quote, str):
        raise ValueError("preuve doit être un texte")
    if not evidence_quote.strip():
        raise ValueError("preuve ne peut pas être vide")
    if len(evidence_quote) > MAX_EVIDENCE_CHARS:
        raise ValueError(f"preuve dépasse {MAX_EVIDENCE_CHARS} caractères")
    first_seen = _timestamp(raw.get("first_seen"), "first_seen")
    last_seen = _timestamp(raw.get("last_seen"), "last_seen")
    last_checked = _timestamp(raw.get("last_checked"), "last_checked")
    if not first_seen <= last_seen <= last_checked:
        raise ValueError("chronologie first_seen/last_seen/last_checked invalide")

    key_material = "\0".join((fund_key, startup_key, presence_status, source_url))
    observation_key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()
    return {
        "observation_key": observation_key,
        "fund_key": fund_key,
        "startup_key": startup_key,
        "presence_status": presence_status,
        "review_status": review_status,
        "source_url": source_url,
        "evidence_quote": evidence_quote,
        "evidence_hash": hashlib.sha256(evidence_quote.encode("utf-8")).hexdigest(),
        "first_seen": _iso(first_seen),
        "last_seen": _iso(last_seen),
        "last_checked": _iso(last_checked),
    }
