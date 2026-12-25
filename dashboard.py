"""Aggregation for the owner-only /admin dashboard (2026-09-04 conversation).

Most numbers here are computed in Python from plain storage.py fetches (table
sizes in the thousands of rows). The exception is api_call_log, which grows by
~100k rows per competitor recompute: its cost aggregates use the service-role
snapshot RPC (migration 059), with the legacy database RPC and then the old
read-every-row path as fallbacks. Migration 059 is intentionally additive and
not required for the Python path.
"""

import logging
from collections import Counter
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import storage
from pricing import MODEL_PRICING_PER_1M_TOKENS, compute_cost_usd

logger = logging.getLogger(__name__)

TOP_SECTORS_LIMIT = 12
RECENT_ADDITIONS_LIMIT = 25
COST_UNAVAILABLE_MESSAGE = "Coût IA indisponible."
PARIS = ZoneInfo("Europe/Paris")

# The api_call_log call types that score competitor candidates, with how many
# rows one candidate costs: the Mistral scorer logs one row per chunk with the
# chunk's size as item_count, the single-question Jev path one row per pair,
# and the default `links` scorer (competitor_link_jev) one row per direction,
# so two per candidate.
CANDIDATE_CALL_TYPES = {"competitor_score": 1, "competitor_score_jev": 1, "competitor_link_jev": 2}


def _effective_cost_usd(row: dict) -> float:
    """Use current known pricing for a row, without inventing a price for unknown models."""
    model = row["model"]
    if model in MODEL_PRICING_PER_1M_TOKENS:
        return compute_cost_usd(model, row["prompt_tokens"], row["completion_tokens"])
    return float(row["cost_usd"] or 0)


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _paris_day(value: str | None) -> str | None:
    ts = _parse_ts(value)
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(PARIS).date().isoformat()


def _pct(part: int, total: int) -> float:
    return round(100 * part / total, 1) if total else 0.0


def get_overview() -> dict:
    total_users = storage.count_users()
    non_owner_users = storage.count_non_owner_users()
    return {
        "total_startups": storage.count_compspro(),
        "total_competitor_links": storage.count_competitors(),
        "total_investor_pages": storage.count_visible_investor_pages(),
        "total_angel_pages": storage.count_visible_angel_pages(),
        "total_users": total_users,
        "non_owner_users": non_owner_users,
    }


def get_completeness() -> dict:
    data = storage.get_data_completeness()
    total = data["total"]
    fields = ["linkedin_url", "logo_url", "flaticon_url", "description", "country", "sub_subsectors", "embedding"]
    return {
        "total": total,
        "fields": [
            {"field": f, "missing": data[f], "missing_pct": _pct(data[f], total)}
            for f in fields
        ],
    }


def get_sector_breakdown() -> list[dict]:
    all_sectors = storage.get_all_compspro_sectors()
    total = len(all_sectors)
    counts = Counter(s for sectors in all_sectors for s in sectors)
    return [
        {"sector": sector, "count": count, "pct": _pct(count, total)}
        for sector, count in counts.most_common(TOP_SECTORS_LIMIT)
    ]


def get_ingestion_health() -> dict:
    rows = storage.get_ingestion_health_rows()
    by_status = Counter(r["status"] for r in rows)
    total = len(rows)
    terminal = by_status.get("done", 0) + by_status.get("error", 0)

    durations = []
    for r in rows:
        if r["status"] != "done":
            continue
        start, end = _parse_ts(r["created_at"]), _parse_ts(r["updated_at"])
        if start and end:
            durations.append((end - start).total_seconds())
    avg_seconds = round(sum(durations) / len(durations), 1) if durations else None

    return {
        "total": total,
        "queued": by_status.get("queued", 0),
        "processing": by_status.get("processing", 0),
        "done": by_status.get("done", 0),
        "error": by_status.get("error", 0),
        "success_rate_pct": _pct(by_status.get("done", 0), terminal),
        "avg_processing_seconds": avg_seconds,
    }


