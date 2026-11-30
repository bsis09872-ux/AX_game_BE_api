import hmac
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from auth.domain.exceptions import AuthenticationError
from auth.wiring import build_auth_service
from database import get_db
from game_backend.infrastructure.command_store import (
    CommandConflict, CommandNotFound, CommandPending, CommandStore, command_view,
)
from game_backend.presentation.schemas import (
    AcknowledgeRequest, AuthenticateRequest, AuthenticationResponse, CommandPage,
    CommandRequest, CommandResponse,
)
from game_backend.service import accept_command
from game_backend.settings import get_service_key
from inventory.wiring import is_fishing_enabled
from users.wiring import build_user_service


def require_game_service(
    key: Annotated[str | None, Header(alias="X-Game-Service-Key")] = None,
) -> None:
    if key is None or not hmac.compare_digest(key.encode("utf-8"), get_service_key()):
        raise HTTPException(401, detail={"code": "GAME_SERVICE_UNAUTHORIZED", "message": "서버 인증이 필요합니다."})


router = APIRouter(
    prefix="/internal/v1/game", tags=["internal-game"],
    dependencies=[Depends(require_game_service)], include_in_schema=False,
)
Session = Annotated[AsyncSession, Depends(get_db)]
UserQuery = Annotated[int, Query(gt=0, le=9223372036854775807)]


def route_error(error):
    if isinstance(error, CommandNotFound):
        return HTTPException(404, detail={"code": "COMMAND_NOT_FOUND", "message": "명령을 찾을 수 없습니다."})
    if isinstance(error, CommandPending):
        return HTTPException(409, detail={"code": "COMMAND_PENDING", "message": "완료 전에는 결과를 확인 처리할 수 없습니다."})
    return HTTPException(409, detail={"code": "COMMAND_CONFLICT", "message": "같은 명령 ID의 내용이 다릅니다."})


@router.post("/auth", response_model=AuthenticationResponse)
async def authenticate(values: AuthenticateRequest, session: Session):
    try:
        claims = await build_auth_service(session).authenticate(values.access_token.get_secret_value())
    except AuthenticationError as error:
        raise HTTPException(401, detail={"code": "INVALID_TOKEN", "message": "로그인 세션이 유효하지 않습니다."}) from error
    user = await build_user_service(session).get_user_summary(claims.user_id)
    return {
        "user_id": claims.user_id, "display_name": user.display_name,
        "session_id": claims.session_id, "expires_at": claims.expires_at,
        "session_expires_at": claims.session_expires_at, "fishing_enabled": is_fishing_enabled(),
    }


@router.post("/commands", response_model=CommandResponse, status_code=202)
async def post_command(values: CommandRequest, session: Session, response: Response):
    try:
        result = await accept_command(session, values)
        await session.commit()
    except CommandConflict as error:
        raise route_error(error) from error
    response.status_code = 202 if result["status"] == "pending" else 200
    return result


@router.get("/commands", response_model=CommandPage)
async def list_commands(session: Session, user_id: UserQuery, cursor: str | None = Query(default=None, max_length=256)):
    try:
        return await CommandStore(session).list_unacknowledged(user_id, cursor)
    except ValueError as error:
        raise HTTPException(422, detail={"code": "INVALID_CURSOR", "message": "페이지 커서가 올바르지 않습니다."}) from error


@router.get("/commands/{command_id}", response_model=CommandResponse)
async def get_command(command_id: UUID, session: Session, user_id: UserQuery):
    try:
        return command_view(await CommandStore(session).find_owned(command_id, user_id))
    except CommandNotFound as error:
        raise route_error(error) from error


@router.post("/commands/{command_id}/ack", status_code=204)
async def acknowledge(command_id: UUID, values: AcknowledgeRequest, session: Session):
    try:
        await CommandStore(session).acknowledge(command_id, values.user_id)
        await session.commit()
    except (CommandNotFound, CommandPending) as error:
        raise route_error(error) from error
    return Response(status_code=204)
