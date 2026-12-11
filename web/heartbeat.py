"""In-process liveness and progress heartbeats for background loops."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Mapping

import storage

logger = logging.getLogger(__name__)


def _interval_from_environment() -> int:
    try:
        value = int(os.environ.get("HEARTBEAT_INTERVAL_S", "300"))
    except (TypeError, ValueError):
        return 300
    return value if value > 0 else 300


HEARTBEAT_INTERVAL_S = _interval_from_environment()
PROCESS_STARTED_AT = datetime.now(timezone.utc)
MAX_DETAIL_KEYS = 12
MAX_DETAIL_LENGTH = 500
MAX_DETAIL_ITEMS = 8
_states: dict[str, dict[str, Any]] = {}


def _safe_text(value: Any) -> str:
    try:
        text = repr(value)
    except Exception:
        text = "<unserializable>"
    return text[:MAX_DETAIL_LENGTH]


def _json_safe(value: Any, depth: int = 0) -> Any:
    """Make a bounded JSON value without allowing diagnostics to break a loop."""
    if value is None or isinstance(value, (bool, int, str)):
        return value[:MAX_DETAIL_LENGTH] if isinstance(value, str) else value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else _safe_text(value)
    if depth >= 3:
        return _safe_text(value)
    if isinstance(value, Mapping):
        result = {}
        try:
            items = list(value.items())[:MAX_DETAIL_ITEMS]
        except Exception:
            return _safe_text(value)
        for key, item in items:
            try:
                safe_key = str(key)[:100]
            except Exception:
                safe_key = "<unserializable-key>"
            result[safe_key] = _json_safe(item, depth + 1)
        return result
    if isinstance(value, (list, tuple, set, frozenset)):
        try:
            return [_json_safe(item, depth + 1) for item in list(value)[:MAX_DETAIL_ITEMS]]
        except Exception:
            return _safe_text(value)
    return _safe_text(value)


def _safe_details(details: Mapping[str, Any]) -> dict[str, Any]:
    try:
        items = list(details.items())[:MAX_DETAIL_KEYS]
    except Exception:
        return {}
    result = {}
    for key, value in items:
        try:
            safe_key = str(key)[:100]
        except Exception:
            safe_key = "<unserializable-key>"
        result[safe_key] = _json_safe(value)
    try:
        json.dumps(result)
    except Exception:
        return {}
    return result


def note_progress(loop_name: str, **details: Any) -> None:
    """Record a best-effort progress marker; diagnostics never affect the caller."""
    try:
        name = str(loop_name)
        _states[name] = {
            "last_progress_at": datetime.now(timezone.utc),
            "details": _safe_details(details),
        }
    except Exception:
        logger.exception("heartbeat progress note failed for %r", loop_name)


def _enabled_value(enabled: Mapping[str, bool] | Any, name: str) -> bool:
    try:
        value = enabled() if callable(enabled) else enabled.get(name, True)
        return bool(value)
    except Exception:
        logger.exception("heartbeat enabled-state lookup failed for %s", name)
        return False


def _task_map(tasks: Mapping[str, asyncio.Task | None] | Any) -> Mapping[str, asyncio.Task | None]:
    try:
        value = tasks() if callable(tasks) else tasks
        return value or {}
    except Exception:
        logger.exception("heartbeat task lookup failed")
        return {}


def snapshot(
    tasks: Mapping[str, asyncio.Task | None] | Any,
    enabled: Mapping[str, bool] | Any,
) -> list[dict[str, Any]]:
    """Build the rows for one beat without querying any external service."""
    task_map = _task_map(tasks)
    names = set(task_map) | set(_states)
    if isinstance(enabled, Mapping):
        names |= set(enabled)
    now = datetime.now(timezone.utc)
    rows = []
    for loop_name in sorted(names):
        state = _states.get(loop_name, {"last_progress_at": None, "details": {}})
        task = task_map.get(loop_name)
        details = dict(state.get("details") or {})
        if not _enabled_value(enabled, loop_name):
            current_state = "disabled"
        elif task is None or task.done():
            current_state = "dead"
            if task is not None and task.done() and not task.cancelled():
                try:
                    error = task.exception()
                except asyncio.CancelledError:
                    error = None
                except Exception as exc:
                    error = exc
                if error is not None:
                    details["error"] = {"type": type(error).__name__, "message": str(error)}
        else:
            current_state = "running"
        rows.append({
            "loop_name": loop_name,
            "state": current_state,
            "last_beat_at": now,
            "last_progress_at": state.get("last_progress_at"),
            "details": _safe_details(details),
            "process_started_at": PROCESS_STARTED_AT,
        })
    return rows


def _timestamp(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def write(rows: list[dict[str, Any]]) -> None:
    """Upsert one heartbeat snapshot using the app's shared Supabase client."""
    payload = []
    for row in rows:
        item = dict(row)
        for field in ("last_beat_at", "last_progress_at", "process_started_at"):
            item[field] = _timestamp(item.get(field))
        item["details"] = _safe_details(item.get("details") or {})
        payload.append(item)
    storage._client().table("background_heartbeat").upsert(payload, on_conflict="loop_name").execute()


async def heartbeat_loop(get_tasks: Any, enabled: Any, interval_s: float) -> None:
    """Persist an immediate beat, then continue until cancelled."""
    while True:
        try:
            await asyncio.to_thread(write, snapshot(get_tasks, enabled))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("background heartbeat write failed")
        await asyncio.sleep(interval_s)