def get_cost_summary(ingestion_ids: list[int] | None = None) -> dict:
    """The cost section. storage.py first reads migration 059's snapshot RPC,
    whose requested-ingestion completion is indexed; it falls back to the legacy
    database aggregate and finally the Python path when migrations are absent.
    """
    agg = storage.get_api_call_log_dashboard(ingestion_ids or [])
    if agg is None:
        return _cost_summary_from_rows(storage.get_api_call_log_rows(), include_timeseries=True)
    return _cost_summary_from_aggregates(agg)


def _bucket(entry: dict) -> dict:
    return {"cost_usd": round(float(entry["cost_usd"] or 0), 4), "calls": int(entry["calls"] or 0),
            "tokens": int(entry["tokens"] or 0)}


PROVIDER_KEYS = ("mistral", "jev", "embeddings", "other")


def _provider_for_model(model: str | None) -> str:
    """Return the stable dashboard provider category for one model name."""
    if model == "mistral-embed":
        return "embeddings"
    if model and model.startswith("mistral-"):
        return "mistral"
    if model and model.startswith("jev-"):
        return "jev"
    return "other"


def _providers_from_models(by_model: dict[str, dict]) -> dict[str, dict]:
    """Aggregate provider buckets from the already-built model aggregates."""
    providers = {
        provider: {"cost_usd": 0.0, "calls": 0, "tokens": 0}
        for provider in PROVIDER_KEYS
    }
    for model, model_bucket in by_model.items():
        provider_bucket = providers[_provider_for_model(model)]
        provider_bucket["cost_usd"] += model_bucket["cost_usd"]
        provider_bucket["calls"] += model_bucket["calls"]
        provider_bucket["tokens"] += model_bucket["tokens"]
    return {
        provider: {**bucket, "cost_usd": round(bucket["cost_usd"], 4)}
        for provider, bucket in providers.items()
    }


def _total_cost_from_providers(by_provider: dict[str, dict]) -> float:
    """Keep total_cost_usd equal to the displayed provider buckets after rounding."""
    return round(sum(bucket["cost_usd"] for bucket in by_provider.values()), 4)


def _series_from_aggregate(agg: dict) -> dict[str, list[dict]]:
    """Normalize migration 050's Paris-localized daily series."""
    models = [
        {"day": str(e["day"])[:10], "model": e["model"], "cost_usd": round(float(e["cost_usd"] or 0), 4),
         "calls": int(e["calls"] or 0), "tokens": int(e["tokens"] or 0)}
        for e in (agg.get("cost_by_day_model") or [])
    ]
    call_types = [
        {"day": str(e["day"])[:10], "call_type": e["call_type"], "cost_usd": round(float(e["cost_usd"] or 0), 4),
         "calls": int(e["calls"] or 0)}
        for e in (agg.get("cost_by_day_call_type") or [])
    ]
    daily_summary = [
        {
            "day": str(e["day"])[:10],
            "cost_usd": round(float(e["cost_usd"] or 0), 4),
            "calls": int(e["calls"] or 0),
            "tokens": int(e["tokens"] or 0),
        }
        for e in (agg.get("cost_by_day_summary") or [])
    ]
    ingestion_pairs = {
        (str(e["day"])[:10], int(e["ingestion_id"]))
        for e in (agg.get("cost_by_day_ingestion") or [])
        if e.get("ingestion_id") is not None
    }
    return {
        "cost_by_day_model": sorted(models, key=lambda e: (e["day"], e["model"])),
        "cost_by_day_call_type": sorted(call_types, key=lambda e: (e["day"], e["call_type"])),
        "cost_by_day_summary": sorted(daily_summary, key=lambda e: e["day"]),
        "cost_by_day_ingestion": [
            {"day": day, "ingestion_id": ingestion_id}
            for day, ingestion_id in sorted(ingestion_pairs)
        ],
    }


