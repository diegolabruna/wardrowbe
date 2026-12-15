import logging
from datetime import UTC, datetime, timedelta

from arq import cron
from arq.jobs import Job, JobStatus
from sqlalchemy import and_, or_, select, update

from app.config import get_settings
from app.logging_config import configure_logging
from app.models.item import ClothingItem, ItemStatus
from app.services.ai_service import AIService
from app.services.image_service import ImageService
from app.services.item_service import ItemService
from app.workers.db import close_db, get_db_session, init_db
from app.workers.notifications import (
    check_scheduled_notifications,
    check_wash_reminders,
    process_scheduled_notification,
    retry_failed_notifications,
    update_learning_profiles,
)
from app.workers.queues import (
    IMAGE_PROCESSING_KINDS,
    TAGGING_QUEUE,
    WORKER_MAX_TRIES,
    queue_for_kind,
)
from app.workers.settings import get_redis_settings
from app.workers.tagging import tag_item_image, worker_job_timeout_seconds

logger = logging.getLogger(__name__)

settings = get_settings()

# How long a never-started `processing` row is left alone before its job is
# checked in Redis at all, to avoid racing the normal
# commit-status-then-enqueue-then-set-job-id sequence every enqueue site uses.
NULL_START_GRACE_SECONDS = 60

# retry_failed_tagging requeues an item this long after its last failure, at most this many per run.
AUTO_RETRY_AFTER_SECONDS = 30 * 60
AUTO_RETRY_BATCH = 50
# Failures the provider gets over by itself: a timeout, an endpoint that could not be reached,
# or a job lost to a worker restart. An HTTP error counts too when it is a rate limit or spent
# quota (429) or a server error (5xx).
_TRANSIENT_FAILURE_CODES = frozenset({"AI_TIMEOUT", "AI_UNREACHABLE", "ANALYSIS_TIMED_OUT"})


def is_transient_failure(failure: dict | None) -> bool:
    """Whether a tagging failure goes away by itself, so that running the job again can succeed.

    Every other failure (a refused request, a key or model the provider rejects, a reply cut
    short) repeats until a person changes something, so retrying it on a timer only adds load.
    """
    if not isinstance(failure, dict):
        return False
    code = failure.get("error_code")
    if code in _TRANSIENT_FAILURE_CODES:
        return True
    if code != "AI_HTTP_ERROR":
        return False
    status = (failure.get("error_params") or {}).get("status")
    return isinstance(status, int) and (status == 429 or status >= 500)


def stale_processing_cutoff_seconds() -> int:
    # Must exceed job_timeout, because a job that is still running has not yet
    # had a chance to write its own terminal status. A shorter cutoff condemns
    # live jobs, and the user then retries an item that is still being worked on.
    return WorkerSettings.job_timeout + 120


async def recover_stale_processing_items(ctx: dict) -> None:
    # Condemn only rows whose job Redis can't account for - never a row with a
    # job that's still alive, however old `updated_at`/`ai_started_at` is. A
    # blind time-based condemn (the previous design) has the same failure mode
    # as the bug this exists to fix: it wrongly kills items still legitimately
    # queued behind a large batch, or behind a worker that was briefly down.
    redis = ctx.get("redis")
    if redis is None:
        return  # can't verify job state without it; never blind-condemn
    started_cutoff = datetime.now(UTC) - timedelta(seconds=stale_processing_cutoff_seconds())
    null_start_cutoff = datetime.now(UTC) - timedelta(seconds=NULL_START_GRACE_SECONDS)
    db = get_db_session(ctx)
    try:
        candidates = await db.execute(
            select(
                ClothingItem.id,
                ClothingItem.ai_job_id,
                ClothingItem.processing_kind,
                ClothingItem.is_archived,
            ).where(
                ClothingItem.status == ItemStatus.processing,
                or_(
                    and_(
                        ClothingItem.ai_started_at.is_not(None),
                        ClothingItem.ai_started_at < started_cutoff,
                    ),
                    and_(
                        ClothingItem.ai_started_at.is_(None),
                        ClothingItem.updated_at < null_start_cutoff,
                    ),
                ),
            )
        )
        condemned = 0
        for item_id, ai_job_id, processing_kind, is_archived in candidates.all():
            lost = ai_job_id is None
            if not lost:
                queue_name = queue_for_kind(processing_kind)
                job_status = await Job(ai_job_id, redis, _queue_name=queue_name).status()
                lost = job_status in (JobStatus.not_found, JobStatus.complete)
            if lost:
                if is_archived:
                    values = {
                        "status": ItemStatus.archived,
                        "processing_kind": None,
                        "ai_job_id": None,
                        "ai_started_at": None,
                    }
                elif processing_kind in IMAGE_PROCESSING_KINDS:
                    # A rotation or background-removal row never touched AI tagging,
                    # so condemning it must not write ai_raw_response/ai_failed_at -
                    # doing so would start a bogus AI retry cooldown
                    # (claim_error_items_for_retry keys off ai_failed_at).
                    values = {"status": ItemStatus.error}
                else:
                    values = {
                        "status": ItemStatus.error,
                        "ai_raw_response": {
                            "error": "Job lost or timed out",
                            "error_code": "ANALYSIS_TIMED_OUT",
                            "error_params": {},
                        },
                        "ai_failed_at": datetime.now(UTC),
                    }
                result = await db.execute(
                    update(ClothingItem)
                    .where(ClothingItem.id == item_id, ClothingItem.status == ItemStatus.processing)
                    .values(**values)
                )
                condemned += result.rowcount
        await db.commit()
        if condemned:
            logger.warning("Settled %d stale processing items", condemned)
    finally:
        await db.close()


