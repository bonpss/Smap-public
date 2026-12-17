"""Recompute competitor links with the multi-question scorer (competitor.assess_pair)
and compare candidate link rules -- the 2026-10-07 chantier.

The older recompute_competitors_v3.py (removed with the single-question "noul"
scorer) was additive only, so it couldn't answer the question this chantier asks:
what does the base look like under rule C instead of the rule in place. This script scores pairs
once with all four questions and then reads the stored answers through every rule,
so a single (paid) pass reports every threshold at once:

  python recompute_competitors_c.py --sample 50      # report only (scores with Jev: paid)
  python recompute_competitors_c.py --all --max-cost 4   # report over the whole base (paid)
  python recompute_competitors_c.py --all --apply    # write plan, NO Supabase write, NO Jev
  python recompute_competitors_c.py --all --apply --yes  # really write the plan (backup first)

"Dry run" above means "no Supabase write": the report modes DO call Jev for every
pair not yet in CACHE (bounded by --max-cost). Only --apply is Jev-free.

Three things make the full run affordable and restartable:

- PAIRS ARE DEDUPLICATED. assess_pair already asks Jev in both directions, so
  walking startup by startup would score every pair twice (sum of pool sizes is
  91,675 against 45,876 distinct pairs, measured 2026-10-07). Pairs are collected
  across the whole sample first, deduplicated, then assessed once each.
- EVERY ASSESSED PAIR IS APPENDED TO CACHE, flushed immediately. An interrupted run
  re-reads it and never pays twice for the same pair. Delete the file to force a
  rescore.
- A COST CEILING (--max-cost, dollars) stops the run before it empties the Jev
  credits. Jev bills input tokens only ($0.042/M, pricing.py), ~800 per call and
  two calls per pair, so a pair costs ~$0.000067.

The candidate pool is computed in memory from ONE read of compspro rather than by
calling storage.get_by_subsectors() per startup: that function issues a query
returning up to 100 rows with their descriptions, and doing it 3,295 times is the
egress pattern that blew a whole month's quota on 2026-09-04. pool_for() mirrors
get_by_subsectors' filters (sector+subsector overlap, the fine sub_subsector rule,
the 100-candidate cap) and --verify-pools checks it against the real function on a
few startups before a long run trusts it.

APPLY MODE (--all --apply [--yes]) rewrites `competitors` from CACHE only:

- NO JEV. Every candidate pair of the current pools must already be in CACHE; if
  any is missing the run aborts before planning (rerun the --all report mode first
  to fill the gap). assess_pair is never called in apply mode.
- RULE: --rule ingestion (default) reads competitor.decide_link(rule=None), i.e.
  whatever COMPETITOR_LINK_RULE makes ingestion use (rule C @ RULE_C_SUBSTITUTE_MIN
  unless the env says "current"); --rule current / c@0.70 / c@0.65 / c@0.60 force
  one of the report's rules.
- ACCEPTED PAIR -> stored exactly as competitor.save_links/storage.save_link would:
  link_type "direct", score = averaged "problem", assessment = averages + the raw
  answers of each direction, scorer jev_links, active true. A pair is stored once:
  an existing row in either direction is updated in place, never duplicated. An
  existing row that is already active/jev_links/direct is left as is (ingestion's
  own assessment kept), which is what makes a rerun a no-op. Rows with
  validated=true are never written.
- REJECTED PAIR -> nothing by default. --retire-legacy rejected deactivates
  (active=false, never DELETE) the legacy links (scorer NULL, 'jev', 'mistral') of
  pairs that were scored in CACHE and rejected by the rule. jev_links links are
  only deactivated with the extra --retire-jev-links flag. A link whose pair is not
  in the scored set (pair no longer in the pools, or ids missing) is "unscored",
  not rejected: it is reported and never touched.
- --apply without --yes writes only the plan (APPLY_PLAN). With --yes, a backup
  JSONL of every row about to change (full prior values, plus the rows about to be
  inserted) is written first, then inserts go in batches and updates row by row.
  The plan is recomputed from a fresh read on every run, so rerunning after a
  crash converges and a second run on an applied base plans nothing.

CACHE row format: {a_id, a, b_id, b, avg, deep_tech} plus, since the apply mode,
a_to_b / b_to_a (raw answers of each direction, oriented a -> b). avg is
everything ingestion derives link_type and score from; the raw directions are
only kept for the stored assessment. Rows written before that change have no
directions: their stored assessment is the averages only, flagged
"directions": "not_cached".
"""
import argparse
import json
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from dotenv import load_dotenv  # noqa: E402

