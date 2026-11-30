import asyncio
import json
import logging
import time
from collections import OrderedDict
from contextlib import asynccontextmanager, suppress
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, WebSocketException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from game_server.backend import BackendClient, BackendError
from game_server.outbox import SubmissionWorker
from game_server.settings import GameSettings
from game_server.world import RedisWorld, encode
from world.domain.rules import WorldError
from world.presentation.schemas import Hello, Move

logger = logging.getLogger(__name__)


class CastCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["cast.begin", "cast.cancel", "cast.catch"]
    request_id: UUID
    cast_id: UUID


class CommandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["command.get", "command.ack"]
    request_id: UUID
    command_id: UUID


def create_app(settings=None):
    @asynccontextmanager
    async def lifespan(app):
        configuration = settings or GameSettings.from_environment()
        redis = Redis.from_url(configuration.redis_url, decode_responses=True,
                               socket_connect_timeout=3, socket_timeout=3, max_connections=100)
        backend = BackendClient(configuration)
        world = RedisWorld(redis, configuration.redis_prefix,
                           max_pending=configuration.max_pending_submissions,
                           max_user_pending=configuration.max_user_pending_submissions)
        worker = SubmissionWorker(world, backend)
        app.state.settings, app.state.backend, app.state.world = configuration, backend, world
        app.state.worker = worker
        try:
            await redis.ping()
            worker.start()
            yield
        finally:
            await worker.stop()
            await backend.close()
            await redis.aclose()

    app = FastAPI(title="Catch & Bid Game Server", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/health")
    async def health():
        try:
            await app.state.world.redis.ping()
            if app.state.worker.task is None or app.state.worker.task.done():
                raise RuntimeError("submission worker is stopped")
        except (RedisError, RuntimeError):
            return JSONResponse({"status": "unavailable", "service": "game"}, status_code=503)
        return {"status": "ok", "service": "game"}

    @app.websocket("/v1/ws/world")
    async def world_socket(socket: WebSocket):
        configuration, backend, world = app.state.settings, app.state.backend, app.state.world
        if socket.headers.get("origin") != configuration.origin:
            await socket.close(code=1008)
            return
        token = socket.cookies.get("access_token", "")
        connection = None
        identity = None
        tasks, requests = [], set()
        send_lock = asyncio.Lock()
        request_slots = asyncio.Semaphore(8)
        seen_status = OrderedDict()
        await socket.accept()
        if not token:
            await socket.close(code=4401)
            return

        async def send(message):
            async with send_lock:
                await asyncio.wait_for(socket.send_json(message), timeout=3)

        async def receive_text(timeout):
            message = await asyncio.wait_for(socket.receive(), timeout)
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", 1000))
            raw = message.get("text")
            if raw is None:
                raise WebSocketException(code=1003, reason="텍스트 메시지만 허용합니다.")
            if len(raw.encode("utf-8")) > 2048:
                raise WebSocketException(code=1009, reason="메시지가 너무 큽니다.")
            return raw

        async def status_message(state):
            signature = encode(state)
            command_id = state["command_id"]
            if seen_status.get(command_id) != signature:
                await send({"type": "command.status", **state})
                seen_status[command_id] = signature
                seen_status.move_to_end(command_id)
                if len(seen_status) > 512:
                    seen_status.popitem(last=False)

        async def command(request):
            async with request_slots:
                try:
                    if not await world.connection_alive(identity["user_id"], connection):
                        raise WorldError("WORLD_DISCONNECTED", "낚시터에 다시 연결해 주세요.")
                    if request.type in {"cast.begin", "cast.catch"} and not identity["fishing_enabled"]:
                        raise WorldError("FISHING_DISABLED", "낚시 보상이 비활성화되어 있습니다.", 503)
                    if request.type == "cast.begin":
                        data = await world.begin_cast(identity["user_id"], connection, request.cast_id)
                    elif request.type == "cast.cancel":
                        await world.cancel_cast(identity["user_id"], connection, request.cast_id)
                        data = None
                    elif request.type == "cast.catch":
                        data = await world.catch(identity["user_id"], connection, request.cast_id, identity["session_id"])
                    elif request.type == "command.get":
                        try:
                            data = await backend.get(request.command_id, identity["user_id"])
                        except BackendError as error:
                            if error.status != 404:
                                raise
                            data = await world.submission(request.command_id, identity["user_id"])
                            if data is None:
                                raise WorldError("COMMAND_NOT_FOUND", "접수된 명령을 찾을 수 없습니다.", 404) from error
                    else:
                        await backend.ack(request.command_id, identity["user_id"])
                        await world.acknowledged(request.command_id, identity["user_id"])
                        data = None
                    await send({"type": "reply", "request_id": str(request.request_id), "ok": True, "data": data})
                except WorldError as error:
                    await send({"type": "reply", "request_id": str(request.request_id), "ok": False,
                                "error": {"code": error.code, "message": error.message, "retry_after": error.retry_after}})
                except (BackendError, RedisError) as error:
                    code = "BACKEND_UNAVAILABLE" if isinstance(error, BackendError) else "WORLD_UNAVAILABLE"
                    await send({"type": "reply", "request_id": str(request.request_id), "ok": False,
                                "error": {"code": code, "message": "처리 상태를 확인하지 못했습니다. 잠시 후 결과를 확인해 주세요."}})

        def request_done(task):
            requests.discard(task)
            if not task.cancelled() and task.exception() is not None:
                logger.error("game_request_failed error_type=%s", type(task.exception()).__name__)

        try:
            identity = await backend.authenticate(token)
            hello = Hello.model_validate_json(await receive_text(5))
            welcome = await world.join(identity["user_id"], identity["display_name"], hello.room, hello.skin)
            connection = welcome["connection_id"]
            await send({"type": "welcome", **welcome})

            async def receive():
                window_started, count = time.monotonic(), 0
                while True:
                    raw = await receive_text(12)
                    now = time.monotonic()
                    if now-window_started >= 1:
                        window_started, count = now, 0
                    count += 1
                    if count > 25:
                        raise WebSocketException(code=1008, reason="요청이 너무 많습니다.")
                    message = json.loads(raw)
                    if message == {"type": "ping"}:
                        await send({"type": "pong"})
                    elif isinstance(message, dict) and message.get("type") in {"cast.begin", "cast.cancel", "cast.catch", "command.get", "command.ack"}:
                        model = CastCommand if message["type"].startswith("cast.") else CommandRequest
                        request = model.model_validate(message)
                        if len(requests) >= 8:
                            await send({"type": "reply", "request_id": str(request.request_id), "ok": False,
                                        "error": {"code": "COMMAND_BUSY", "message": "처리 중인 요청이 많습니다. 잠시 후 다시 시도해 주세요."}})
                        else:
                            task = asyncio.create_task(command(request))
                            requests.add(task)
                            task.add_done_callback(request_done)
                    else:
                        correction = await world.move(identity["user_id"], connection, Move.model_validate(message))
                        if correction:
                            await send(correction)

            async def broadcast():
                while True:
                    if not await world.connection_alive(identity["user_id"], connection):
                        await socket.close(code=4409, reason="다른 창에서 접속했거나 연결이 만료됐습니다.")
                        return
                    await send({"type": "state", "players": await world.players(hello.room)})
                    await asyncio.sleep(0.2)

            async def authenticate():
                nonlocal identity
                while True:
                    await asyncio.sleep(5)
                    refreshed = await backend.authenticate(token)
                    if refreshed["user_id"] != identity["user_id"] or refreshed["session_id"] != identity["session_id"]:
                        raise BackendError(401)
                    identity = refreshed

            async def statuses():
                redis_cursor, backend_cursor = 0, None
                while True:
                    # Redis는 미전달 상태만 알린다. 영구 접수 뒤 상태는 DB 응답이 기준이다.
                    # 페이지를 한 번에 하나씩 읽어 과거 미ACK 기록이 많아도 소켓 작업을 독점하지 않는다.
                    states, redis_cursor = await world.submissions_page(identity["user_id"], redis_cursor)
                    for state in states:
                        if state["status"] == "submitting":
                            await status_message(state)
                    try:
                        page = await backend.outstanding(identity["user_id"], backend_cursor)
                        for state in page["items"]:
                            await status_message(state)
                        next_cursor = page.get("next_cursor")
                        if next_cursor is not None and next_cursor == backend_cursor:
                            raise BackendError(502)
                        backend_cursor = next_cursor
                    except BackendError:
                        # 월드 루프는 유지하고 다음 주기에 DB 기록을 다시 읽는다.
                        backend_cursor = None
                    await asyncio.sleep(1)

            tasks = [asyncio.create_task(receive()), asyncio.create_task(broadcast()),
                     asyncio.create_task(authenticate()), asyncio.create_task(statuses())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except WebSocketException as error:
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.close(code=error.code, reason=error.reason)
        except BackendError as error:
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.close(code=4401 if error.status == 401 else 1013)
        except WorldError as error:
            with suppress(RuntimeError, WebSocketDisconnect):
                await send({"type": "error", "code": error.code, "message": error.message})
                await socket.close(code=4409 if error.code == "WORLD_REPLACED" else 1013)
        except (ValidationError, ValueError, TypeError):
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.close(code=1008)
        except (TimeoutError, WebSocketDisconnect):
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.close(code=1001)
        except RedisError:
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.close(code=1013)
        except Exception as error:
            logger.error("game_connection_failed error_type=%s", type(error).__name__)
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.close(code=1011)
        finally:
            pending = [*tasks, *requests]
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            if connection and identity:
                with suppress(RedisError, WorldError):
                    await world.leave(identity["user_id"], connection)

    return app
