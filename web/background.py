"""Background work that runs inside the app process: the ingestion worker and its reconciler, the news refresher,
the press/funding collector, and the lifespan that starts them."""
import asyncio
import json
import os
import traceback
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI

from storage import (mark_processing, mark_done, mark_done_if_timeout_error, mark_error, get_pending_ingestions, link_news_items_for_ingestion,
                     get_ingestion, get_forwarding_ingestion, enqueue_ingestion, get_user_by_id,
                     count_agent_ingestions_since_tag, normalize_domain,
                     clear_funding_collect_attempts, funding_collect_due, get_funding_collect_attempts,
                     record_funding_collect_failure, reconcile_orphaned_startup_rerolls)
from main import ingest as ingest_startup
import acquired_site
import auth
import news
import news_facts
import news_rematch
import site_finder
import review as manual_review
from funding import shadow_linkup
from web import heartbeat


# In-process ingestion queue (Epic 6, Story 6.1) -- /api/ingest enqueues here and
# returns immediately instead of awaiting main.ingest() directly. Holds
# (row_id, url, requested_by_user_id) tuples. asyncio.Queue() doesn't need a running event loop to construct on
# Python 3.11 (the old loop-binding-at-construction behavior was removed), so a
# module-level instance is safe here.
_ingestion_queue: asyncio.Queue = asyncio.Queue()

# Row ids currently sitting in _ingestion_queue or being processed by the
# worker -- lets _ingestion_reconciler tell "genuinely in flight" apart from
# "orphaned" among the DB's 'queued'/'processing' rows (see that function).
_tracked_ingestion_ids: set[int] = set()

# A timed-out ingest may still be running in an uncancellable worker thread
# after the queue worker has moved on. Keep its row out of reconciliation until
# that late ingest and any conditional repair have both finished.
_late_ingestion_row_ids: set[int] = set()
_late_ingestion_row_generations: dict[int, int] = {}
_late_retry_gate = asyncio.Lock()

# Holds the worker's asyncio.Task so it isn't garbage-collected mid-run --
# asyncio.create_task() only keeps a *weak* reference internally; a Task with no
# other strong reference can be silently collected before it finishes.
_ingestion_worker_task: asyncio.Task | None = None
_ingestion_reconciler_task: asyncio.Task | None = None
_news_refresher_task: asyncio.Task | None = None
_funding_worker_task: asyncio.Task | None = None
_linkup_shadow_task: asyncio.Task | None = None
_heartbeat_task: asyncio.Task | None = None
_late_ingestion_tasks: set[asyncio.Task] = set()
_shutdown_tasks: set[asyncio.Task] = set()
_status_write_tasks: set[asyncio.Task] = set()
_shutting_down = False
_lifecycle_generation = 0
# asyncio.to_thread work cannot be killed. Teardown waits for status writes to return,
# but keeps the bounded barrier for unrelated background calls; use a process boundary for hard cancellation.
_SHUTDOWN_TIMEOUT_S = 5


async def _await_thread_task(thread_task: asyncio.Task):
    """Keep a blocking executor call tracked until its thread returns."""
    try:
        return await asyncio.shield(thread_task)
    except asyncio.CancelledError:
        while not thread_task.done():
            try:
                await asyncio.shield(thread_task)
            except asyncio.CancelledError:
                continue
            except BaseException:
                break
        if thread_task.done():
            try:
                thread_task.result()
            except BaseException:
                pass
        raise


async def _await_to_thread(function, *args, **kwargs):
    thread_task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    return await _await_thread_task(thread_task)


async def _await_status_write(function, *args, **kwargs):
    """Status writes stay in the shutdown barrier until their thread returns."""
    thread_task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    _status_write_tasks.add(thread_task)
    thread_task.add_done_callback(_status_write_tasks.discard)
    return await _await_thread_task(thread_task)


async def _await_status_writes() -> None:
    while _status_write_tasks:
        tasks = tuple(_status_write_tasks)
        await asyncio.gather(*tasks, return_exceptions=True)
        _status_write_tasks.difference_update(task for task in tasks if task.done())


def _shutdown_task_done(task: asyncio.Task) -> None:
    _shutdown_tasks.discard(task)


def _save_headline_aliases(result, articles) -> list:
    """A new fiche named otherwise than the headline it was added from ('Acme Labs Raises $5M' -> fiche 'Zorbo'):
    keep the headline's name as an alias so the next article under that name matches this fiche, not a new add.
    The name comes from the /review label rule (news_rematch.candidate_name, no model); name_aliases.save drops
    one equal to the fiche's own names. 'curated': the article-to-site pairing is the /review « Ajouter » decision."""
    from funding import name_aliases
    found = {}
    for a in articles:
        name = news_rematch.candidate_name(a.get("title"), a.get("category"))
        if name and a.get("url"):
            found.setdefault(name, a["url"])
    return name_aliases.save(result, found, "curated") if found else []


async def _run_ingestion_success_followups(row_id, result) -> None:
    """Run post-success links without turning a completed ingestion into an error."""
    # The article that made the owner add this startup, if there was one (migration 033):
    # it has been waiting on this queue row, and the startup it is about now exists. Its own
    # try/except -- a startup that is in the base must not be reported as a failure because
    # the article could not be relinked.
    try:
        startup_id = (result or {}).get("id")
        if startup_id:
            linked = await _await_status_write(link_news_items_for_ingestion, row_id, startup_id)
            for article in linked:
                print(f"[ingestion worker] row {row_id}: article {article['id']} now points at "
                      f"{result.get('name') or startup_id}")
            if linked and result.get("action") == "saved":
                try:
                    _save_headline_aliases(result, linked)
                except Exception as e:
                    print(f"[ingestion worker] row {row_id}: headline alias not saved: {type(e).__name__}: {e}",
                          flush=True)
    except Exception as e:
        print(f"[ingestion worker] row {row_id}: could not link the waiting article(s): "
              f"{type(e).__name__}: {e}\n{traceback.format_exc()}", flush=True)
    # Other outlets' articles about the same startup, left 'unknown' because it did not exist yet
    # when they arrived (news_rematch.py): linked when the shared deterministic matcher names THIS
    # startup and only it. Its own handler: never a failed ingestion over a news link.
    try:
        startup_id = (result or {}).get("id")
        if startup_id:
            await _await_status_write(news_rematch.link_for_new_startup, startup_id)
    except Exception as e:
        print(f"[ingestion worker] row {row_id}: could not rematch unknown articles: "
              f"{type(e).__name__}: {e}\n{traceback.format_exc()}", flush=True)
    # The deals whose counterparty this startup was added to be (migration 034). Its own
    # handler for the same reason as above, and because funding_counterparty_links may not
    # exist yet on a deployment that has not applied 029.
    try:
        startup_id = (result or {}).get("id")
        if startup_id:
            await _await_status_write(_settle_queued_counterparties, row_id, startup_id)
    except Exception as e:
        print(f"[ingestion worker] row {row_id}: could not settle the counterparty(ies): "
              f"{type(e).__name__}: {e}\n{traceback.format_exc()}", flush=True)