import competitor  # noqa: E402
import storage  # noqa: E402
from storage import _client, _execute  # noqa: E402

load_dotenv()

CACHE = "competitor_c_pairs.jsonl"
REPORT = "competitor_c_report.json"
APPLY_PLAN = "competitor_c_apply_plan.json"
BACKUP_PREFIX = "competitor_c_backup_"
LABEL = "recompute_competitors_c"

# Jev bills input only (pricing.py); measured 797 input tokens per 4-question call
# on 2026-10-07, two calls per pair.
COST_PER_PAIR = 2 * 800 * 0.042 / 1_000_000

# The rules compared in every report. "current" is competitor.decide_link's default
# path; the others are rule C read at several substitute thresholds, so one paid
# pass answers the threshold question too.
RULES = ["current", "c@0.70", "c@0.65", "c@0.60"]


def links_under(rule: str, avg: dict, deep_tech: bool) -> bool:
    if rule == "current":
        return competitor.decide_link(avg, deep_tech=deep_tech, rule="current") == "direct"
    threshold = float(rule.split("@")[1])
    return (avg.get("problem", 0) >= competitor.LINK_PROBLEM_MIN
            and avg.get("scope", 0) >= competitor.RULE_C_SCOPE_MIN
            and avg.get("substitute", 0) >= threshold)


# ── the base, read once ──────────────────────────────────────────────────────

def all_rows(table: str, columns: str) -> list[dict]:
    client, rows, page = _client(), [], 0
    while True:
        batch = _execute(client.table(table).select(columns).order("id").range(page * 1000, page * 1000 + 999)).data
        rows += batch
        if len(batch) < 1000:
            return rows
        page += 1


def pool_for(company: dict, universe: list[dict]) -> list[dict]:
    """storage.get_by_subsectors(), in memory. Keep in step with it."""
    subsectors, sectors = company.get("subsectors") or [], company.get("sectors") or []
    if not subsectors or not sectors:
        return []
    want_sub, want_sec = set(subsectors), set(sectors)
    candidates = [
        r for r in universe
        if r["id"] != company["id"]
        and (set(r.get("sectors") or []) & want_sec)
        and (set(r.get("subsectors") or []) & want_sub)
    ]
    fine_own = storage._fine_subsector_own_labels(sectors, subsectors, company.get("sub_subsectors") or [])
    if fine_own:
        coarse = want_sub - set(fine_own)
        kept = []
        for r in candidates:
            r_subs = set(r.get("subsectors") or [])
            if r_subs & coarse:
                kept.append(r)
                continue
            r_sub_subs = set(r.get("sub_subsectors") or [])
            if any(own and sub in r_subs and (own & r_sub_subs) for sub, own in fine_own.items()):
                kept.append(r)
        candidates = kept
    return storage._cap_candidate_pool(candidates, subsectors, company.get("name") or "")


def verify_pools(companies: list[dict], universe: list[dict], n: int = 5) -> bool:
    """pool_for() against the real get_by_subsectors on a few startups. Cheap
    (n queries, no LLM) and the only thing standing between a silent drift in
    this copy of the filter and a whole recompute built on the wrong pools."""
    ok = True
    for company in random.Random("verify").sample(companies, n):
        mine = {r["id"] for r in pool_for(company, universe)}
        theirs = {r["id"] for r in storage.get_by_subsectors(
            company.get("subsectors") or [], company.get("sectors") or [], company.get("name"),
            company.get("sub_subsectors") or [], exclude_id=company["id"])}
        if mine == theirs:
            print(f"  ok   {company['name']}: {len(mine)} candidats")
        else:
            ok = False
            print(f"  ECART {company['name']}: {len(mine)} ici / {len(theirs)} dans storage "
                  f"(+{len(mine - theirs)} / -{len(theirs - mine)})")
    return ok


