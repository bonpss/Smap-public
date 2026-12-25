"""Offline, reproducible cost-dashboard measurement on the existing test fixture.

This intentionally does not connect to Supabase. ``db_queries`` is therefore
reported as zero, while ``rows_read`` is the fixture row count; it is a local
algorithm/JSON-size comparison, not a production benchmark.
"""
import importlib.util
import json
import pathlib
import sys
import timeit

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import dashboard

spec = importlib.util.spec_from_file_location("dashboard_fixture", ROOT / "tests" / "test_dashboard.py")
fixture_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture_module)
rows = fixture_module.fixture_rows()

legacy = dashboard._cost_summary_from_rows(rows)
with_series = dashboard._cost_summary_from_rows(rows, include_timeseries=True)
legacy_json = json.dumps({k: v for k, v in legacy.items() if not k.startswith("_")}, separators=(",", ":"))
series_json = json.dumps({k: v for k, v in with_series.items() if not k.startswith("_")}, separators=(",", ":"))
legacy_seconds = timeit.timeit(lambda: dashboard._cost_summary_from_rows(rows), number=100) / 100
series_seconds = timeit.timeit(lambda: dashboard._cost_summary_from_rows(rows, include_timeseries=True), number=100) / 100

print(json.dumps({
    "fixture": "tests/test_dashboard.py::fixture_rows",
    "rows_read": len(rows),
    "db_queries": 0,
    "legacy_seconds_per_run": round(legacy_seconds, 7),
    "series_seconds_per_run": round(series_seconds, 7),
    "legacy_public_json_bytes": len(legacy_json.encode()),
    "series_public_json_bytes": len(series_json.encode()),
    "series_daily_model_rows": len(with_series["cost_by_day_model"]),
    "series_daily_call_type_rows": len(with_series["cost_by_day_call_type"]),
}, indent=2))