async def _persist_late_ingestion_result(row_id, result, timeout_recorded, timeout_message) -> bool:
    await timeout_recorded.wait()
    try:
        repaired = await _await_status_write(mark_done_if_timeout_error, row_id, timeout_message, result)
        if not repaired:
            print(f"[ingestion worker] late result for row {row_id} was not applied: row changed after timeout", flush=True)
            return False
        await _run_ingestion_success_followups(row_id, result)
        return True
    except Exception as error:
        print(f"[ingestion worker] late result for row {row_id} could not be saved: {error}", flush=True)
        return False


def _drop_late_row(row_id: int, generation: int) -> None:
    if _late_ingestion_row_generations.get(row_id) == generation:
        _late_ingestion_row_generations.pop(row_id, None)
        _late_ingestion_row_ids.discard(row_id)


def _late_repair_done(task: asyncio.Task, row_id: int, generation: int) -> None:
    _late_ingestion_tasks.discard(task)
    if generation != _lifecycle_generation:
        _drop_late_row(row_id, generation)
        return
    if task.cancelled():
        return
    try:
        repaired = task.result()
    except Exception as error:
        print(f"[ingestion worker] late repair task failed: {error}", flush=True)
        return
    if repaired:
        _drop_late_row(row_id, generation)


def _late_ingestion_done(task: asyncio.Task, row_id: int, timed_out: list[bool], timeout_recorded,
                         timeout_message: str, generation: int) -> None:
    _late_ingestion_tasks.discard(task)
    if _shutting_down or generation != _lifecycle_generation:
        _drop_late_row(row_id, generation)
        return
    if task.cancelled():
        if timed_out[0]:
            _drop_late_row(row_id, generation)
        return
    try:
        result = task.result()
    except Exception as error:
        if not timed_out[0]:
            print(f"[ingestion worker] row {row_id} failed: {type(error).__name__}: {error}", flush=True)
        else:
            _drop_late_row(row_id, generation)
        return
    if timed_out[0]:
        # The timeout changed the row to error; a late successful to_thread must repair the queue result.
        repair_task = asyncio.create_task(
            _persist_late_ingestion_result(row_id, result, timeout_recorded, timeout_message)
        )
        _late_ingestion_tasks.add(repair_task)
        repair_task.add_done_callback(
            lambda task, row_id=row_id, generation=generation:
            _late_repair_done(task, row_id, generation)
        )


def _requester_over_cap(row: dict) -> bool:
    """The original requester's own daily cap, as /api/ingest and the portfolio route enforce it."""
    from web.routes import api
    caps = {"review-agent": api.AGENT_INGESTIONS_PER_DAY, api.DRAIN_AGENT_TAG: api.DRAIN_INGESTIONS_PER_DAY,
            api.PORTFOLIO_AGENT_TAG: api.PORTFOLIO_AGENT_INGESTIONS_PER_DAY}
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    tag, user_id = row.get("requested_by_agent"), row.get("requested_by_user_id")
    if tag:
        return tag in caps and count_agent_ingestions_since_tag(since, tag) >= caps[tag]
    if user_id is None or (get_user_by_id(user_id) or {}).get("is_owner"):
        return False
    return auth.ingestion_quota_reached(user_id)


def _enqueue_forward(row_id, url: str) -> tuple[dict | None, bool]:
    row = get_ingestion(row_id)
    # One hop: a row that is itself a forward fails as before, so redirects never chain.
    if not row or get_forwarding_ingestion(row_id) or _requester_over_cap(row):
        return None, False
    return enqueue_ingestion(url, row.get("requested_by_user_id"), requested_by_agent=row.get("requested_by_agent"))


async def _forward_rebrand(row_id, error: Exception) -> dict | None:
    """An off-domain redirect to an unknown, non-parked site with no deal and no old content
    (acquired_site.RebrandForward) is most often a rebrand: queue the destination once, under the same requester,
    and return the original row's 'done' result. None -> the row fails with the redirect message, as before.
    The destination goes through the normal admission + identity gates. REBRAND_FORWARD=0 turns this off."""
    if not isinstance(error, acquired_site.RebrandForward) or os.environ.get("REBRAND_FORWARD") == "0":
        return None
    try:
        new_row, is_new = await _await_status_write(_enqueue_forward, row_id, error.url)
    except Exception as e:      # fail closed: a cap or chain check that cannot be read never forwards
        print(f"[ingestion worker] row {row_id}: rebrand forward skipped: {type(e).__name__}: {e}", flush=True)
        return None
    if new_row is None:
        return None
    if is_new:
        _tracked_ingestion_ids.add(new_row["id"])
        await _ingestion_queue.put((new_row["id"], new_row["url"], new_row.get("requested_by_user_id")))
    print(f"[ingestion worker] row {row_id}: redirect forwarded to queue row {new_row['id']} ({error.url})", flush=True)
    return {"action": "forwarded", "forwarded_to_queue_id": new_row["id"],
            "forwarded_to": normalize_domain(error.url), "redirect_message": str(error)}


_RECONCILE_INTERVAL_S = 300


# How often the curated media's feeds are polled (migration 026). 0 (or any
# non-positive value) turns the in-app refresher off entirely, for a
# deployment that would rather drive `python news.py --refresh` from cron.
_NEWS_REFRESH_INTERVAL_S = int(os.environ.get("NEWS_REFRESH_INTERVAL_S", "1800"))
# Lets the boot sweep and the first ingestions settle before an outbound
# fetch of every feed piles on top of them.
_NEWS_FIRST_REFRESH_DELAY_S = 15

# Hard ceiling on one ingestion (2026-09-28): the worker is the only consumer
# (concurrency=1), so a single hung ingest froze the whole queue -- staplit.com
# sat in 'processing' with zero Mistral calls logged while 43 rows waited behind
# it. Observed durations on a 222-URL batch: median 15s, p99 ~106s, max ~241s,
# so 10 min leaves ample room for Mistral rate-limit backoff. On timeout the
# async part (scrape/Playwright) is cancelled; if the hang is inside
# ingest()'s asyncio.to_thread(_ingest_sync) that thread cannot be killed and
# may still finish later, so a row is marked error only until the late task returns; a successful late result repairs
# the queue to done without starting a second same-domain ingest.
_INGEST_TIMEOUT_S = 600


