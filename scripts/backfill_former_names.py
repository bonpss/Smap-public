#!/usr/bin/env python3
"""Backfill former names (rebrandings) of the startups already in compspro with funding.rename_search.

DRY RUN by default: Google News queries and Jev questions (cached on disk, so --apply re-asks nothing), no write.
--apply saves the proposals (startup_name_aliases, source 'search_confirmed'); the funding worker then re-collects
each touched startup once under its old name (catchup.published_ids). --refresh-funding re-collects them now.
Option 1a (rename statements in the company's own pages) is not replayed here: it rides every funding run.

  python scripts/backfill_former_names.py --limit 50
  python scripts/backfill_former_names.py --domain foobar.io --apply --refresh-funding
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

from funding import catchup, hook, name_aliases, rename_search  # noqa: E402

AVG_COLLECT_COST = 0.0015   # hook.py's measured average extraction per startup


def run(rows, apply=False, refresh=False, client=None, find=rename_search.find, collect=hook.collect_for_startup):
    name_aliases.attach(rows, client)
    proposed, touched = [], []
    for r in rows:
        found = find(r)
        kept = name_aliases.save(r, found, "search_confirmed", client=client, write=apply) if found else []
        proposed += [(r["name"], r["domain"], a, found[a]) for a in kept]
        if kept:
            touched.append(r)
    print(f"scanned {len(rows)} startup(s), {len(proposed)} former name(s) "
          f"{'saved' if apply else 'proposed'} on {len(touched)} startup(s)")
    print(f"Jev: {rename_search.CALLS} question(s) sent, ~${rename_search.CALLS * rename_search.COST_PER_CALL:.4f}")
    for name, domain, alias, url in proposed:
        print(f"  {name} ({domain}) <- formerly {alias!r}  {url}")
    print(f"funding re-collection: {len(touched)} startup(s), ~${len(touched) * AVG_COLLECT_COST:.4f} "
          f"(cap ${len(touched) * hook.max_cost():.2f})" + ("" if refresh and apply else
                                                            " -- not run (the worker does it after --apply)"))
    if apply and refresh:
        os.environ["FUNDING_ON_INGEST"] = "1"   # the hook's master switch; this flag is the explicit go
        for r in touched:
            print(f"  {r['name']}: {collect(r)}")
    return proposed


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--apply", action="store_true", help="write the aliases (default: dry run)")
    p.add_argument("--refresh-funding", action="store_true", help="with --apply, re-collect funding now")
    p.add_argument("--limit", type=int)
    p.add_argument("--domain", action="append", default=[], help="only this compspro domain (repeatable)")
    a = p.parse_args(argv)
    load_dotenv()
    rows = catchup.compspro_rows()
    if a.domain:
        want = {d.lower().removeprefix("www.") for d in a.domain}
        rows = [r for r in rows if r["domain"].lower().removeprefix("www.") in want]
    run(rows[:a.limit] if a.limit else rows, a.apply, a.refresh_funding)


if __name__ == "__main__":
    main()
