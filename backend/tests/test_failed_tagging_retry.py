from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem, ItemStatus
from app.workers.queues import TAGGING_QUEUE
from app.workers.worker import (
    AUTO_RETRY_AFTER_SECONDS,
    is_transient_failure,
    retry_failed_tagging,
)


def _http_failure(status: int) -> dict:
    return {"error": "x", "error_code": "AI_HTTP_ERROR", "error_params": {"status": status}}


def _code_failure(code: str) -> dict:
    return {"error": "x", "error_code": code, "error_params": {}}


class TestIsTransientFailure:
    @pytest.mark.parametrize(
        "failure",
        [
            _http_failure(429),
            _http_failure(500),
            _http_failure(503),
            _code_failure("AI_TIMEOUT"),
            _code_failure("AI_UNREACHABLE"),
            _code_failure("ANALYSIS_TIMED_OUT"),
        ],
    )
    def test_provider_side_failures_are_transient(self, failure):
        assert is_transient_failure(failure)

    @pytest.mark.parametrize(
        "failure",
        [
            _http_failure(400),
            _http_failure(401),
            _http_failure(404),
            {"error": "x", "error_code": "AI_HTTP_ERROR", "error_params": {}},
            _code_failure("AI_RESPONSE_EMPTY"),
            _code_failure("AI_ANALYSIS_FAILED"),
            _code_failure("AI_VISION_DISABLED"),
            {"error": "Job lost"},
            None,
            "not a dict",
        ],
    )
    def test_other_failures_are_left_to_a_person(self, failure):
        assert not is_transient_failure(failure)


class TestRetryFailedTagging:
    @staticmethod
    async def _item(db: AsyncSession, user, failure, failed_ago: timedelta):
        """Add an item in error and return its id: the sweep's updates expire the ORM object."""
        item = ClothingItem(
            user_id=user.id,
            type="shirt",
            image_path=f"test/{failure and failure.get('error_code')}.jpg",
            status=ItemStatus.error,
            ai_raw_response=failure,
            ai_failed_at=datetime.now(UTC) - failed_ago,
        )
        db.add(item)
        await db.commit()
        return item.id

    @staticmethod
    async def _run(db: AsyncSession, redis) -> None:
        with (
            patch("app.workers.worker.get_db_session", return_value=db),
            patch.object(db, "close", new_callable=AsyncMock),
        ):
            await retry_failed_tagging({"redis": redis})

    @staticmethod
    async def _status(db: AsyncSession, item_id) -> ClothingItem:
        db.expire_all()
        return (
            await db.execute(select(ClothingItem).where(ClothingItem.id == item_id))
        ).scalar_one()

    @staticmethod
    def _redis(fail_for: set[str] | None = None):
        async def enqueue_job(function, item_id, path, *, _job_id, _queue_name):
            if fail_for and item_id in fail_for:
                raise ConnectionError("redis down")
            return SimpleNamespace(job_id=_job_id)

        return SimpleNamespace(enqueue_job=AsyncMock(side_effect=enqueue_job))

    @staticmethod
    def _queued_ids(redis) -> dict[str, dict]:
        return {call.args[1]: call for call in redis.enqueue_job.call_args_list}

    @pytest.mark.asyncio
    async def test_requeues_a_rate_limited_item_with_its_claimed_job_id(
        self, db_session: AsyncSession, test_user
    ):
        old = timedelta(seconds=AUTO_RETRY_AFTER_SECONDS + 60)
        item_id = await self._item(db_session, test_user, _http_failure(429), old)
        redis = self._redis()

        await self._run(db_session, redis)

        updated = await self._status(db_session, item_id)
        assert updated.status == ItemStatus.processing
        call = self._queued_ids(redis)[str(item_id)]
        assert call.args[0] == "tag_item_image"
        assert call.args[2].endswith("test/AI_HTTP_ERROR.jpg")
        assert call.kwargs == {"_job_id": updated.ai_job_id, "_queue_name": TAGGING_QUEUE}

    @pytest.mark.asyncio
    async def test_leaves_recent_and_lasting_failures_alone(
        self, db_session: AsyncSession, test_user
    ):
        old = timedelta(seconds=AUTO_RETRY_AFTER_SECONDS + 60)
        recent = await self._item(db_session, test_user, _http_failure(503), timedelta(minutes=5))
        refused = await self._item(db_session, test_user, _http_failure(400), old)
        cut_short = await self._item(db_session, test_user, _code_failure("AI_RESPONSE_EMPTY"), old)
        redis = self._redis()

        await self._run(db_session, redis)

        queued = self._queued_ids(redis)
        for item_id in (recent, refused, cut_short):
            assert str(item_id) not in queued
            assert (await self._status(db_session, item_id)).status == ItemStatus.error

    @pytest.mark.asyncio
    async def test_a_failed_enqueue_puts_the_item_back_in_error(
        self, db_session: AsyncSession, test_user
    ):
        old = timedelta(seconds=AUTO_RETRY_AFTER_SECONDS + 60)
        item_id = await self._item(db_session, test_user, _code_failure("AI_TIMEOUT"), old)
        failed_at = (await self._status(db_session, item_id)).ai_failed_at

        await self._run(db_session, self._redis(fail_for={str(item_id)}))

        updated = await self._status(db_session, item_id)
        assert updated.status == ItemStatus.error
        # A queue outage is not a new AI failure, so it does not restart the wait.
        assert updated.ai_failed_at == failed_at

    @pytest.mark.asyncio
    async def test_does_nothing_without_redis_or_with_vision_off(
        self, db_session: AsyncSession, test_user
    ):
        old = timedelta(seconds=AUTO_RETRY_AFTER_SECONDS + 60)
        item_id = await self._item(db_session, test_user, _http_failure(429), old)

        await retry_failed_tagging({})
        with patch("app.workers.worker.get_settings") as settings:
            settings.return_value.effective_ai_vision_enabled = False
            redis = self._redis()
            await self._run(db_session, redis)

        redis.enqueue_job.assert_not_awaited()
        assert (await self._status(db_session, item_id)).status == ItemStatus.error