# ── Press/funding collection, out of the ingestion's way (2026-10-18) ───────
#
# Why there is a worker at all: main._with_funding used to call
# funding.hook.collect_for_startup() inline, inside the ingestion worker's
# thread, and Google News' rate limit on URL decoding made that collection
# longer than _INGEST_TIMEOUT_S above. Real trace on "David Energy"
# (2026-10-17): funding/fetch.py paused 144s, then 300s, then 900s; the row was
# killed at 600s and marked 'error' even though the startup had been scraped,
# classified and linked correctly ten minutes earlier. See main.py's
# FUNDING_QUEUED comment and migration 047 for the full story.
#
# Spacing, not parallelism: the root cause IS a rate limit, so one startup at a
# time with a pause between two collections is the only shape that helps. Two
# clocks, deliberately:
#   _FUNDING_SPACING_S  -- between two collections inside one pass. 120s keeps
#                          roughly 30 startups/hour, which is well under what
#                          made Google start throttling (50+ items back to back).
#   _FUNDING_SCAN_INTERVAL_S -- between two scans, once a pass runs out of
#                          candidates. Rescanning costs 5 paginated compspro
#                          requests, so it is not done per startup.
_FUNDING_SPACING_S = int(os.environ.get("FUNDING_WORKER_SPACING_S", "120"))
_FUNDING_SCAN_INTERVAL_S = int(os.environ.get("FUNDING_WORKER_SCAN_INTERVAL_S", "1800"))
# Lets the boot sweep's ingestions and the first news refresh go first: a
# brand-new startup's own collection is worth more than a backlog entry's.
_FUNDING_FIRST_PASS_DELAY_S = 60
# Candidates taken per scan. A cap rather than the whole backlog so a pass is
# bounded in time (50 * 120s ~ 1.7h today) and so a code change reaches the
# running loop within a day instead of a week. The environment is read when a
# pass starts, which makes a restart enough to change it without a deploy.
_FUNDING_BATCH = 50
# Keep operator overrides bounded: 100 * 120s is still a finite pass while
# preventing one environment mistake from purchasing the whole backlog.
_FUNDING_BATCH_MAX = 100
_FUNDING_BATCH_ENV = "FUNDING_WORKER_BATCH_SIZE"

# The first half of a pass is reserved for the newest due startups. The other
# half is always taken from the oldest due backlog, so a stream of new imports
# cannot starve historical work. A batch of one deliberately serves the oldest
# backlog: there is no way to reserve both classes in one item, and fairness is
# safer than making the priority class permanently win.
_FUNDING_PRIORITY_SHARE = 0.5
_last_funding_scan_stats: dict = {}

# P3 shadow run (2026-12-11): a daily, read-only Linkup-only discovery pass logged to funding_shadow_linkup for
# the week-long comparison. Never writes to funding_rounds/round_investors. Off unless LINKUP_SHADOW=1 (see
# funding/shadow_linkup.py); started here, like the other collectors, so a deploy carries it without a crontab.
_LINKUP_SHADOW_INTERVAL_S = int(os.environ.get("LINKUP_SHADOW_INTERVAL_S", str(24 * 3600)))
_LINKUP_SHADOW_FIRST_DELAY_S = 120


def _note_progress(loop_name: str, **details) -> None:
    """Progress telemetry must never change the behavior of a worker loop."""
    try:
        heartbeat.note_progress(loop_name, **details)
    except Exception:
        pass


def funding_batch_size() -> int:
    """Return the safe positive batch size for the next funding pass.

    Malformed, empty and non-positive values preserve the production default
    instead of disabling the worker or accidentally making an unbounded pass.
    Positive overrides are capped at _FUNDING_BATCH_MAX so a pass remains bounded.
    """
    raw = os.environ.get(_FUNDING_BATCH_ENV, "").strip()
    if not raw:
        return _FUNDING_BATCH
    try:
        value = int(raw)
    except ValueError:
        return _FUNDING_BATCH
    return min(value, _FUNDING_BATCH_MAX) if value > 0 else _FUNDING_BATCH


def _created_at(row: dict) -> datetime | None:
    """Parse an existing compspro.created_at value; malformed values are backlog."""
    value = row.get("created_at")
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _select_funding_candidates(rows: list[dict], limit: int) -> list[dict]:
    """Select a bounded, fair mix of recent and historical due rows.

    Recent rows (by compspro.created_at) fill at most half of a pass and are
    placed first. The remainder is the oldest due backlog, so each pass makes
    monotonic progress through old rows even when recent imports keep arriving.
    Rows without usable metadata are conservative backlog rows.
    """
    if limit <= 0 or not rows:
        return []

    dated = [(row, _created_at(row)) for row in rows]
    recent = sorted(
        ((row, stamp) for row, stamp in dated if stamp is not None),
        key=lambda item: (item[1], str(item[0].get("id") or "")),
        reverse=True,
    )
    priority_slots = min(len(recent), int(limit * _FUNDING_PRIORITY_SHARE))
    priority = [row for row, _ in recent[:priority_slots]]
    priority_object_ids = {id(row) for row in priority}

    backlog = [row for row in rows if id(row) not in priority_object_ids]
    backlog.sort(
        key=lambda row: (
            _created_at(row) is not None,
            _created_at(row) or datetime.min.replace(tzinfo=timezone.utc),
            str(row.get("id") or ""),
        )
    )
    return priority + backlog[:limit - len(priority)]


def funding_worker_enabled() -> bool:
    """Explicit opt-in: deploying code must not start a paid historical catch-up.

    FUNDING_ON_INGEST remains the hook's payment permission; FUNDING_WORKER=1
    separately approves automatic collection after backlog and budget validation.
    Missing, zero or malformed worker flags all leave the collector disabled.
    """
    return (os.environ.get("FUNDING_WORKER", "").strip() == "1"
            and os.environ.get("FUNDING_ON_INGEST") == "1")