async def retry_failed_tagging(ctx: dict) -> None:
    """Requeue the tagging of items that failed for a reason the provider gets over by itself.

    A job already retries a few times within a minute, which does not outlast a spent daily
    quota or a provider outage; this tries again every hour with the same model until it works.
    """
    redis = ctx.get("redis")
    if redis is None or not get_settings().effective_ai_vision_enabled:
        return
    cutoff = datetime.now(UTC) - timedelta(seconds=AUTO_RETRY_AFTER_SECONDS)
    db = get_db_session(ctx)
    try:
        rows = await db.execute(
            select(ClothingItem.id, ClothingItem.image_path, ClothingItem.ai_raw_response)
            .where(ClothingItem.status == ItemStatus.error, ClothingItem.ai_failed_at < cutoff)
            .order_by(ClothingItem.ai_failed_at)
        )
        image_paths = {
            item_id: image_path
            for item_id, image_path, failure in rows.all()
            if is_transient_failure(failure)
        }
        if not image_paths:
            return
        item_service = ItemService(db)
        # The same guarded claim as a person's retry, so an item they retried, archived or
        # deleted since the query above is skipped rather than queued twice.
        claimed, _ = await item_service.claim_error_items_for_retry(
            list(image_paths)[:AUTO_RETRY_BATCH], AUTO_RETRY_AFTER_SECONDS
        )
        await db.commit()

        image_service = ImageService()
        queued = 0
        for item_id, job_id in claimed.items():
            try:
                job = await redis.enqueue_job(
                    "tag_item_image",
                    str(item_id),
                    str(image_service.get_image_path(image_paths[item_id])),
                    _job_id=job_id,
                    _queue_name=TAGGING_QUEUE,
                )
                if job is None:
                    raise RuntimeError("enqueue_job returned None")
                queued += 1
            except Exception as e:
                logger.error(f"Failed to requeue tagging for {item_id}: {e}")
                await item_service.release_failed_claim(item_id, job_id)
        await db.commit()
        logger.info("Requeued tagging for %d items that failed transiently", queued)
    finally:
        await db.close()


async def startup(ctx: dict) -> None:
    configure_logging(get_settings())
    logger.info("Worker starting up...")
    await init_db(ctx)
    if get_settings().ai_enabled:
        ctx["ai_service"] = AIService()
        health = await ctx["ai_service"].check_health()
        logger.info(f"AI service health: {health}")
    else:
        ctx["ai_service"] = None
        logger.info("Internal AI disabled; skipping AI client init and health check")
    await recover_stale_processing_items(ctx)


async def shutdown(ctx: dict) -> None:
    logger.info("Worker shutting down...")
    await close_db(ctx)


class WorkerSettings:
    functions = [
        tag_item_image,
        retry_failed_notifications,
        check_scheduled_notifications,
        process_scheduled_notification,
        check_wash_reminders,
        update_learning_profiles,
    ]

    cron_jobs = [
        cron(retry_failed_notifications, minute={0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55}),
        cron(check_scheduled_notifications, minute=None),
        cron(check_wash_reminders, minute=15, hour={0, 6, 12, 18}),
        cron(update_learning_profiles, minute=30, hour=None),
        cron(recover_stale_processing_items, minute={0, 15, 30, 45}),
        cron(retry_failed_tagging, minute=40),
    ]

    on_startup = startup
    on_shutdown = shutdown

    redis_settings = get_redis_settings()

    # The only AI concurrency bound (see ai_tagging_concurrency in config.py).
    # The cron jobs above share this pool and arq drains one queue oldest-first,
    # so during a large import they run after the backlog whatever this value is.
    max_jobs = get_settings().ai_tagging_concurrency
    job_timeout = worker_job_timeout_seconds()
    max_tries = WORKER_MAX_TRIES
    health_check_interval = 30
    allow_abort_jobs = True

    queue_name = TAGGING_QUEUE
