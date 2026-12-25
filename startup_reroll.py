"""Build an isolated review candidate for one existing startup; never write production projections here."""
import asyncio
import logging
import os
from pathlib import Path

import linkup_fetch
import storage

logger = logging.getLogger(__name__)
RUNS_DIR = Path(os.environ.get("SMAP_REROLL_DATA_DIR", "/opt/smap/data/startup_rerolls"))


def _error_code(exc):
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return "pipeline_timeout"
    if isinstance(exc, ValueError):
        return "invalid_candidate"
    return "pipeline_failed"


async def build_candidate(run_id, domain, owner_user_id, *, content_loader=None,
                          candidate_computer=None, funding_runner=None, runs_dir=None, favicon_refresher=None):
    """Transition one pending run through scrape/classification, competitor scoring, and isolated funding collection.

    `baseline_snapshot` is created by the owner-only route and contains the exact startup profile plus source URL.
    The candidate is stored only after every pipeline stage succeeds. Failure details are deliberately reduced to a
    sanitized code; provider output and source text stay out of logs and durable state.
    """
    run = await asyncio.to_thread(storage.get_startup_reroll_run, run_id, domain, owner_user_id)
    if not run or run.get("status") != "pending":
        return None
    started = await asyncio.to_thread(storage.update_startup_reroll_run,
                                      run_id, domain, owner_user_id, "pending", "running")
    if not started:
        return None
    linkup_token = linkup_fetch.open_budget()
    try:
        if content_loader is None or candidate_computer is None or funding_runner is None:
            import main
            from funding import reroll_executor
            content_loader = content_loader or main.content_for_reroll
            candidate_computer = candidate_computer or main.compute_ingest_candidates
            funding_runner = funding_runner or reroll_executor.execute
            favicon_refresher = favicon_refresher or main.refresh_favicon
        baseline = run["baseline_snapshot"]
        profile_row = baseline["profile"]
        url = baseline["source_url"]
        content = await content_loader(url)
        if getattr(content, "canonical", None):
            raise ValueError("canonical_startup")
        try:
            profile, competitor_candidates = await asyncio.to_thread(
                candidate_computer, content.markdown, content.logo_candidates, content.linkedin_url, url,
                validate=content.validate, archived=content.archived, acquirer=content.acquirer,
                press_input=content.source.startswith("press:"), startup_id=profile_row["id"],
            )
        except ValueError as exc:
            # Short/stylised brands such as .TXT can be absent from an otherwise valid page. The URL was already
            # checked against the stored domain, so preserve the existing profile for this reroll and still verify
            # funding; never use this fallback after a contradictory identity or domain error.
            if str(exc) not in {
                "Could not extract startup info from this page.",
                "Could not verify startup identity from the official site.",
            }:
                raise
            profile, competitor_candidates = dict(profile_row), []
        import main
        candidate_domain = main.normalize_domain(profile.get("website") or "")
        if candidate_domain != run["domain"]:
            raise ValueError("startup_domain_changed")
        profile["id"] = profile_row["id"]
        profile["domain"] = run["domain"]
        # Ingestion reuses the first saved favicon forever; the reroll is where the owner refreshes it. An archived
        # site's live favicon is the acquirer's (see main.ingest), and a favicon failure never fails the reroll.
        if favicon_refresher and not content.archived:
            try:
                profile.update(await asyncio.to_thread(
                    favicon_refresher, run["domain"], url, profile_row.get("flaticon_url")) or {})
            except Exception as exc:
                logger.warning("startup reroll %s favicon refresh skipped (%s)", run_id, type(exc).__name__)
        identity = {key: profile.get(key) for key in
                    ("id", "name", "domain", "website", "country", "sector", "description")}
        # Stored fiche country (owner locks, press HQ) sets the home currency; a site silent on it must not erase it.
        identity["country"] = profile_row.get("country") or profile.get("country")
        funding = await asyncio.to_thread(funding_runner, identity, runs_dir or RUNS_DIR)
        funding_result = funding.to_dict() if hasattr(funding, "to_dict") else funding
        if not isinstance(funding_result, dict) or not isinstance(funding_result.get("candidate"), dict):
            raise ValueError("funding_candidate_missing")
        candidate = [
            {"kind": "profile", "source": content.source, "profile": profile,
             "competitors": competitor_candidates},
            {"kind": "funding", "candidate": funding_result["candidate"]},
        ]
        completed = await asyncio.to_thread(storage.complete_startup_reroll_run,
                                            run_id, domain, owner_user_id, candidate)
        if not completed:
            logger.warning("startup reroll %s lost its running-state claim", run_id)
        return completed
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        code = _error_code(exc)
        try:
            await asyncio.to_thread(storage.update_startup_reroll_run,
                                     run_id, domain, owner_user_id, "running", "failed", code)
        except Exception as status_exc:
            logger.warning("startup reroll %s failed status update (%s)", run_id, type(status_exc).__name__)
        logger.warning("startup reroll %s failed (%s)", run_id, code)
        return None
    finally:
        linkup_fetch.close_budget(linkup_token)