async def _ingestion_worker() -> None:
    """Consumes _ingestion_queue one row at a time (concurrency=1) -- exactly one
    worker coroutine, so Mistral rate limits are absorbed by this serialization
    rather than hit concurrently by overlapping background ingests (AC #3). Every
    status transition is written to the DB immediately via storage.py (AD-1) --
    the DB is the source of truth, this in-process queue is just a low-latency
    trigger and is disposable (see _lifespan's startup-recovery sweep, AC #4).

    Code review (2026-08-28): the whole loop body is wrapped in try/except so a
    transient DB/network error on one row can't kill the sole worker coroutine
    for the rest of the process's life -- previously mark_processing/mark_done/
    mark_error could raise straight out of the loop with nothing to catch it.
    Supabase calls are wrapped in asyncio.to_thread since they're synchronous
    and would otherwise block the event loop for every other request.
    """
    while True:
        row_id, url, requested_by_user_id = await _ingestion_queue.get()
        result = None
        timed_out = [False]
        timeout_recorded = asyncio.Event()
        timeout_message = f"Ingestion abandonnée après {_INGEST_TIMEOUT_S // 60} min sans aboutir (site bloquant ou appel figé)."
        progress = {"row_id": row_id, "result": "error"}
        try:
            try:
                await _await_status_write(mark_processing, row_id)
            except Exception as e:
                # Code review (2026-08-29): without this fallback, a row whose
                # mark_processing write fails is dropped from the in-memory
                # queue but left at 'queued' (or 'processing' if the write
                # actually landed) in the DB -- neither a fresh /api/ingest
                # (which refuses to re-push an already-queued/processing row)
                # nor the Story 6.3 retry button (which only accepts 'error'
                # rows) can ever recover it; only a full app restart's
                # recovery sweep can. Marking it 'error' instead makes the
                # failure visible and retriable from the UI.
                progress["error"] = f"{type(e).__name__}: {e}"
                print(f"[ingestion worker] mark_processing failed for row {row_id} ({url}), marking as error instead of leaving it stuck at 'queued'/'processing': {e}\n{traceback.format_exc()}", flush=True)
                await _await_status_write(mark_error, row_id, f"Failed to mark as processing: {e}")
                continue
            try:
                # interactive=False: no browser is waiting on a background job,
                # so it can use main.ingest()'s more patient batch retry/timeout
                # budget instead of the tight one meant to keep a browser client
                # from stalling -- the default (interactive=True) would give up
                # on a transient Mistral rate limit faster than necessary here.
                ingest_task = asyncio.create_task(ingest_startup(
                    url, interactive=False, added_by_user_id=requested_by_user_id, ingestion_queue_id=row_id
                ))
                _late_ingestion_tasks.add(ingest_task)
                ingest_task.add_done_callback(
                    lambda task, row_id=row_id, timed_out=timed_out, timeout_recorded=timeout_recorded,
                    timeout_message=timeout_message, generation=_lifecycle_generation:
                    _late_ingestion_done(task, row_id, timed_out, timeout_recorded, timeout_message, generation)
                )
                result = await asyncio.wait_for(
                    asyncio.shield(ingest_task),
                    timeout=_INGEST_TIMEOUT_S,
                )
            except asyncio.TimeoutError:
                timed_out[0] = True
                progress["error"] = "TimeoutError"
                print(f"[ingestion worker] row {row_id} ({url}) exceeded {_INGEST_TIMEOUT_S}s, marking as error and moving on")
                async with _late_retry_gate:
                    _late_ingestion_row_ids.add(row_id)
                    _late_ingestion_row_generations[row_id] = _lifecycle_generation
                    try:
                        await _await_status_write(mark_error, row_id, timeout_message)
                    except Exception as error:
                        print(f"[ingestion worker] could not mark timeout for row {row_id}: "
                              f"{type(error).__name__}: {error}", flush=True)
                    finally:
                        timeout_recorded.set()
            except Exception as e:
                progress["error"] = f"{type(e).__name__}: {e}"
                # the row's error_message keeps the message; the journal gets where it came from
                print(f"[ingestion worker] row {row_id} ({url}) failed: {type(e).__name__}: {e}\n"
                      f"{traceback.format_exc()}", flush=True)
                forwarded = await _forward_rebrand(row_id, e)
                try:
                    if forwarded is not None:
                        await _await_status_write(mark_done, row_id, forwarded)
                except Exception:
                    forwarded = None
                if forwarded is None:
                    await _await_status_write(mark_error, row_id, str(e))
            else:
                try:
                    await _await_status_write(mark_done, row_id, result)
                except Exception as e:
                    progress["error"] = f"{type(e).__name__}: {e}"
                    # Code review (2026-08-29): ingest_startup already succeeded
                    # but persisting 'done' failed (storage._set_ingestion_status
                    # already retries transient errors -- this is the case where
                    # even that gave up). Without this fallback the row stays at
                    # 'processing' forever with no requeue, showing a permanently
                    # spinning badge. Marking it 'error' instead makes the failure
                    # visible and stops the next restart's recovery sweep from
                    # silently re-running the whole pipeline for a startup that
                    # already finished.
                    print(f"[ingestion worker] mark_done failed for row {row_id} ({url}), marking as error instead of leaving it stuck at 'processing': {e}\n{traceback.format_exc()}", flush=True)
                    await _await_status_write(mark_error, row_id, f"Ingestion succeeded but saving the result failed: {e}")
                else:
                    progress["result"] = "ok"
                    await _run_ingestion_success_followups(row_id, result)
        except Exception as e:
            print(f"[ingestion worker] unexpected failure on row {row_id} ({url}): {e}\n{traceback.format_exc()}", flush=True)
        finally:
            _note_progress("ingestion_worker", **progress)
            _tracked_ingestion_ids.discard(row_id)
            _ingestion_queue.task_done()
            # a new startup can take a company off /review, and its waiting article or deal with it
            manual_review.invalidate_pending_count()
            try:
                from web.routes.api import invalidate_graph_all_cache
                invalidate_graph_all_cache()
            except Exception:
                pass