def _cost_summary_from_aggregates(agg: dict) -> dict:
    """Shape from the RPC (migration 049). It cannot reprice an older RPC
    response because that response contains no prompt/output fields.
    """
    per_ingestion_cost: dict[int, float] = {}
    per_ingestion_candidates: dict[int, float] = {}
    for p in agg.get("per_ingestion") or []:
        qid = p["id"]
        per_ingestion_cost[qid] = per_ingestion_cost.get(qid, 0.0) + float(p["cost_usd"] or 0)
        rows_per_candidate = CANDIDATE_CALL_TYPES.get(p["call_type"])
        if rows_per_candidate and p["item_count"]:
            per_ingestion_candidates[qid] = per_ingestion_candidates.get(qid, 0) + p["item_count"] / rows_per_candidate
    per_ingestion_candidates = {qid: round(n) for qid, n in per_ingestion_candidates.items()}

    attributed = int(agg.get("attributed_ingestions") or 0)
    avg_cost_per_startup = (round(float(agg.get("attributed_cost_usd") or 0) / attributed, 4)
                            if attributed else None)
    by_day = sorted((str(d["day"])[:10], float(d["cost_usd"] or 0)) for d in agg.get("by_day") or [])[-14:]
    by_model = {e["key"]: _bucket(e) for e in sorted(agg.get("by_model") or [], key=lambda e: e["key"])}
    by_provider = _providers_from_models(by_model)
    result = {
        "total_cost_usd": _total_cost_from_providers(by_provider),
        "total_tokens": int(agg.get("total_tokens") or 0),
        "total_calls": int(agg.get("total_calls") or 0),
        "avg_cost_per_startup_usd": avg_cost_per_startup,
        "by_call_type": {e["key"]: _bucket(e) for e in sorted(agg.get("by_call_type") or [], key=lambda e: e["key"])},
        "by_model": by_model,
        "by_provider": by_provider,
        "cost_by_day": [{"day": day, "cost_usd": round(cost, 4)} for day, cost in by_day],
        "_per_ingestion_cost": per_ingestion_cost,
        "_per_ingestion_candidates": per_ingestion_candidates,
    }
    if any(key in agg for key in ("cost_by_day_model", "cost_by_day_call_type", "cost_by_day_summary")):
        result.update(_series_from_aggregate(agg))
    return result


def _timeseries_from_rows(effective_rows: list[tuple[dict, float]]) -> dict[str, list[dict]]:
    by_model: dict[tuple[str, str], dict] = {}
    by_call_type: dict[tuple[str, str], dict] = {}
    by_day: dict[str, dict] = {}
    ingestion_pairs: set[tuple[str, int]] = set()
    for row, effective_cost in effective_rows:
        day = _paris_day(row.get("created_at"))
        if day is None:
            continue
        model_key = (day, row["model"])
        model_entry = by_model.setdefault(model_key, {"cost_usd": 0.0, "calls": 0, "tokens": 0})
        model_entry["cost_usd"] += effective_cost
        model_entry["calls"] += row.get("call_count", 1)
        model_entry["tokens"] += row["prompt_tokens"] + row["completion_tokens"]
        type_key = (day, row["call_type"])
        type_entry = by_call_type.setdefault(type_key, {"cost_usd": 0.0, "calls": 0})
        type_entry["cost_usd"] += effective_cost
        type_entry["calls"] += row.get("call_count", 1)
        day_entry = by_day.setdefault(day, {"cost_usd": 0.0, "calls": 0, "tokens": 0})
        day_entry["cost_usd"] += effective_cost
        day_entry["calls"] += row.get("call_count", 1)
        day_entry["tokens"] += row["prompt_tokens"] + row["completion_tokens"]
        ingestion_id = row.get("ingestion_queue_id")
        if ingestion_id is not None:
            ingestion_pairs.add((day, int(ingestion_id)))
    return {
        "cost_by_day_model": [
            {"day": day, "model": model, "cost_usd": round(v["cost_usd"], 4), "calls": v["calls"], "tokens": v["tokens"]}
            for (day, model), v in sorted(by_model.items())
        ],
        "cost_by_day_call_type": [
            {"day": day, "call_type": call_type, "cost_usd": round(v["cost_usd"], 4), "calls": v["calls"]}
            for (day, call_type), v in sorted(by_call_type.items())
        ],
        "cost_by_day_summary": [
            {"day": day, "cost_usd": round(v["cost_usd"], 4), "calls": v["calls"],
             "tokens": v["tokens"]}
            for day, v in sorted(by_day.items())
        ],
        "cost_by_day_ingestion": [
            {"day": day, "ingestion_id": ingestion_id}
            for day, ingestion_id in sorted(ingestion_pairs)
        ],
    }


