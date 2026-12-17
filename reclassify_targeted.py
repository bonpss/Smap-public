"""Targeted v3 reclassification: rerun Jev's classification (pipeline_v3.classify_v3,
the one extractor.extract() uses on ingestion) on chosen compspro rows, from their
STORED name + description (no scraping, no Mistral). For rows already on v3 whose
taxonomy was edited since. Dry run by default; the dry run itself pays Jev.

  # dry run on two subsectors (artifact: reclassify_targeted.jsonl)
  python reclassify_targeted.py --subsector "Vertical SaaS" --subsector "Data Infrastructure"
  # dry run on a list of compspro ids (one per line), capped
  python reclassify_targeted.py --ids ids.txt --limit 20
  # apply the reviewed dry run, without paying Jev again (preferred)
  python reclassify_targeted.py --apply --from-artifact reclassify_targeted.jsonl
  # classify and write in one go (pays Jev; no review)
  python reclassify_targeted.py --ids ids.txt --apply --yes

--apply writes only the classification columns ingestion writes (extractor._V3_KEYS labels + taxonomy_version),
by exact id, only for changed rows; it skips rows the owner locked (manual_fields) and rows whose labels no
longer match the artifact's "old" (drifted since the dry run). Competitor links are NOT recomputed.
"""
import argparse
import contextvars
import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv

import pipeline_v3
from extractor import _V3_KEYS
from pipeline_v3 import classify_v3
from storage import CURRENT_API_CALL_CONTEXT, _client, _execute, _select_compspro_with_lock, is_admitted, locked_fields

load_dotenv()

COST_PER_STARTUP = 0.0005  # USD, a full v3 classification (all Jev steps)
CONFIRM_ABOVE = 50
# The *_confidences keys are not compspro columns (save_startup drops them): only the labels are read,
# compared ("changed", drift check) and written.
LABELS = tuple(k for k in _V3_KEYS if not k.endswith("_confidences"))
WRITTEN = (*LABELS, "taxonomy_version")
COLUMNS = f"id, name, description, admission, {', '.join(LABELS)}"


def select_rows(client, subsectors: list[str], ids: list[str], limit: int | None) -> list[dict]:
    rows = {}
    for sub in subsectors:
        page = 0
        while True:
            batch = _select_compspro_with_lock(client, COLUMNS, lambda q: q.contains("subsectors", [sub]).order("id")
                                               .range(page * 1000, page * 1000 + 999)).data or []
            rows.update((r["id"], r) for r in batch)
            if len(batch) < 1000:
                break
            page += 1
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        rows.update((r["id"], r) for r in _select_compspro_with_lock(client, COLUMNS, lambda q: q.in_("id", chunk)).data or [])
    picked = sorted((r for r in rows.values() if is_admitted(r)), key=lambda r: r["id"])
    return picked[:limit] if limit else picked


def same_labels(a: dict, b: dict) -> bool:
    return all((a.get(k) or None) == (b.get(k) or None) for k in LABELS)  # NULL tags == []


def old_of(row: dict) -> dict:
    return {k: row.get(k) for k in LABELS}


def classify_one(row: dict) -> dict:
    CURRENT_API_CALL_CONTEXT.set({"ingestion_queue_id": None, "label": "reclassify_targeted"})
    out = {"id": row["id"], "name": row["name"], "old": old_of(row)}
    try:
        if not (row.get("description") or "").strip():
            raise ValueError("no stored description")
        v3 = classify_v3({"name": row["name"], "description": row["description"]})
        out["new"] = {k: v3[k] for k in _V3_KEYS}
        out["changed"] = not same_labels(out["new"], out["old"])
    except Exception as e:  # one row's failure never aborts the run nor reaches the DB
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def apply(client, results: list[dict]) -> dict:
    """Write the changed, error-free results. -> {"written": [...], "locked": [...], "drifted": [...]}."""
    report = {"written": [], "locked": [], "drifted": []}
    for r in results:
        if r.get("error") or not r.get("changed"):
            continue
        current = (_select_compspro_with_lock(client, COLUMNS, lambda q: q.eq("id", r["id"])).data or [None])[0]
        if current is None or not same_labels(current, r["old"]):
            report["drifted"].append(r)
        elif locked_fields(current) & set(WRITTEN):
            report["locked"].append(r)
        else:
            _execute(client.table("compspro").update({**{k: r["new"][k] for k in LABELS}, "taxonomy_version": "v3"})
                     .eq("id", r["id"]))
            report["written"].append(r)
    return report


