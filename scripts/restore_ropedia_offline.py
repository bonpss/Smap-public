#!/usr/bin/env python3
"""Restore the frozen Ropedia case into a local SQLite funding store.

This is deliberately offline: it imports the literal regression fixture, runs the
postprocessor, and writes only the SQLite path supplied by --db. It never imports
Supabase/publish code and never contacts the network.

Example:
  python scripts/restore_ropedia_offline.py --db /tmp/ropedia-restored.db \
      --result /tmp/ropedia-result.json
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_ropedia_regression import _case  # noqa: E402
from funding import store  # noqa: E402
from funding.postprocess import post_one  # noqa: E402

REAL_ROPEDIA_STARTUP_ID = "03e53183-d6a3-405c-a178-5bee5164f6bb"
REAL_ROPEDIA_NAME = "Ropedia"
REAL_ROPEDIA_DOMAIN = "ropedia.com"
EXPECTED_ROPEDIA_DATES = {8_000_000: "2026-03-16", 22_000_000: "2026-07-23"}


def _real_ropedia_case():
    """Return the frozen case rewritten for the live Ropedia startup row.

    The regression fixture intentionally uses a throwaway id.  Never let that
    fixture id reach the local store: the offline restore must exercise the
    same startup identity that the publisher targets.
    """
    raw, extraction_result, doc = _case()
    source_row = doc["row"]
    if (source_row.get("name"), source_row.get("domain")) != (REAL_ROPEDIA_NAME, REAL_ROPEDIA_DOMAIN):
        raise ValueError("Ropedia fixture identity changed; refusing restore")
    row = {**source_row, "id": REAL_ROPEDIA_STARTUP_ID}
    doc = {**doc, "row": row}
    extraction_result = {**extraction_result, "row": row}
    return raw, extraction_result, doc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="local SQLite destination; existing data is updated idempotently")
    parser.add_argument("--result", help="optional JSON result snapshot")
    args = parser.parse_args(argv)

    _raw, extraction_result, doc = _real_ropedia_case()
    result = post_one(extraction_result, doc)
    actual_dates = {round_["amount"]: round_["announced_date"] for round_ in result["funding_rounds"]}
    if actual_dates != EXPECTED_ROPEDIA_DATES:
        raise RuntimeError(f"unexpected Ropedia round dates: {actual_dates!r}")
    row = doc["row"]
    conn = store.connect(args.db)
    try:
        store.store_result(conn, row, result, full=True)
        conn.commit()
        counts = {
            "active_rounds": conn.execute(
                "select count(*) from funding_rounds where startup_id=? and retracted_at is null", (row["id"],)
            ).fetchone()[0],
            "sources": conn.execute("select count(*) from funding_sources").fetchone()[0],
        }
    finally:
        conn.close()
    if args.result:
        Path(args.result).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"db": args.db, "startup": row["name"], **counts}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