def active_links(rows: list[dict]) -> dict[str, dict[str, dict]]:
    """company id -> {other id: link row}, both directions."""
    by_company: dict[str, dict[str, dict]] = {}
    for link in rows:
        if not link["active"] or not link["company_a_id"] or not link["company_b_id"]:
            continue
        by_company.setdefault(link["company_a_id"], {})[link["company_b_id"]] = link
        by_company.setdefault(link["company_b_id"], {})[link["company_a_id"]] = link
    return by_company


# ── scoring, deduplicated and cached ─────────────────────────────────────────

def load_cache() -> dict[tuple[str, str], dict]:
    if not os.path.exists(CACHE):
        return {}
    cached = {}
    with open(CACHE, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                cached[(row["a_id"], row["b_id"])] = row
    return cached


def score_pairs(pairs: list[tuple[dict, dict]], cached: dict, workers: int, max_cost: float) -> dict:
    """Assess every pair not already cached, appending each result as it lands."""
    todo = [(a, b) for a, b in pairs if (a["id"], b["id"]) not in cached]
    print(f"{len(pairs)} paires distinctes, {len(pairs) - len(todo)} déjà en cache, {len(todo)} à scorer")
    if not todo:
        return cached
    estimate = len(todo) * COST_PER_PAIR
    print(f"coût estimé : {len(todo) * 2} appels Jev, ~{estimate:.2f} $ (plafond {max_cost:.2f} $)")
    if estimate > max_cost:
        affordable = int(max_cost / COST_PER_PAIR)
        print(f"PLAFOND : seules les {affordable} premières paires seront scorées. "
              f"Relancer avec --max-cost plus haut pour continuer (le cache est conservé).")
        todo = todo[:affordable]

    ctx = {"ingestion_queue_id": None, "label": LABEL}
    lock = threading.Lock()
    done = [0]

    def assess(pair):
        a, b = pair
        result = competitor.assess_pair(a, b, call_ctx=ctx)
        avg = {k: result["assessment"][k] for k in competitor.LINK_QUESTIONS}
        return {
            "a_id": a["id"], "a": a["name"], "b_id": b["id"], "b": b["name"],
            "avg": avg,
            "deep_tech": competitor._is_deep_tech(a) and competitor._is_deep_tech(b),
            # raw directions, so --apply can store the same assessment as ingestion
            "a_to_b": result["assessment"].get("a_to_b"),
            "b_to_a": result["assessment"].get("b_to_a"),
        }

    with open(CACHE, "a", encoding="utf-8") as cache_file, ThreadPoolExecutor(workers) as pool:
        futures = {pool.submit(assess, p): p for p in todo}
        for future in as_completed(futures):
            a, b = futures[future]
            try:
                row = future.result()
            except Exception as e:  # one bad pair must not sink a long run
                print(f"ERREUR {a['name']} x {b['name']}: {e}", flush=True)
                continue
            with lock:
                cached[(row["a_id"], row["b_id"])] = row
                cache_file.write(json.dumps(row, ensure_ascii=False) + "\n")
                cache_file.flush()
                done[0] += 1
                if done[0] % 200 == 0:
                    print(f"  {done[0]}/{len(todo)} paires, ~{done[0] * COST_PER_PAIR:.2f} $", flush=True)
    return cached


def assessment_for(cached: dict, a_id: str, b_id: str) -> dict | None:
    return cached.get((a_id, b_id)) or cached.get((b_id, a_id))


# ── the report ───────────────────────────────────────────────────────────────

def diff_one(company: dict, pool: list[dict], linked: dict[str, dict], cached: dict) -> dict:
    out = {"company": company["name"], "id": company["id"],
           "sectors": company.get("sectors"), "subsectors": company.get("subsectors"),
           "pool_size": len(pool), "rules": {}}
    for rule in RULES:
        kept, gained, lost = [], [], []
        would_link = set()
        for candidate in pool:
            row = assessment_for(cached, company["id"], candidate["id"])
            if row is None:
                continue
            if links_under(rule, row["avg"], row["deep_tech"]):
                would_link.add(candidate["id"])
                entry = {"name": candidate["name"], **{k: row["avg"][k] for k in ("problem", "scope", "substitute")}}
                (kept if candidate["id"] in linked else gained).append(entry)
        for other_id, link in linked.items():
            if other_id in would_link:
                continue
            lost.append({
                "name": link["company_b"] if link["company_a_id"] == company["id"] else link["company_a"],
                "scorer": link.get("scorer"), "validated": bool(link.get("validated")),
                "old_score": link.get("score"),
                "in_pool": any(c["id"] == other_id for c in pool),
            })
        out["rules"][rule] = {"kept": kept, "gained": gained, "lost": lost}
    return out


def summarise(report: list[dict]) -> None:
    print(f"\n{len(report)} startups\n")
    header = f"{'règle':<10}{'liens avant':>12}{'après':>8}{'gardés':>8}{'gagnés':>8}{'perdus':>8}{'dont hors pool':>16}{'sans concurrent':>17}"
    print(header)
    print("-" * len(header))
    before = sum(len(r["rules"][RULES[0]]["kept"]) + len(r["rules"][RULES[0]]["lost"]) for r in report)
    empty_before = sum(1 for r in report
                       if not (r["rules"][RULES[0]]["kept"] or r["rules"][RULES[0]]["lost"]))
    for rule in RULES:
        kept = sum(len(r["rules"][rule]["kept"]) for r in report)
        gained = sum(len(r["rules"][rule]["gained"]) for r in report)
        lost = sum(len(r["rules"][rule]["lost"]) for r in report)
        stale = sum(1 for r in report for e in r["rules"][rule]["lost"] if not e["in_pool"])
        empty_after = sum(1 for r in report if not (r["rules"][rule]["kept"] or r["rules"][rule]["gained"]))
        print(f"{rule:<10}{before:>12}{kept + gained:>8}{kept:>8}{gained:>8}{lost:>8}{stale:>16}"
              f"{f'{empty_after} / {len(report)}':>17}")
    print(f"\nsans aucun concurrent avant le recalcul : {empty_before} / {len(report)}")
    validated_lost = {e["name"] for r in report for rule in RULES for e in r["rules"][rule]["lost"] if e["validated"]}
    if validated_lost:
        print(f"ATTENTION — liens validés à la main que le recalcul ne retrouve pas : {sorted(validated_lost)}")


# ── apply: rewrite `competitors` from the cache (no Jev) ─────────────────────

LEGACY_SCORERS = (None, "jev", "mistral")
APPLY_RULES = ["ingestion", *RULES]


def check_rule(rule: str) -> str:
    """Validate --rule: 'ingestion', 'current' or 'c@<threshold>'."""
    if rule in ("ingestion", "current"):
        return rule
    if rule.startswith("c@"):
        try:
            float(rule.split("@", 1)[1])
            return rule
        except ValueError:
            pass
    raise argparse.ArgumentTypeError(f"règle inconnue : {rule!r} (ingestion, current ou c@0.65 ...)")


def describe_rule(rule: str) -> str:
    if rule != "ingestion":
        return rule
    active = competitor.active_link_rule()
    return f"ingestion (COMPETITOR_LINK_RULE={active}" + (
        f", substitute >= {competitor.RULE_C_SUBSTITUTE_MIN})" if active == "c" else ")")


def accepts(rule: str, row: dict) -> bool:
    if rule == "ingestion":
        return competitor.decide_link(row["avg"], deep_tech=row["deep_tech"], rule=None) == "direct"
    return links_under(rule, row["avg"], row["deep_tech"])


def assessment_from_cache(row: dict, a_id: str) -> dict:
    """The assessment ingestion stores ({**avg, a_to_b, b_to_a}), oriented so
    that a_to_b reads from a_id (the stored row's company_a) to the other."""
    out = dict(row["avg"])
    if row.get("a_to_b") is None or row.get("b_to_a") is None:
        out["directions"] = "not_cached"
        return out
    forward = row["a_id"] == a_id
    out["a_to_b"] = row["a_to_b"] if forward else row["b_to_a"]
    out["b_to_a"] = row["b_to_a"] if forward else row["a_to_b"]
    return out


def link_fields(row: dict, a_id: str) -> dict:
    """storage.save_link's fields for a cached pair (competitor.assess_pair:
    score is the averaged "problem")."""
    return {"link_type": "direct", "score": row["avg"].get("problem", 0.0),
            "assessment": assessment_from_cache(row, a_id),
            "scorer": competitor.LINK_SCORER, "active": True}


def pair_key(a_id: str, b_id: str) -> tuple[str, str]:
    return tuple(sorted((a_id, b_id)))


def _label(link: dict) -> dict:
    return {"id": link.get("id"), "company_a_id": link.get("company_a_id"), "company_a": link.get("company_a"),
            "company_b_id": link.get("company_b_id"), "company_b": link.get("company_b"),
            "scorer": link.get("scorer"), "active": link.get("active"), "score": link.get("score")}


def build_plan(pairs: list[tuple[dict, dict]], cached: dict, link_rows: list[dict], queriers: list[dict],
               rule: str, retire_legacy: str = "none", retire_jev_links: bool = False) -> dict:
    """Everything --apply would write, computed offline from the cache and one
    read of `competitors`. Pure: no DB or Jev call."""
    scored: dict[tuple[str, str], tuple[dict, dict, dict]] = {}
    for a, b in pairs:
        row = assessment_for(cached, a["id"], b["id"])
        if row is not None:
            scored[pair_key(a["id"], b["id"])] = (a, b, row)

    by_pair: dict[tuple[str, str], list[dict]] = {}
    for link in link_rows:
        if link.get("company_a_id") and link.get("company_b_id"):
            by_pair.setdefault(pair_key(link["company_a_id"], link["company_b_id"]), []).append(link)

    inserts, updates, deactivations = [], [], []
    skipped_validated, kept_rejected_jev_links, would_retire_legacy, kept_rejected_other = [], [], [], []
    already, accepted_n, rejected_n = 0, 0, 0

    for key, (a, b, row) in scored.items():
        links = by_pair.get(key, [])
        if accepts(rule, row):
            accepted_n += 1
            if any(link.get("validated") for link in links):
                skipped_validated.extend(_label(link) for link in links if link.get("validated"))
                continue
            if not links:
                inserts.append({"company_a_id": a["id"], "company_a": a.get("name"),
                                "company_b_id": b["id"], "company_b": b.get("name"),
                                **link_fields(row, a["id"])})
                continue
            # same lookup order as storage.save_link: (a, b) first, then (b, a)
            target = next((l for l in links if l["company_a_id"] == a["id"]), links[0])
            if (target.get("active") and target.get("scorer") == competitor.LINK_SCORER
                    and target.get("link_type") == "direct"):
                already += 1
                continue
            reason = ("reactivate" if not target.get("active")
                      else "convert_legacy" if target.get("scorer") in LEGACY_SCORERS else "refresh")
            updates.append({"id": target["id"], "reason": reason, "prior": target,
                            "fields": link_fields(row, target["company_a_id"])})
        else:
            rejected_n += 1
            for link in links:
                if not link.get("active"):
                    continue
                if link.get("validated"):
                    skipped_validated.append(_label(link))
                elif link.get("scorer") in LEGACY_SCORERS:
                    if retire_legacy == "rejected":
                        deactivations.append({"id": link["id"], "prior": link})
                    else:
                        would_retire_legacy.append(_label(link))
                elif link.get("scorer") == competitor.LINK_SCORER:
                    if retire_jev_links:
                        deactivations.append({"id": link["id"], "prior": link})
                    else:
                        kept_rejected_jev_links.append(_label(link))
                else:
                    kept_rejected_other.append(_label(link))

    unscored_legacy, unscored_jev_links, unscored_other = [], [], []
    for link in link_rows:
        if not link.get("active"):
            continue
        ids = link.get("company_a_id"), link.get("company_b_id")
        if all(ids) and pair_key(*ids) in scored:
            continue
        bucket = (unscored_legacy if link.get("scorer") in LEGACY_SCORERS
                  else unscored_jev_links if link.get("scorer") == competitor.LINK_SCORER else unscored_other)
        bucket.append(_label(link))

    # active neighbours before / after, to count startups the plan leaves empty
    def neighbours(rows):
        out: dict[str, set] = {}
        for link in rows:
            if link.get("active") and link.get("company_a_id") and link.get("company_b_id"):
                out.setdefault(link["company_a_id"], set()).add(link["company_b_id"])
                out.setdefault(link["company_b_id"], set()).add(link["company_a_id"])
        return out

    changed = {u["id"]: {**u["prior"], **u["fields"]} for u in updates}
    changed.update({d["id"]: {**d["prior"], "active": False} for d in deactivations})
    after_rows = [changed.get(link.get("id"), link) for link in link_rows] + inserts
    before, after = neighbours(link_rows), neighbours(after_rows)
    empty_after = [c for c in queriers if not after.get(c["id"])]
    newly_empty = [{"id": c["id"], "name": c.get("name")} for c in empty_after if before.get(c["id"])]

    by_scorer: dict[str, int] = {}
    for d in deactivations:
        name = str(d["prior"].get("scorer"))
        by_scorer[name] = by_scorer.get(name, 0) + 1
    by_reason: dict[str, int] = {}
    for u in updates:
        by_reason[u["reason"]] = by_reason.get(u["reason"], 0) + 1

    return {
        "rule": describe_rule(rule), "retire_legacy": retire_legacy, "retire_jev_links": retire_jev_links,
        "counts": {
            "candidate_pairs": len(pairs), "scored_pairs": len(scored),
            "accepted_pairs": accepted_n, "rejected_pairs": rejected_n,
            "already_linked": already,
            "inserts": len(inserts), "updates": len(updates), "updates_by_reason": by_reason,
            "deactivations": len(deactivations), "deactivations_by_scorer": by_scorer,
            "skipped_validated": len(skipped_validated),
            "rejected_legacy_kept": len(would_retire_legacy),
            "rejected_jev_links_kept": len(kept_rejected_jev_links),
            "rejected_other_scorer_kept": len(kept_rejected_other),
            "unscored_legacy": len(unscored_legacy), "unscored_jev_links": len(unscored_jev_links),
            "unscored_other": len(unscored_other),
            "startups": len(queriers),
            "startups_zero_competitor_before": sum(1 for c in queriers if not before.get(c["id"])),
            "startups_zero_competitor_after": len(empty_after),
            "startups_losing_all_competitors": len(newly_empty),
        },
        "inserts": inserts, "updates": updates, "deactivations": deactivations,
        "skipped_validated": skipped_validated, "rejected_legacy_kept": would_retire_legacy,
        "rejected_jev_links_kept": kept_rejected_jev_links, "unscored_legacy": unscored_legacy,
        "startups_losing_all_competitors": newly_empty,
    }


def print_plan(plan: dict) -> None:
    c = plan["counts"]
    print(f"\nplan --apply, règle {plan['rule']}, --retire-legacy {plan['retire_legacy']}, "
          f"--retire-jev-links {'oui' if plan['retire_jev_links'] else 'non'}")
    print(f"  paires candidates {c['candidate_pairs']}, scorées {c['scored_pairs']} "
          f"(acceptées {c['accepted_pairs']}, rejetées {c['rejected_pairs']})")
    print(f"  déjà liées (jev_links actives, inchangées) : {c['already_linked']}")
    print(f"  INSERT : {c['inserts']}")
    print(f"  UPDATE : {c['updates']} {c['updates_by_reason']}")
    print(f"  DÉSACTIVATIONS : {c['deactivations']} par scorer {c['deactivations_by_scorer']}")
    print(f"  validées ignorées : {c['skipped_validated']}")
    print(f"  rejetées gardées : legacy {c['rejected_legacy_kept']}, jev_links {c['rejected_jev_links_kept']}, "
          f"autre scorer {c['rejected_other_scorer_kept']}")
    print(f"  non scorées (jamais touchées) : legacy {c['unscored_legacy']}, jev_links {c['unscored_jev_links']}, "
          f"autre {c['unscored_other']}")
    print(f"  startups sans concurrent actif : {c['startups_zero_competitor_before']} avant -> "
          f"{c['startups_zero_competitor_after']} après / {c['startups']} "
          f"(dont {c['startups_losing_all_competitors']} qui perdent tous leurs liens)")


def write_plan(plan: dict, path: str = APPLY_PLAN) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1, default=str)
    print(f"plan détaillé -> {path}")


