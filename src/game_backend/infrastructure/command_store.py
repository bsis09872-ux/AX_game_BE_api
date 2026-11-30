from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from game_backend.contracts import decode_cursor, encode_cursor
from game_backend.infrastructure.models import GameCommand


def command_view(row: GameCommand) -> dict:
    return {
        "command_id": row.command_id, "user_id": row.user_id, "status": row.status,
        "result": row.result, "error": row.error,
    }


class CommandConflict(Exception):
    pass


class CommandNotFound(Exception):
    pass


class CommandPending(Exception):
    pass


class CommandStore:
    def __init__(self, session):
        self.session = session

    async def find(self, command_id: UUID):
        return await self.session.get(GameCommand, command_id, populate_existing=True)

    async def find_owned(self, command_id: UUID, user_id: int):
        row = await self.find(command_id)
        if row is None or row.user_id != user_id:
            raise CommandNotFound()
        return row

    @staticmethod
    def check_duplicate(row, fingerprint: str):
        if row.payload_digest != fingerprint:
            raise CommandConflict()
        return command_view(row)

    async def insert(self, request, fingerprint: str, error: dict | None):
        await self.session.execute(
            insert(GameCommand).values(
                command_id=request.command_id, user_id=request.user_id,
                session_id=request.session_id, kind=request.kind,
                payload=request.payload.model_dump(mode="json"), payload_digest=fingerprint,
                status="failed" if error else "pending", error=error,
                completed_at=func.clock_timestamp() if error else None,
            ).on_conflict_do_nothing(index_elements=["command_id"])
        )
        row = await self.find(request.command_id)
        return self.check_duplicate(row, fingerprint)

    async def list_unacknowledged(self, user_id: int, cursor: str | None, limit: int = 100):
        query = select(GameCommand).where(
            GameCommand.user_id == user_id, GameCommand.acknowledged_at.is_(None),
        )
        if cursor:
            created_at, command_id = decode_cursor(cursor)
            query = query.where(or_(
                GameCommand.created_at > created_at,
                and_(GameCommand.created_at == created_at, GameCommand.command_id > command_id),
            ))
        rows = list((await self.session.scalars(query.order_by(
            GameCommand.created_at, GameCommand.command_id,
        ).limit(limit + 1))).all())
        has_more = len(rows) > limit
        rows = rows[:limit]
        return {
            "items": [command_view(row) for row in rows],
            "next_cursor": encode_cursor(rows[-1].created_at, rows[-1].command_id) if has_more else None,
        }

    async def acknowledge(self, command_id: UUID, user_id: int):
        # ACK는 완료 결과의 수신 기록이다. 명령과 결과 자체는 삭제하지 않는다.
        row = await self.session.scalar(select(GameCommand).where(
            GameCommand.command_id == command_id, GameCommand.user_id == user_id,
        ).with_for_update())
        if row is None:
            raise CommandNotFound()
        if row.status == "pending":
            raise CommandPending()
        if row.acknowledged_at is None:
            row.acknowledged_at = await self.session.scalar(select(func.clock_timestamp()))