def _cost_summary_from_rows(rows: list[dict], *, include_timeseries: bool = False) -> dict:
    """get_cost_summary() computed in Python from every api_call_log row: the
    path used before the dashboard RPC, kept as its fallback."""
    effective_rows = [(r, _effective_cost_usd(r)) for r in rows]
    total_tokens = sum(r["prompt_tokens"] + r["completion_tokens"] for r, _ in effective_rows)

    by_call_type: dict[str, dict] = {}
    by_model: dict[str, dict] = {}
    for r, effective_cost in effective_rows:
        for key, bucket in ((r["call_type"], by_call_type), (r["model"], by_model)):
            entry = bucket.setdefault(key, {"cost_usd": 0.0, "calls": 0, "tokens": 0})
            entry["cost_usd"] += effective_cost
            entry["calls"] += r.get("call_count", 1)
            entry["tokens"] += r["prompt_tokens"] + r["completion_tokens"]

    by_day: dict[str, float] = {}
    for r, effective_cost in effective_rows:
        ts = _parse_ts(r["created_at"])
        if not ts:
            continue
        # Keep the historical compatibility bucket in UTC. The additive
        # series below is the only dashboard output localized to Paris.
        day = ts.date().isoformat()
        by_day[day] = by_day.get(day, 0.0) + effective_cost
    last_14_days = sorted(by_day.items())[-14:]

    per_ingestion_cost: dict[int, float] = {}
    per_ingestion_candidates: dict[int, float] = {}
    for r, effective_cost in effective_rows:
        qid = r["ingestion_queue_id"]
        if qid is None:
            continue
        per_ingestion_cost[qid] = per_ingestion_cost.get(qid, 0.0) + effective_cost
        rows_per_candidate = CANDIDATE_CALL_TYPES.get(r["call_type"])
        if rows_per_candidate and r["item_count"]:
            per_ingestion_candidates[qid] = per_ingestion_candidates.get(qid, 0) + r["item_count"] / rows_per_candidate
    per_ingestion_candidates = {qid: round(n) for qid, n in per_ingestion_candidates.items()}

    attributed_costs = list(per_ingestion_cost.values())
    avg_cost_per_startup = round(sum(attributed_costs) / len(attributed_costs), 4) if attributed_costs else None
    by_model = {k: {**v, "cost_usd": round(v["cost_usd"], 4)} for k, v in sorted(by_model.items())}
    by_provider = _providers_from_models(by_model)

    result = {
        "total_cost_usd": _total_cost_from_providers(by_provider),
        "total_tokens": total_tokens,
        "total_calls": sum(r.get("call_count", 1) for r in rows),
        "avg_cost_per_startup_usd": avg_cost_per_startup,
        "by_call_type": {k: {**v, "cost_usd": round(v["cost_usd"], 4)} for k, v in sorted(by_call_type.items())},
        "by_model": by_model,
        "by_provider": by_provider,
        "cost_by_day": [{"day": day, "cost_usd": round(cost, 4)} for day, cost in last_14_days],
        "_per_ingestion_cost": per_ingestion_cost,
        "_per_ingestion_candidates": per_ingestion_candidates,
    }
    if include_timeseries:
        result.update(_timeseries_from_rows(effective_rows))
    return result