def write_backup(plan: dict, prefix: str = BACKUP_PREFIX) -> str:
    """Full prior values of every row about to change, plus the rows about to be
    inserted (rolling those back = deactivating them by pair). Written and
    fsynced before the first write."""
    path = f"{prefix}{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.jsonl"
    with open(path, "x", encoding="utf-8") as f:
        for u in plan["updates"]:
            f.write(json.dumps({"action": "update", "reason": u["reason"], "row": u["prior"]},
                               ensure_ascii=False, default=str) + "\n")
        for d in plan["deactivations"]:
            f.write(json.dumps({"action": "deactivate", "row": d["prior"]}, ensure_ascii=False, default=str) + "\n")
        for row in plan["inserts"]:
            f.write(json.dumps({"action": "insert", "row": row}, ensure_ascii=False, default=str) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return path


def execute_plan(plan: dict, batch_size: int = 200) -> dict:
    """Write the plan. storage._execute never retries a write; a failure stops
    the run and a rerun replans from the base as it now is."""
    client, done = _client(), {"inserted": 0, "updated": 0, "deactivated": 0}
    inserts = plan["inserts"]
    for i in range(0, len(inserts), batch_size):
        _execute(client.table("competitors").insert(inserts[i:i + batch_size]))
        done["inserted"] += len(inserts[i:i + batch_size])
        print(f"  insert {done['inserted']}/{len(inserts)}", flush=True)
    for n, u in enumerate(plan["updates"], 1):
        _execute(client.table("competitors").update(u["fields"]).eq("id", u["id"]))
        done["updated"] = n
        if n % batch_size == 0 or n == len(plan["updates"]):
            print(f"  update {n}/{len(plan['updates'])}", flush=True)
    ids = [d["id"] for d in plan["deactivations"]]
    for i in range(0, len(ids), batch_size):
        _execute(client.table("competitors").update({"active": False}).in_("id", ids[i:i + batch_size]))
        done["deactivated"] += len(ids[i:i + batch_size])
        print(f"  désactivation {done['deactivated']}/{len(ids)}", flush=True)
    return done


def run_apply(args, pairs: list[tuple[dict, dict]], cached: dict, queriers: list[dict]) -> int:
    missing = [(a, b) for a, b in pairs if assessment_for(cached, a["id"], b["id"]) is None]
    if missing:
        print(f"\nREFUS --apply : {len(missing)} paire(s) candidate(s) sur {len(pairs)} absentes du cache "
              f"{CACHE}. --apply ne paie jamais Jev : relancer d'abord le mode rapport "
              f"(--all --max-cost ...) pour les scorer. Exemples :")
        for a, b in missing[:10]:
            print(f"  {a.get('name')} x {b.get('name')}")
        return 2
    link_rows = all_rows("competitors", "*")
    plan = build_plan(pairs, cached, link_rows, queriers, args.rule, args.retire_legacy, args.retire_jev_links)
    print_plan(plan)
    write_plan(plan)
    if not args.yes:
        print("\naucune écriture (ajouter --yes pour appliquer ce plan)")
        return 0
    if not (plan["inserts"] or plan["updates"] or plan["deactivations"]):
        print("\nrien à écrire : la base est déjà conforme au plan")
        return 0
    backup = write_backup(plan)
    print(f"\nsauvegarde des valeurs antérieures -> {backup}")
    done = execute_plan(plan, args.batch_size)
    print(f"\nécrit : {done}. Relancer --all --apply (sans --yes) doit maintenant planifier 0 écriture.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", type=int, default=50)
    parser.add_argument("--all", action="store_true", help="toute la base au lieu d'un échantillon")
    parser.add_argument("--workers", type=int, default=10)
    parser.add_argument("--max-cost", type=float, default=0.20, help="plafond de dépense Jev, en dollars")
    parser.add_argument("--verify-pools", action="store_true", help="vérifier pool_for contre storage, puis sortir")
    parser.add_argument("--apply", action="store_true",
                        help="réécrire competitors depuis le cache (avec --all ; sans Jev ; plan seul sans --yes)")
    parser.add_argument("--yes", action="store_true", help="avec --apply : écrire réellement le plan")
    parser.add_argument("--rule", type=check_rule, default="ingestion",
                        help=f"règle de lien pour --apply : {', '.join(APPLY_RULES)} (ou c@<seuil>) ; "
                             "défaut ingestion = decide_link(rule=None)")
    parser.add_argument("--retire-legacy", choices=["none", "rejected"], default="none",
                        help="liens legacy (scorer NULL/jev/mistral) d'une paire scorée et rejetée : "
                             "none = garder (défaut), rejected = désactiver")
    parser.add_argument("--retire-jev-links", action="store_true",
                        help="désactiver aussi les liens jev_links d'une paire scorée et rejetée")
    parser.add_argument("--batch-size", type=int, default=200)
    args = parser.parse_args(argv)
    if args.apply and not args.all:
        parser.error("--apply exige --all (le plan porte sur toute la base)")
    if args.yes and not args.apply:
        parser.error("--yes n'a de sens qu'avec --apply")
    if not args.apply and (args.retire_legacy != "none" or args.retire_jev_links):
        parser.error("--retire-legacy/--retire-jev-links n'ont de sens qu'avec --apply")

    companies = all_rows("compspro", "id,name,description,sectors,subsectors,sub_subsectors,admission")
    universe = [r for r in companies if storage.is_admitted(r)]
    queriers = [r for r in universe if r.get("description")]
    print(f"{len(companies)} lignes compspro, {len(universe)} admises, {len(queriers)} avec description")

    if args.verify_pools:
        print("\nvérification de pool_for() contre storage.get_by_subsectors() :")
        return 0 if verify_pools(queriers, universe) else 1

    sample = queriers if args.all else random.Random("recompute_c").sample(queriers, args.sample)
    pools = {c["id"]: pool_for(c, universe) for c in sample}
    by_id = {c["id"]: c for c in sample}

    seen, pairs = set(), []
    for company in sample:
        for candidate in pools[company["id"]]:
            key = tuple(sorted((company["id"], candidate["id"])))
            if key not in seen:
                seen.add(key)
                pairs.append((company, candidate))

    if args.apply:
        return run_apply(args, pairs, load_cache(), sample)

    cached = score_pairs(pairs, load_cache(), args.workers, args.max_cost)

    links = active_links(all_rows(
        "competitors", "id,company_a_id,company_b_id,company_a,company_b,score,active,validated,scorer"))
    report = [diff_one(by_id[c["id"]], pools[c["id"]], links.get(c["id"], {}), cached) for c in sample]
    with open(REPORT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    summarise(report)
    print(f"\ndétail par startup -> {REPORT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
