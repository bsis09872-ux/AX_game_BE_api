from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, Integer, String, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class GameCommand(Base):
    __tablename__ = "game_commands"

    command_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    # 잘못된 사용자/세션의 최종 거절도 보관하므로 이 두 필드에는 FK를 두지 않는다.
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    session_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    kind: Mapped[str] = mapped_column(String(50), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    payload_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default="pending")
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("status IN ('pending', 'succeeded', 'failed')", name="ck_game_commands_status"),
        CheckConstraint("user_id > 0 AND attempt_count >= 0", name="ck_game_commands_values"),
        CheckConstraint(
            "(status = 'pending' AND result IS NULL AND error IS NULL AND completed_at IS NULL)"
            " OR (status = 'succeeded' AND result IS NOT NULL AND error IS NULL AND completed_at IS NOT NULL)"
            " OR (status = 'failed' AND result IS NULL AND error IS NOT NULL AND completed_at IS NOT NULL)",
            name="ck_game_commands_result",
        ),
        CheckConstraint("acknowledged_at IS NULL OR status <> 'pending'", name="ck_game_commands_ack"),
        Index("ix_game_commands_pending", "status", "next_attempt_at", "created_at"),
        Index("ix_game_commands_user_results", "user_id", "acknowledged_at", "created_at", "command_id"),
    )