async def _ingestion_reconciler() -> None:
    """Periodic version of _lifespan's startup-recovery sweep -- catches a row
    that gets orphaned *while the app keeps running*, not just across a
    restart.

    A 'queued' row can lose its spot in the in-memory _ingestion_queue without
    ever reaching the worker: api_ingest's insert-then-push is two steps
    (storage.enqueue_ingestion's DB insert, then queue.put()), and if the
    insert's response is lost to a transient error (this environment's
    Supabase client hits httpx.RemoteProtocolError: Server disconnected
    often enough to see in practice) after the insert already committed
    server-side, the exception fires before queue.put() ever runs. asyncio.
    shield (see api_ingest) only protects against the *caller* disconnecting
    mid-request; it does nothing for this case. Previously the only recovery
    was a full app restart (_lifespan's sweep) -- meaning a demo user's
    ingestion could silently vanish behind a permanently-spinning "queued"
    badge with no way to retry it (api_retry_ingestion only accepts
    status='error' rows, deliberately, since re-pushing a row that's still
    legitimately in flight would run main.ingest() twice).

    _tracked_ingestion_ids is how this tells "genuinely in flight" apart from
    "orphaned": every push (here, _lifespan's sweep, api_ingest,
    api_retry_ingestion) adds its row id before/with the queue.put(), and the
    worker discards it once the row leaves 'queued'/'processing'. A pending
    DB row whose id isn't in that set was never pushed (or its push was lost)
    and is safe to push now without risking a duplicate run.
    """
    while True:
        await asyncio.sleep(_RECONCILE_INTERVAL_S)
        recovered = 0
        try:
            pending = await _await_to_thread(get_pending_ingestions)
        except Exception as e:
            print(f"[ingestion reconciler] sweep failed, will retry next interval: {e}\n{traceback.format_exc()}", flush=True)
            continue
        for row in pending:
            if row["id"] in _tracked_ingestion_ids or row["id"] in _late_ingestion_row_ids:
                continue
            print(f"[ingestion reconciler] recovering orphaned row {row['id']} ({row['url']}), stuck at '{row['status']}' with no in-memory tracker")
            _tracked_ingestion_ids.add(row["id"])
            await _ingestion_queue.put((row["id"], row["url"], row.get("requested_by_user_id")))
            recovered += 1
        _note_progress("ingestion_reconciler", recovered=recovered)


async def _push_queued(rows) -> int:
    """Hand the worker the ingestion_queue rows written outside a request (site_finder's automatic adds), each
    once: a row already tracked -- pushed by the reconciler in between, say -- is skipped, and tracking it before
    the put is what keeps the reconciler from pushing it a second time. Both run on this one event loop, so the
    check-then-add cannot interleave. -> how many were pushed."""
    pushed = 0
    for row_id, url in rows:
        if row_id in _tracked_ingestion_ids:
            continue
        _tracked_ingestion_ids.add(row_id)
        await _ingestion_queue.put((row_id, url, None))
        pushed += 1
    return pushed


def _settle_queued_counterparties(row_id: int, startup_id: str) -> int:
    """Turn the pairs an ingestion was carrying into counterparty decisions (migration 034). -> how many.

    Synchronous and kept out of the worker body so the worker stays one readable loop; called through
    asyncio.to_thread like every other Supabase call here."""
    from funding import links
    from storage import _client, take_queued_counterparty_decisions
    pairs = take_queued_counterparty_decisions(row_id)
    if not pairs:
        return 0
    client = _client()
    for pair in pairs:
        links.decide(client, pair["acquirer_key"], pair["target_key"], pair["side"], startup_id)
        print(f"[ingestion worker] row {row_id}: {pair['side']} of "
              f"({pair['acquirer_key']} -> {pair['target_key']}) is now this startup")
    return len(pairs)


async def _news_refresher() -> None:
    """Polls the curated media's RSS/Atom feeds and classifies what is new
    (news.refresh_all), so the home page's news section is served from the DB
    rather than fetched per page view.

    Runs in the same process as the ingestion worker but needs no queue: a pass
    is idempotent (news_items.url_key is unique and already-seen articles are
    filtered out before any classification happens), so a pass overlapping a
    manual `python news.py --refresh` costs a wasted fetch at worst, never a
    duplicate row or a duplicate Jev call. Every failure is swallowed and
    retried next interval -- one unreachable feed must not kill the loop, and
    news.refresh_all already isolates sources from each other.
    """
    await asyncio.sleep(_NEWS_FIRST_REFRESH_DELAY_S)
    while True:
        try:
            totals = await _await_to_thread(news.refresh_all)
            _note_progress("news_refresher", **(totals or {}))
            if totals["new"] or totals["failed"]:
                print(f"[news refresher] {totals['sources']} sources ({totals['failed']} failed), "
                      f"{totals['new']} new items, {totals['kept']} kept as a deal event, "
                      f"{totals['jev_calls']} Jev calls")
        except Exception as e:
            print(f"[news refresher] pass failed, will retry next interval: {e}\n{traceback.format_exc()}", flush=True)
        # Draining the extraction queue rides on this loop rather than on a task of its own
        # (migration 030): the queue is only ever filled by the pass just above, so a second
        # timer would spend most of its wake-ups finding nothing. Its own try/except because
        # it spends on Mistral and fetches third-party pages -- neither may cost the feed
        # sweep its next pass -- and it is off unless NEWS_FACTS=1.
        # Looking for the site of the companies the queues name (migration 031) rides on the same loop and for
        # the same reason: the names it searches can only come from the sweep above. Its own try/except -- it
        # fetches third-party pages and pays Jev -- and off unless SITE_FINDER=1.
        if site_finder.enabled():
            try:
                totals = await _await_to_thread(site_finder.process_pending)
                if totals["seen"]:
                    print(f"[site finder] {totals['seen']} noms, {totals['proposed']} proposition(s), "
                          f"{totals['auto_added']} ajout(s) automatique(s), "
                          f"{totals['none']} sans candidat, {totals['already_in_map']} déjà dans la carte, "
                          f"{totals['errors']} échec(s), {totals['jev_calls']} appel(s) Jev")
                # A site the pass was certain of went into ingestion_queue from its thread (site_finder.auto_add);
                # the worker queue is this loop's to touch, so the push happens here, as api_ingest's does.
                await _push_queued(totals.get("queued") or [])
            except Exception as e:
                print(f"[site finder] pass failed, will retry next interval: {e}\n{traceback.format_exc()}", flush=True)
        if news_facts.enabled():
            try:
                totals = await _await_to_thread(news_facts.process_pending)
                if totals["seen"]:
                    print(f"[news facts] {totals['seen']} articles, {totals['extracted']} extracted "
                          f"({totals['inserted']} rounds added, {totals['enriched']} enriched), "
                          f"{totals['no_round']} without a round, {totals['errors']} failed, "
                          f"${totals['cost_usd']:.4f}")
            except Exception as e:
                print(f"[news facts] pass failed, will retry next interval: {e}\n{traceback.format_exc()}", flush=True)
        # Repairs a missed link_for_new_startup call (2026-10-30): pure regex over the backlog, no LLM cost,
        # so it rides this loop unconditionally rather than needing its own opt-in flag.
        try:
            totals = await _await_to_thread(news_rematch.rematch_safe_backlog)
            if totals["linked"]:
                print(f"[news rematch] backlog sweep: {totals['linked']} article(s) linked of {totals['seen']} 'unknown'")
        except Exception as e:
            print(f"[news rematch] backlog sweep failed, will retry next interval: {e}\n{traceback.format_exc()}", flush=True)
        try:
            totals = await _await_to_thread(news_rematch.rematch_article_bodies)
            if totals["read"]:
                print(f"[news rematch] body: {totals['linked']} linked / {totals['read']} read "
                      f"of {totals['eligible']} eligible")
        except Exception as e:
            print(f"[news rematch] body pass failed: {e}\n{traceback.format_exc()}", flush=True)
        try:
            totals = await _await_to_thread(news_rematch.propose_body_anchor_candidates)
            if totals["read"]:
                print(f"[news rematch] body anchor: {totals['proposed']} proposed / {totals['read']} read "
                      f"of {totals['eligible']} eligible")
        except Exception as e:
            print(f"[news rematch] body anchor pass failed: {e}\n{traceback.format_exc()}", flush=True)
        manual_review.invalidate_pending_count()   # new articles can mean new lines on /review
        await asyncio.sleep(_NEWS_REFRESH_INTERVAL_S)


