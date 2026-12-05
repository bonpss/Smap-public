"""Resume-safe, staged application of an owner-approved startup reroll candidate."""
import asyncio
import logging

import storage

logger = logging.getLogger(__name__)


class RerollApplyConflict(RuntimeError):
    pass


_STAGE_COLUMNS = {
    "profile": "profile_applied_at",
    "competitors": "competitors_applied_at",
    "funding": "funding_applied_at",
}


def _candidate_parts(run):
    candidate = run.get("candidate_results")
    if not isinstance(candidate, list):
        raise ValueError("Reroll candidate is missing")
    parts = {item.get("kind"): item for item in candidate if isinstance(item, dict)}
    profile = parts.get("profile")
    funding = parts.get("funding")
    if not isinstance(profile, dict) or not isinstance(profile.get("profile"), dict):
        raise ValueError("Reroll profile candidate is invalid")
    if not isinstance(profile.get("competitors"), list) or not isinstance(funding, dict) \
            or not isinstance(funding.get("candidate"), dict):
        raise ValueError("Reroll candidate is incomplete")
    return profile, funding["candidate"]


async def apply(run_id, domain, owner_user_id, round_decisions, *, validate_funding,
                apply_profile, apply_competitors, apply_funding):
    """Apply the accepted candidate in idempotent stages; a failed stage remains resumable.

    Each stage writer must be idempotent and non-destructive. Its completion marker is written only after the writer
    returns successfully; if that marker write is lost, storage performs a scoped read-back before reporting failure.
    """
    run = await asyncio.to_thread(storage.get_startup_reroll_run, run_id, domain, owner_user_id)
    if not run or run.get("status") not in {"review", "applying"}:
        raise RerollApplyConflict("Reroll is not available for acceptance")
    profile_part, funding_candidate = _candidate_parts(run)
    startup_id = run["startup_id"]
    await asyncio.to_thread(validate_funding, startup_id, funding_candidate, round_decisions)
    if run["status"] == "review":
        claimed = await asyncio.to_thread(storage.update_startup_reroll_run,
                                          run_id, domain, owner_user_id, "review", "applying")
        if not claimed:
            raise RerollApplyConflict("Reroll acceptance was claimed by another request")
    stages = (
        ("profile", apply_profile, (startup_id, domain, profile_part["profile"])),
        ("competitors", apply_competitors,
         (startup_id, profile_part["profile"], profile_part["competitors"])),
        ("funding", apply_funding, (startup_id, funding_candidate, round_decisions)),
    )
    for stage, writer, args in stages:
        current = await asyncio.to_thread(storage.get_startup_reroll_run, run_id, domain, owner_user_id)
        if not current or current.get("status") != "applying":
            raise RerollApplyConflict("Reroll application state changed")
        if current.get(_STAGE_COLUMNS[stage]):
            continue
        result = await asyncio.to_thread(writer, *args)
        if result is False:
            raise RuntimeError(f"Reroll {stage} stage did not complete")
        marked = await asyncio.to_thread(storage.mark_startup_reroll_stage_applied,
                                         run_id, domain, owner_user_id, stage)
        if not marked:
            raise RuntimeError(f"Reroll {stage} completion marker was not stored")
    def reconcile_country():
        from funding import hq_press
        client = storage._client()
        hq_press.apply(client, hq_press.plan(client, [startup_id]))

    # Optional reconciliation after facts are marked: never retry their additive writer for an HQ failure.
    try:
        await asyncio.to_thread(reconcile_country)
    except Exception as exc:
        logger.warning("Press HQ reconciliation failed (%s); reroll funding is complete", type(exc).__name__)
    accepted = await asyncio.to_thread(storage.update_startup_reroll_run,
                                        run_id, domain, owner_user_id, "applying", "accepted")
    if not accepted:
        raise RerollApplyConflict("Reroll stages completed but final status could not be recorded")
    return accepted