def get_recent_additions(cost_summary: dict, limit: int = 25, rows: list[dict] | None = None) -> list[dict]:
    """cost_summary is get_cost_summary()'s return value -- passed in rather
    than recomputed here so a dashboard page load aggregates api_call_log
    once, not once per section that needs it. rows: the recent ingestions,
    when the caller already read them (get_dashboard() does, to ask
    get_cost_summary() for exactly their figures).
    """
    if rows is None:
        rows = storage.get_recent_done_ingestions(limit)
    ids = [(r["result"] or {}).get("id") for r in rows]
    ids = [i for i in ids if i is not None]
    compspro_by_id = storage.get_compspro_by_ids(ids)
    # Fallback for ingestion_queue rows completed before this deploy, whose
    # stored result has no "id" key yet -- avoids blank sector/logo badges
    # for the handful of rows still in the window right after rollout. Kept
    # name-keyed (get_compspro_by_names' collision caveat) only as a
    # temporary bridge for that legacy data.
    legacy_names = [(r["result"] or {}).get("name") for r in rows if not (r["result"] or {}).get("id")]
    compspro_by_name = storage.get_compspro_by_names([n for n in legacy_names if n])
    users_by_id = storage.get_users_by_ids([r["requested_by_user_id"] for r in rows])

    per_ingestion_cost = cost_summary["_per_ingestion_cost"]
    per_ingestion_candidates = cost_summary["_per_ingestion_candidates"]

    out = []
    for r in rows:
        result = r["result"] or {}
        name = result.get("name")
        cs = compspro_by_id.get(result.get("id")) or compspro_by_name.get(name, {})
        out.append({
            "ingestion_queue_id": r["id"],
            "name": name or r["url"],
            "url": r["url"],
            "sectors": cs.get("sectors") or [],
            "flaticon_url": cs.get("flaticon_url"),
            "favicon_bg": cs.get("favicon_bg"),
            "competitors_found": result.get("competitors_found"),
            "candidates_scored": per_ingestion_candidates.get(r["id"]),
            "cost_usd": round(per_ingestion_cost.get(r["id"], 0.0), 4) if r["id"] in per_ingestion_cost else None,
            "added_by": storage.requester_label(r, users_by_id),
            "completed_at": r["updated_at"],
        })
    return out


def get_recent_failures(limit: int = 100, page: int = 1) -> dict:
    """Return one bounded page of ingestion failures with pagination metadata."""
    payload = storage.get_dashboard_failures(limit=limit, page=page)
    rows = payload["failures"]
    users_by_id = storage.get_users_by_ids([r["requested_by_user_id"] for r in rows])
    return {
        **payload,
        "failures": [
            {
                "ingestion_queue_id": r["id"],
                "url": r["url"],
                "error_message": r["error_message"],
                "added_by": storage.requester_label(r, users_by_id),
                "failed_at": r["updated_at"],
            }
            for r in rows
        ],
    }


def get_dashboard_core() -> dict:
    """Build the dashboard payload without the failures section.

    Migration 048 supplies the three large sections in one SQL aggregate. Its
    absence is the only case that uses the existing Python readers.
    """
    recent_rows = storage.get_recent_done_ingestions(RECENT_ADDITIONS_LIMIT)
    cost_error = None
    try:
        cost = get_cost_summary([r["id"] for r in recent_rows])
    except Exception as exc:
        # Cost is advisory for this page. Keep the recent section usable, but
        # never pretend that an unavailable aggregate is a successful zero.
        logger.warning(
            "dashboard section unavailable",
            extra={"section": "cost", "error_type": type(exc).__name__},
        )
        cost = {"_per_ingestion_cost": {}, "_per_ingestion_candidates": {}}
        cost_error = COST_UNAVAILABLE_MESSAGE
    recent = get_recent_additions(cost, rows=recent_rows)
    cost = {k: v for k, v in cost.items() if not k.startswith("_")}

    content = storage.get_dashboard_content_summary()
    if content is None:
        completeness = get_completeness()
        sectors = get_sector_breakdown()
        ingestion_health = get_ingestion_health()
    else:
        completeness = content["completeness"]
        sectors = content["sectors"]
        ingestion_health = content["ingestion_health"]

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "overview": get_overview(),
        "completeness": completeness,
        "sectors": sectors,
        "ingestion_health": ingestion_health,
        "cost": None if cost_error else cost,
        "recent": recent,
    }
    if cost_error:
        payload["cost_error"] = cost_error
    return payload


def get_dashboard() -> dict:
    """Compatibility wrapper retaining the historical failures list shape."""
    failures = get_recent_failures()
    if isinstance(failures, dict):
        failures = failures["failures"]
    return {**get_dashboard_core(), "failures": failures}