def _funding_candidates(limit: int | None = None) -> list[dict]:
    """The startups whose press is still missing and that may be tried now.

    DERIVED from state, not read from a queue: a candidate is a compspro startup with no row in the
    authoritative funding_checks: Supabase when FUNDING_READ=supabase, SQLite otherwise.
    Both Supabase tables are selected in SQL and only the bounded batch's
    metadata is transferred. An authoritative RPC or detail read, or the
    attempts-table read on SQLite, aborts the entire scan; SQLite is NEVER a
    fallback for Supabase.

    Minus whatever the backoff says is not due yet (migration 047): without that subtraction a
    startup that fails every time would be re-collected -- and re-paid -- on every pass.

    Synchronous: everything it touches (Supabase, SQLite) is blocking, so the worker calls it
    through asyncio.to_thread like every other DB call in this module.
    """
    global _last_funding_scan_stats
    from funding import catchup, hook, store
    from funding import panel
    requested_limit = funding_batch_size() if limit is None else max(0, limit)
    if panel.read_source() == "supabase":
        rows, counters = catchup.funding_worker_scan(requested_limit)
        selected = rows
        pending_count = counters["pending"]
        due_count = counters["due"]
        backoff_count = counters["backoff"]
        given_up_count = counters["given_up"]
        _last_funding_scan_stats = {
            "total_candidates": counters["total_candidates"],
            "pending": pending_count,
            "due": due_count,
            "backoff": backoff_count,
            "given_up": given_up_count,
            "selected": len(selected),
            "remaining_backlog": pending_count - len(selected),
            "actionable_backlog": due_count,
            "scan_pending": pending_count,
            "scan_due": due_count,
            "scan_backoff": backoff_count,
            "scan_given_up": given_up_count,
            "scan_actionable_backlog": due_count,
            "scan_status": "ok",
            "scan_error": None,
            "last_scan_error": None,
        }
        print(f"[funding worker] total_candidates={counters['total_candidates']} pending={pending_count} "
              f"due={due_count} selected={len(selected)} remaining_backlog={pending_count - len(selected)} "
              f"backoff={backoff_count} given_up={given_up_count} actionable_backlog={due_count}", flush=True)
        return selected
    rows = catchup.compspro_rows()
    conn = store.connect(hook.db_path())
    try:
        pending = catchup.missing(conn, rows)
    finally:
        conn.close()
    attempts = get_funding_collect_attempts()
    due = [r for r in pending if funding_collect_due(attempts.get(store.startup_id(r)))]
    given_up = sum(
        1 for r in pending
        if attempts.get(store.startup_id(r)) and not attempts[store.startup_id(r)].get("next_attempt_at")
    )
    backoff = len(pending) - len(due) - given_up
    selected = _select_funding_candidates(due, requested_limit)
    _last_funding_scan_stats = {
        "total_candidates": len(rows),
        "pending": len(pending),
        "due": len(due),
        "backoff": backoff,
        "given_up": given_up,
        "selected": len(selected),
        "remaining_backlog": len(pending) - len(selected),
        "actionable_backlog": len(due),
        # These names make it explicit that the values describe the scan before
        # this batch ran, not a post-pass read of the live backlog.
        "scan_pending": len(pending),
        "scan_due": len(due),
        "scan_backoff": backoff,
        "scan_given_up": given_up,
        "scan_actionable_backlog": len(due),
        "scan_status": "ok",
        "scan_error": None,
        "last_scan_error": None,
    }
    print(f"[funding worker] total_candidates={len(rows)} pending={len(pending)} due={len(due)} "
          f"selected={len(selected)} remaining_backlog={len(pending) - len(selected)} "
          f"backoff={backoff} given_up={given_up} actionable_backlog={len(due)}", flush=True)
    return selected


def _funding_failure_reason(summary: dict) -> str:
    """Serialize a useful failure diagnostic, never json.dumps(None) -> ``null``."""
    details = {}
    error = summary.get("error")
    if error not in (None, "", "null"):
        details["error"] = error
    published = summary.get("published")
    if published not in (None, "", "null"):
        details["published"] = published
    incomplete_reason = summary.get("incomplete_reason")
    if incomplete_reason not in (None, "", "null"):
        details["incomplete_reason"] = incomplete_reason
    if "published" in summary and incomplete_reason in (None, "", "null"):
        details["code"] = "publication_incomplete" if published is False else "incomplete_result"
    if details:
        return json.dumps(details, ensure_ascii=False, sort_keys=True, default=str)
    if "published" in summary:
        return "publication_incomplete" if summary.get("published") is False else "incomplete_result"
    return "incomplete_result"


def _collect_one_funding(row: dict) -> dict:
    """Collect one startup's press and keep the backoff book. -> the hook's summary.

    collect_for_startup never raises (see funding/hook.py's docstring: even SystemExit from a missing
    MISTRAL_API_KEY comes back as a dict), so the try/except here is for the bookkeeping around it --
    and for the day that guarantee is broken by accident. A success deletes the attempt row; anything
    else keeps the reserved attempt and backoff, including publication failures. A completed
    local collection is projected directly instead of repeating gather/fetch/extract/post.
    """
    from funding import hook, panel
    needs_publication = panel.read_source() == "supabase" or hook.publish_after()
    if panel.read_source() == "supabase" and not hook.publish_after():
        raise RuntimeError("Supabase worker requires publication enabled")
    startup_id = row.get("id") or ""
    reservation = record_funding_collect_failure(startup_id, "reserved before collection", require_due=True)
    if reservation is None:
        return {"status": "not_due"}
    try:
        from funding.hook import collect_for_startup, resume_publication
        summary = resume_publication(row)
        if summary is None:
            summary = collect_for_startup(row) or {}
    except (Exception, SystemExit) as e:                      # defensive: the hook promises not to
        summary = {"error": f"{type(e).__name__}: {e}"}       # raise, this makes a broken promise cheap
    publication_ok = summary.get("published") is True if needs_publication else summary.get("published", True) is True
    if summary.get("complete") and not summary.get("error") and publication_ok:
        clear_funding_collect_attempts(startup_id)
    else:
        from storage import update_funding_collect_error
        update_funding_collect_error(startup_id, _funding_failure_reason(summary))
    return summary


