from auth.domain.exceptions import AuthenticationError
from auth.wiring import build_auth_service
from game_backend.contracts import command_fingerprint
from game_backend.infrastructure.command_store import CommandStore
from inventory.wiring import is_fishing_enabled


async def accept_command(session, request):
    store = CommandStore(session)
    digest = command_fingerprint(
        request.command_id, request.user_id, request.kind,
        request.payload.model_dump(mode="json"),
    )
    existing = await store.find(request.command_id)
    if existing is not None:
        # 이미 접수한 명령은 최초 세션 만료나 ACK 후에도 같은 결과를 돌려준다.
        return store.check_duplicate(existing, digest)

    error = None
    try:
        await build_auth_service(session).authenticate_session(request.user_id, request.session_id)
    except AuthenticationError:
        error = {"code": "INVALID_SESSION", "message": "접수 시점의 로그인 세션이 유효하지 않습니다."}
    if error is None and not is_fishing_enabled():
        error = {"code": "FISHING_DISABLED", "message": "낚시 보상이 비활성화되어 있습니다."}
    return await store.insert(request, digest, error)
