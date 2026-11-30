"""게임 화면은 업무 API가 제공하고, 게임 명령은 별도 WebSocket 앱이 처리한다."""

import os
from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse


def create_client_web_router(
    current_user_id: Callable[..., Awaitable[int]],
    require_origin: Callable,
    fishing_enabled: Callable[[], bool],
) -> APIRouter:
    router = APIRouter()

    @router.get("/play", response_class=HTMLResponse, dependencies=[Depends(current_user_id)])
    async def play(request: Request, map: Literal["world", "lake", "halloween"] = Query("world")):
        response = request.app.state.templates.TemplateResponse(
            request=request,
            name="game/play.html",
            context={
                "fishing_enabled": fishing_enabled(),
                "map_name": map,
                "game_websocket_url": os.environ.get("GAME_WEBSOCKET_URL", "/v1/ws/world"),
            },
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    # 이전 클라이언트가 DB 월드와 Redis 월드를 혼용하며 보상을 요청하지 못하게 한다.
    async def retired_game_command():
        return JSONResponse(
            status_code=410,
            content={"detail": {"code": "GAME_COMMAND_MOVED", "message": "게임 화면을 새로고침해 주세요."}},
            headers={"Cache-Control": "no-store"},
        )

    for path in ("/play/casts", "/play/casts/cancel", "/play/fishing-results"):
        router.add_api_route(
            path, retired_game_command, methods=["POST"], include_in_schema=False,
            dependencies=[Depends(current_user_id), Depends(require_origin)],
        )
    return router


def create_opening_router() -> APIRouter:
    router = APIRouter()

    @router.get("/opening", response_class=HTMLResponse, include_in_schema=False)
    async def opening(request: Request):
        return request.app.state.templates.TemplateResponse(
            request=request, name="game/opening.html", context={},
        )

    return router