def _funding_summary_succeeded(summary: dict) -> bool:
    """Match _collect_one_funding's completion gate for progress accounting."""
    if not summary.get("complete") or summary.get("error"):
        return False
    from funding import hook, panel
    needs_publication = panel.read_source() == "supabase" or hook.publish_after()
    if needs_publication:
        return summary.get("published") is True
    return summary.get("published", True) is True


async def _funding_worker() -> None:
    """Collects the press of the startups that have none, one at a time, forever.

    Shaped like _news_refresher rather than like _ingestion_worker: there is no queue to consume
    because the work is derived (see _funding_candidates), so this is a timer, not a consumer. One
    pass = one scan + up to _FUNDING_BATCH collections spaced by _FUNDING_SPACING_S; between passes
    it waits _FUNDING_SCAN_INTERVAL_S.

    Every failure is swallowed and retried on a later pass, at three levels: the scan (Supabase down
    at that minute must not kill the loop for the rest of the process's life), each collection (one
    startup Google has nothing on must not stop the 70 behind it), and the persistent backoff that
    stops a hopeless startup from being retried at all. The one thing that must NOT be swallowed is
    CancelledError -- shutdown has to be able to stop this loop -- and since it is a BaseException on
    3.11 the bare `except Exception` clauses below already let it through.
    """
    await asyncio.sleep(_FUNDING_FIRST_PASS_DELAY_S)
    while True:
        global _last_funding_scan_stats
        _last_funding_scan_stats = {}
        try:
            candidates = await _await_to_thread(_funding_candidates)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
            print(f"[funding worker] scan failed, will retry next interval: {e}\n{traceback.format_exc()}", flush=True)
            # A failed authoritative read is not an empty backlog. Publish only
            # an explicit unavailable state; never manufacture zero counters.
            scan = {"scan_status": "error", "scan_error": error, "last_scan_error": error}
            _last_funding_scan_stats = scan
            candidates = []
        else:
            scan = _last_funding_scan_stats or {
                "total_candidates": len(candidates),
                "pending": len(candidates),
                "due": len(candidates),
                "backoff": 0,
                "given_up": 0,
                "selected": len(candidates),
                "remaining_backlog": len(candidates),
                "actionable_backlog": len(candidates),
                "scan_pending": len(candidates),
                "scan_due": len(candidates),
                "scan_backoff": 0,
                "scan_given_up": 0,
                "scan_actionable_backlog": len(candidates),
                "scan_status": "ok",
                "scan_error": None,
                "last_scan_error": None,
            }
            scan.setdefault("scan_status", "ok")
            scan.setdefault("scan_error", None)
            scan.setdefault("last_scan_error", scan.get("scan_error"))
            scan.setdefault("scan_pending", scan.get("pending"))
            scan.setdefault("scan_due", scan.get("due"))
            scan.setdefault("scan_backoff", scan.get("backoff"))
            scan.setdefault("scan_given_up", scan.get("given_up"))
            scan.setdefault("scan_actionable_backlog", scan.get("actionable_backlog"))
            _last_funding_scan_stats = scan
        completed = failed = skipped = 0
        for row in candidates:
            try:
                summary = await _await_to_thread(_collect_one_funding, row)
                if summary.get("status") == "not_due":
                    skipped += 1
                elif _funding_summary_succeeded(summary):
                    completed += 1
                else:
                    failed += 1
                print(f"[funding worker] {row.get('name') or row.get('id')}: "
                      f"rounds={summary.get('rounds', 0)} acquisitions={summary.get('acquisitions', 0)} "
                      f"news={summary.get('news', 0)} ${summary.get('cost_usd', 0):.4f}"
                      + (f" -- {summary['error']}" if summary.get("error") else "")
                      + (f" -- incomplet: {summary['incomplete_reason']}" if summary.get("incomplete_reason") else "")
                      + (f" -- publication échouée: {summary['published']}"
                         if isinstance(summary.get("published"), str) else ""), flush=True)
            except Exception as e:
                # _collect_one_funding already catches the collection itself; this catches the
                # bookkeeping and the log line, so one unexpected failure costs one startup, not the loop.
                failed += 1
                print(f"[funding worker] {row.get('name') or row.get('id')} failed outside the collection: "
                      f"{type(e).__name__}: {e}\n{traceback.format_exc()}", flush=True)
            await asyncio.sleep(_FUNDING_SPACING_S)
        if scan.get("scan_status") == "error":
            print(f"[funding worker] progress scan_status=error scan_error={scan.get('scan_error')} "
                  f"completed={completed} failed={failed} skipped={skipped}", flush=True)
            _note_progress(
                "funding_worker",
                scan_status="error",
                scan_error=scan.get("scan_error"),
                last_scan_error=scan.get("last_scan_error"),
                completed=completed,
                failed=failed,
                skipped=skipped,
            )
        else:
            remaining = max(0, scan.get("pending", len(candidates)) - completed)
            print(f"[funding worker] progress total_candidates={scan.get('total_candidates', len(candidates))} "
                  f"pending={scan.get('pending', len(candidates))} due={scan.get('due', len(candidates))} "
                  f"backoff={scan.get('backoff', 0)} given_up={scan.get('given_up', 0)} "
                  f"actionable_backlog={scan.get('actionable_backlog', scan.get('due', len(candidates)))} "
                  f"selected={len(candidates)} "
                  f"completed={completed} failed={failed} skipped={skipped} "
                  f"remaining_backlog={remaining}", flush=True)
            _note_progress(
                "funding_worker",
                total_candidates=scan.get("total_candidates", len(candidates)),
                pending=scan.get("pending", len(candidates)),
                due=scan.get("due", len(candidates)),
                backoff=scan.get("backoff", 0),
                given_up=scan.get("given_up", 0),
                actionable_backlog=scan.get("actionable_backlog", scan.get("due", len(candidates))),
                scan_pending=scan.get("scan_pending"),
                scan_due=scan.get("scan_due"),
                scan_backoff=scan.get("scan_backoff"),
                scan_given_up=scan.get("scan_given_up"),
                scan_actionable_backlog=scan.get("scan_actionable_backlog"),
                scan_status=scan.get("scan_status", "ok"),
                scan_error=scan.get("scan_error"),
                last_scan_error=scan.get("last_scan_error"),
                selected=len(candidates),
                completed=completed,
                failed=failed,
                skipped=skipped,
                remaining_backlog=remaining,
            )
        await asyncio.sleep(_FUNDING_SCAN_INTERVAL_S)