def main(argv=None):
    p = argparse.ArgumentParser(description="Rerun v3 classification on chosen compspro rows (dry run by default).")
    p.add_argument("--subsector", action="append", default=[], help="rows whose subsectors contain it (repeatable)")
    p.add_argument("--ids", help="file with one compspro id per line")
    p.add_argument("--limit", type=int)
    p.add_argument("--out", default="reclassify_targeted.jsonl")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--yes", action="store_true", help=f"required to classify more than {CONFIRM_ABOVE} rows")
    p.add_argument("--apply", action="store_true", help="write the classification columns of changed rows")
    p.add_argument("--from-artifact", help="with --apply: write a previous dry run's results (no Jev call)")
    args = p.parse_args(argv)
    if args.from_artifact and not args.apply:
        p.error("--from-artifact needs --apply")
    client = _client()

    if args.from_artifact:
        with open(args.from_artifact, encoding="utf-8") as f:
            results = [json.loads(line) for line in f if line.strip()]
        print(f"{len(results)} rows read from {args.from_artifact} (no Jev call)")
    else:
        if not args.subsector and not args.ids:
            p.error("pick rows with --subsector and/or --ids")
        ids = []
        if args.ids:
            with open(args.ids, encoding="utf-8") as f:
                ids = [line.strip() for line in f if line.strip()]
        rows = select_rows(client, args.subsector, ids, args.limit)
        print(f"{len(rows)} admitted rows selected; classifying costs ~{len(rows)} x {COST_PER_STARTUP} = "
              f"~{len(rows) * COST_PER_STARTUP:.4f} USD of Jev")
        if len(rows) > CONFIRM_ABOVE and not args.yes:
            print(f"more than {CONFIRM_ABOVE} rows: rerun with --yes to pay for it")
            return
        calls, lock, ask = [0], threading.Lock(), pipeline_v3._jev_ask

        def counted_ask(*a, **kw):
            with lock:
                calls[0] += 1
            return ask(*a, **kw)

        pipeline_v3._jev_ask = counted_ask
        try:
            with ThreadPoolExecutor(args.workers) as pool:
                results = list(pool.map(lambda r: contextvars.copy_context().run(classify_one, r), rows))
        finally:
            pipeline_v3._jev_ask = ask
        with open(args.out, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in results)
        print(f"artifact -> {args.out}; {calls[0]} Jev calls made")

    errors = [r for r in results if r.get("error")]
    changed = [r for r in results if r.get("changed") and not r.get("error")]
    moves = Counter((" | ".join(r["old"]["subsectors"] or []), " | ".join(r["new"]["subsectors"] or [])) for r in changed)
    print(f"{len(results)} rows, {len(changed)} changed, {len(errors)} errors")
    for (old, new), n in moves.most_common():
        print(f"  {n:4}  {old or '-'}  ->  {new or '-'}")
    for r in errors:
        print(f"  error {r['name']}: {r['error']}")

    if not args.apply:
        print(f"dry run: nothing written. Preferred: --apply --from-artifact {args.out} (0 Jev calls); "
              f"--apply without it re-classifies (~{len(results)} rows x {COST_PER_STARTUP} = "
              f"~{len(results) * COST_PER_STARTUP:.4f} USD again, and may not match this artifact)")
        return
    report = apply(client, results)
    for r in report["locked"]:
        print(f"skipped {r['name']} ({r['id']}): classification locked by the owner (manual_fields)")
    for r in report["drifted"]:
        print(f"skipped {r['name']} ({r['id']}): labels changed since the artifact (or row gone)")
    print(f"{len(report['written'])} written, {len(report['locked'])} locked, {len(report['drifted'])} drifted. "
          "Competitor links of the written rows are now stale: recompute them separately.")


if __name__ == "__main__":
    main()
