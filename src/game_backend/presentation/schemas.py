from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from inventory.presentation.schemas import InventoryItemResponse


UserId = Annotated[int, Field(strict=True, gt=0, le=9223372036854775807)]


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AuthenticateRequest(StrictRequest):
    access_token: SecretStr = Field(min_length=1, max_length=8192)


class AuthenticationResponse(BaseModel):
    user_id: int
    display_name: str
    session_id: UUID
    expires_at: datetime
    session_expires_at: datetime
    fishing_enabled: bool


class RewardPayload(StrictRequest):
    cast_id: UUID


class CommandRequest(StrictRequest):
    command_id: UUID
    user_id: UserId
    session_id: UUID
    kind: Literal["fishing.reward"]
    payload: RewardPayload

    @model_validator(mode="after")
    def same_cast_and_command(self):
        if self.command_id != self.payload.cast_id:
            raise ValueError("command_id는 payload.cast_id와 같아야 합니다.")
        return self


class CommandError(BaseModel):
    code: str
    message: str


class CommandResponse(BaseModel):
    command_id: UUID
    user_id: int
    status: Literal["pending", "succeeded", "failed"]
    result: InventoryItemResponse | None = None
    error: CommandError | None = None


class CommandPage(BaseModel):
    items: list[CommandResponse]
    next_cursor: str | None


class AcknowledgeRequest(StrictRequest):
    user_id: UserId
