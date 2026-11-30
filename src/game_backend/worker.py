"""PostgreSQL 행 잠금으로 명령을 가져와 지급과 결과를 한 번에 확정한다."""

import asyncio
import logging
from contextlib import suppress
from datetime import timedelta

from sqlalchemy import func, select

from game_backend.contracts import retry_delay
from game_backend.infrastructure.models import GameCommand
from inventory.domain.exceptions import NoFishableDefinitionError, OwnerNotFoundError
from inventory.presentation.schemas import InventoryItemResponse
from inventory.wiring import build_fishing_service


logger = logging.getLogger(__name__)


class GameCommandWorker:
    def __init__(self, session_factory, *, poll_interval: float = 0.2):
        if poll_interval <= 0:
            raise ValueError("poll_interval은 0초보다 커야 합니다.")
        self.session_factory = session_factory
        self.poll_interval = poll_interval
        self._task = None

    def start(self):
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._run(), name="game-command-worker")

    async def stop(self):
        if self._task is None:
            return
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _run(self):
        while True:
            try:
                processed = await self.run_once()
            except Exception as error:
                # DB 예외 본문과 SQL 인자 대신 예외 종류만 기록한다.
                logger.warning("game_command_worker_unavailable error_type=%s", type(error).__name__)
                await asyncio.sleep(1.0)
                continue
            if not processed:
                await asyncio.sleep(self.poll_interval)

    async def run_once(self) -> bool:
        command_id = None
        observed_attempt = None
        observed_due_at = None
        async with self.session_factory() as session:
            try:
                row = await session.scalar(select(GameCommand).where(
                    GameCommand.status == "pending",
                    GameCommand.next_attempt_at <= func.clock_timestamp(),
                ).order_by(GameCommand.next_attempt_at, GameCommand.created_at, GameCommand.command_id)
                  .limit(1).with_for_update(skip_locked=True))
                if row is None:
                    return False
                command_id = row.command_id
                observed_attempt, observed_due_at = row.attempt_count, row.next_attempt_at
                now = await session.scalar(select(func.clock_timestamp()))
                item = await build_fishing_service(session).prepare_verified_reward(row.user_id, now)
                row.result = InventoryItemResponse.from_info(item).model_dump(mode="json")
                row.status = "succeeded"
                row.error = None
                row.completed_at = now
                row.attempt_count += 1
                row.last_error_code = None
                await session.commit()
                logger.info("game_command_succeeded command_id=%s", command_id)
                return True
            except asyncio.CancelledError:
                await session.rollback()
                raise
            except Exception as error:
                await session.rollback()
                if command_id is None:
                    raise
                await self._record_failure(command_id, error, observed_attempt, observed_due_at)
                return True

    async def _record_failure(self, command_id, error, observed_attempt, observed_due_at):
        async with self.session_factory() as session:
            # rollback 뒤 다른 worker가 완료하거나 새 재시도를 기록했으면 덮어쓰지 않는다.
            row = await session.scalar(select(GameCommand).where(
                GameCommand.command_id == command_id,
                GameCommand.status == "pending",
                GameCommand.attempt_count == observed_attempt,
                GameCommand.next_attempt_at == observed_due_at,
            ).with_for_update())
            if row is None:
                return
            now = await session.scalar(select(func.clock_timestamp()))
            row.attempt_count += 1
            if isinstance(error, OwnerNotFoundError):
                row.status = "failed"
                row.error = {"code": error.code, "message": error.message}
                row.completed_at = now
                row.last_error_code = error.code
            else:
                row.last_error_code = "FISHING_NO_REWARD" if isinstance(error, NoFishableDefinitionError) else "PROCESSING_RETRY"
                row.next_attempt_at = now + timedelta(seconds=retry_delay(row.attempt_count))
            await session.commit()
            logger.warning("game_command_attempt_failed command_id=%s code=%s attempt=%s", command_id, row.last_error_code, row.attempt_count)