async def _linkup_shadow_loop() -> None:
    """Daily read-only P3 shadow pass (funding.shadow_linkup.run_shadow_pass): records what a Linkup-only
    discovery would have found for the week's new rounds, into funding_shadow_linkup. Never writes to the
    funding tables. A failed pass is swallowed and retried next interval; a spurious (non-shutdown)
    cancellation is logged and the loop continues rather than dying silently. Off unless LINKUP_SHADOW=1."""
    print("[linkup shadow] loop started", flush=True)
    delay = _LINKUP_SHADOW_FIRST_DELAY_S
    while not _shutting_down:
        try:
            await asyncio.sleep(delay)
            delay = _LINKUP_SHADOW_INTERVAL_S
            totals = await _await_to_thread(shadow_linkup.run_shadow_pass)
            _note_progress("linkup_shadow",
                           **{k: v for k, v in (totals or {}).items() if isinstance(v, (int, float))})
            print(f"[linkup shadow] pass: {totals}", flush=True)
        except asyncio.CancelledError:
            if _shutting_down:
                raise
            print("[linkup shadow] cancelled while not shutting down; continuing", flush=True)
            continue
        except Exception as e:
            print(f"[linkup shadow] pass failed, will retry next interval: {e}\n{traceback.format_exc()}", flush=True)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Startup-recovery sweep (AC #4): re-enqueue any row still 'queued'/
    'processing' from a previous run before the worker starts consuming new
    requests -- a crash between items must not silently strand a row forever.
    Then start the single worker coroutine (concurrency=1, AC #3) and the
    periodic reconciler that catches the same kind of orphaning without
    requiring a restart (see _ingestion_reconciler).

    Code review (2026-08-28): the sweep is wrapped in try/except so a Supabase
    outage at boot doesn't prevent the whole app (not just ingestion) from
    starting -- it logs and continues with an empty pending list instead.
    """
    global _ingestion_worker_task, _ingestion_reconciler_task, _news_refresher_task
    global _funding_worker_task, _heartbeat_task, _shutting_down, _lifecycle_generation
    global _linkup_shadow_task
    _lifecycle_generation += 1
    _shutting_down = False
    try:
        reconciled = await asyncio.to_thread(reconcile_orphaned_startup_rerolls)
    except Exception as e:
        print(f"[reroll] startup reconciliation failed, continuing: {e}\n{traceback.format_exc()}", flush=True)
    else:
        if reconciled:
            print(f"[reroll] marked {reconciled} orphaned run(s) failed after service restart", flush=True)
    try:
        pending = await asyncio.to_thread(get_pending_ingestions)
    except Exception as e:
        print(f"[ingestion worker] startup-recovery sweep failed, continuing with an empty queue: {e}\n{traceback.format_exc()}", flush=True)
        pending = []
    for row in pending:
        _tracked_ingestion_ids.add(row["id"])
        await _ingestion_queue.put((row["id"], row["url"], row.get("requested_by_user_id")))
    _ingestion_worker_task = asyncio.create_task(_ingestion_worker())
    _ingestion_reconciler_task = asyncio.create_task(_ingestion_reconciler())
    if _NEWS_REFRESH_INTERVAL_S > 0:
        _news_refresher_task = asyncio.create_task(_news_refresher())
    # The press collector (2026-10-18). Started here rather than left to a cron so the backlog it
    # heals -- the startups whose inline collection the ingestion timeout killed -- is caught by the
    # same deploy that stopped creating new ones. Its task is kept in a module global for the same
    # reason the others are: create_task() only holds a weak reference.
    if funding_worker_enabled():
        _funding_worker_task = asyncio.create_task(_funding_worker())
    if shadow_linkup.enabled():
        _linkup_shadow_task = asyncio.create_task(_linkup_shadow_loop())
    _heartbeat_task = asyncio.create_task(heartbeat.heartbeat_loop(
        lambda: {
            "ingestion_worker": _ingestion_worker_task,
            "ingestion_reconciler": _ingestion_reconciler_task,
            "news_refresher": _news_refresher_task,
            "funding_worker": _funding_worker_task,
            "linkup_shadow": _linkup_shadow_task,
        },
        lambda: {
            "ingestion_worker": True,
            "ingestion_reconciler": True,
            "news_refresher": _NEWS_REFRESH_INTERVAL_S > 0,
            "funding_worker": funding_worker_enabled(),
            "linkup_shadow": shadow_linkup.enabled(),
        },
        heartbeat.HEARTBEAT_INTERVAL_S,
    ))
    try:
        yield
    finally:
        _shutting_down = True
        tasks = {
            task for task in (
                _ingestion_worker_task, _ingestion_reconciler_task, _news_refresher_task,
                _funding_worker_task, _heartbeat_task, _linkup_shadow_task,
            ) if isinstance(task, asyncio.Task)
        }
        tasks.update(task for task in _late_ingestion_tasks if isinstance(task, asyncio.Task))
        for task in tasks:
            task.cancel()
        pending_tasks = set()
        if tasks:
            _done_tasks, pending_tasks = await asyncio.wait(tasks, timeout=_SHUTDOWN_TIMEOUT_S)
            _late_ingestion_tasks.difference_update(_done_tasks)
        await _await_status_writes()
        await asyncio.sleep(0)
        pending_tasks = {task for task in pending_tasks if not task.done()}
        _late_ingestion_tasks.difference_update(task for task in _late_ingestion_tasks if task.done())
        if pending_tasks:
            print("[ingestion worker] shutdown barrier timed out; uncancellable thread work remains tracked", flush=True)
            _shutdown_tasks.update(pending_tasks)
            for task in pending_tasks:
                task.add_done_callback(_shutdown_task_done)
        for name in ("_ingestion_worker_task", "_ingestion_reconciler_task", "_news_refresher_task",
                     "_funding_worker_task", "_heartbeat_task", "_linkup_shadow_task"):
            task = globals()[name]
            if task is None or not isinstance(task, asyncio.Task) or task.done():
                globals()[name] = None
        if not (_late_ingestion_tasks & pending_tasks):
            _late_ingestion_row_ids.clear()
            _late_ingestion_row_generations.clear()
            _tracked_ingestion_ids.clear()
        _shutting_down = bool(pending_tasks)
