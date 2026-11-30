"""격리된 Redis prefix로 공유 월드와 재전송 경계를 검사한다. FLUSHDB를 사용하지 않는다."""

import argparse
import asyncio
import json
import sys
from contextlib import suppress
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from redis.asyncio import Redis
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from game_server.app import create_app
from game_server.backend import BackendError
from game_server.outbox import SubmissionWorker
from game_server.settings import GameSettings
from game_server.world import RedisWorld, decode, encode
from world.domain.rules import WorldError
from world.presentation.schemas import Move


class Geometry:
    spawn = (32.0, 32.0)

    def can_stand(self, x, y):
        return 0 <= x <= 100 and 0 <= y <= 100

    def can_travel(self, x1, y1, x2, y2):
        return self.can_stand(x2, y2)

    def near_water(self, x, y):
        return x <= 50


def move(seq, x=32.0, y=32.0):
    return Move(type="move", seq=seq, x=x, y=y)


async def rejects(awaitable, code):
    try:
        await awaitable
    except WorldError as error:
        assert error.code == code, (error.code, code)
    else:
        raise AssertionError(f"expected {code}")


async def open_bite(world, cast_id):
    key = world.key("attempt", cast_id)
    attempt = decode(await world.redis.get(key))
    now = await world.now()
    attempt.update(bite_at=now-0.1, expires_at=now+10)
    await world.redis.set(key, encode(attempt), ex=86400)


class Backend:
    def __init__(self):
        self.records = {}
        self.failures = 0
        self.calls = 0

    async def submit(self, command):
        self.calls += 1
        state = self.records.setdefault(command["command_id"], dict(
            command_id=command["command_id"], user_id=command["user_id"],
            status="pending", result=None, error=None,
        ))
        if self.failures:
            self.failures -= 1
            raise BackendError(503)
        return state.copy()


async def verify(redis_url):
    prefix = f"qa:realtime:{uuid4().hex}"
    redis1 = Redis.from_url(redis_url, decode_responses=True)
    redis2 = Redis.from_url(redis_url, decode_responses=True)
    world1 = RedisWorld(redis1, prefix, lambda _: Geometry())
    world2 = RedisWorld(redis2, prefix, lambda _: Geometry())
    try:
        await redis1.ping()
        first = await world1.join(1, "one", "world", "angler")
        await world2.join(2, "two", "world", "girl")
        assert {p["id"] for p in await world2.players("world")} == {"1", "2"}
        assert await world2.move(1, first["connection_id"], move(1, 36.0)) is None
        assert await world1.move(1, first["connection_id"], move(0, 1.0)) is None
        players = await world2.players("world")
        assert next(p for p in players if p["id"] == "1")["x"] == 36.0
        correction = await world2.move(1, first["connection_id"], move(2, 9000.0))
        assert correction["type"] == "correct" and correction["x"] == 36.0
        replacement = await world2.join(1, "one", "world", "angler")
        await world1.leave(1, first["connection_id"])
        assert await world1.connection_alive(1, replacement["connection_id"])
        await rejects(world1.move(1, first["connection_id"], move(3)), "WORLD_REPLACED")
        await world1.join(2, "two", "lake", "girl")
        assert {p["id"] for p in await world2.players("world")} == {"1"}
        print("PASS shared world: cross-node state, sequence, teleport rejection, connection fencing, room migration")

        capacity = RedisWorld(redis1, prefix+":capacity", lambda _: Geometry())
        await asyncio.gather(*(capacity.join(uid, str(uid), "world", "angler") for uid in range(30)))
        await rejects(capacity.join(100, "overflow", "world", "angler"), "ROOM_FULL")
        assert len(await capacity.players("world")) == 30
        await redis1.delete(capacity.key("player", 0))
        await redis1.zadd(capacity.key("room", "world"), {"0": await capacity.now()-1})
        await capacity.join(100, "new", "world", "angler")
        assert len(await capacity.players("world")) == 30
        print("PASS capacity: concurrent joins respect 30 seats; expired presence releases a seat")

        connection = replacement["connection_id"]
        cast_id = str(uuid4())
        a, b = await asyncio.gather(world1.begin_cast(1, connection, cast_id), world2.begin_cast(1, connection, cast_id))
        assert a["bite_at"] == b["bite_at"]
        await rejects(world2.begin_cast(1, connection, str(uuid4())), "CAST_ACTIVE")
        await rejects(world1.catch(2, connection, cast_id, str(uuid4())), "WORLD_REPLACED")
        await rejects(world1.catch(1, connection, cast_id, str(uuid4())), "FISHING_MISSED")
        await rejects(world2.catch(1, connection, cast_id, str(uuid4())), "CAST_FINISHED")
        await rejects(world2.begin_cast(1, connection, str(uuid4())), "FISHING_COOLDOWN")
        await redis1.delete(world1.key("cooldown", 1))
        cast_id = str(uuid4())
        await world1.begin_cast(1, connection, cast_id)
        await open_bite(world1, cast_id)
        session_id = str(uuid4())
        replies = await asyncio.gather(*(world.catch(1, connection, cast_id, session_id) for world in (world1, world2)))
        assert all(r == {"command_id": cast_id, "status": "submitting"} for r in replies)
        assert await redis1.zcard(world1.queue) == 1
        record = decode(await redis1.get(world1.key("submission", cast_id)))
        assert record["command"]["session_id"] == session_id
        assert set(record["command"]) == {"command_id", "user_id", "session_id", "kind", "payload"}
        await world1.cancel_cast(1, connection, cast_id)
        assert await redis1.zcard(world1.queue) == 1
        print("PASS fishing: shared cooldown, timing, replay, owner guard, atomic single submission, cancellation preserves submission")

        backend = Backend()
        backend.failures = 1
        worker1, worker2 = SubmissionWorker(world1, backend), SubmissionWorker(world2, backend)
        assert await worker1.process_one()
        assert await redis1.zcard(world1.queue) == 1
        assert (await world1.submission(cast_id, 1))["status"] == "submitting"
        await redis1.zadd(world1.queue, {cast_id: await world1.now()-1})
        assert await worker2.process_one()
        assert len(backend.records) == 1 and backend.calls == 2
        assert await redis1.zcard(world1.queue) == 0
        assert (await world1.submission(cast_id, 1))["status"] == "pending"
        assert await world2.submission(cast_id, 2) is None
        assert (await world2.catch(1, connection, cast_id, session_id))["status"] == "pending"
        assert await redis1.zcard(world1.queue) == 0
        await world2.acknowledged(cast_id, 1)
        assert await world1.submissions(1) == []
        print("PASS delivery: acceptance response loss, another-node retry, idempotent request, queue removal only after durable response")

        # 첫 노드의 lease가 만료된 뒤 두 번째 노드가 접수를 마쳐도 늦은 실패가 상태를 되돌리지 않는다.
        record["status"], record["response"] = "submitting", None
        await redis1.set(world1.key("submission", cast_id), encode(record))
        await redis1.zadd(world1.queue, {cast_id: await world1.now()-1})
        entered, resume = asyncio.Event(), asyncio.Event()

        class SlowFailure:
            async def submit(self, command):
                entered.set()
                await resume.wait()
                raise BackendError(401)

        slow = asyncio.create_task(SubmissionWorker(world1, SlowFailure()).process_one())
        await entered.wait()
        await redis1.zadd(world1.queue, {cast_id: await world1.now()-1})
        await worker2.process_one()
        resume.set()
        await slow
        assert (await world1.submission(cast_id, 1))["status"] == "pending"
        assert await redis1.zcard(world1.queue) == 0
        print("PASS lease race: stale failed worker cannot overwrite accepted state or requeue it")

        limited = RedisWorld(redis1, prefix+":limited", lambda _: Geometry(), max_pending=2, max_user_pending=1)
        users = {uid: (await limited.join(uid, str(uid), "world", "angler"))["connection_id"] for uid in (10, 11, 12)}

        async def prepared(uid):
            await redis1.delete(limited.key("cooldown", uid))
            cast = str(uuid4())
            await limited.begin_cast(uid, users[uid], cast)
            await open_bite(limited, cast)
            return cast

        first_job = await prepared(10)
        await limited.catch(10, users[10], first_job, session_id)
        another = await prepared(10)
        await rejects(limited.catch(10, users[10], another, session_id), "COMMAND_BUSY")
        cast11, cast12 = await prepared(11), await prepared(12)
        results = await asyncio.gather(limited.catch(11, users[11], cast11, session_id),
                                       limited.catch(12, users[12], cast12, session_id), return_exceptions=True)
        assert sum(isinstance(result, dict) for result in results) == 1
        assert sum(isinstance(result, WorldError) and result.code == "COMMAND_BUSY" for result in results) == 1
        assert await redis1.zcard(limited.queue) == 2
        await SubmissionWorker(limited, Backend()).process_one()
        assert await redis1.scard(limited.key("user-pending", 10)) == 0
        assert (await limited.catch(10, users[10], another, session_id))["status"] == "submitting"
        print("PASS backpressure: per-user and global pending caps hold under concurrent catch; durable acceptance frees a slot")

        assert "database" not in sys.modules
        assert not any(name == "auth" or name.startswith("auth.") or name == "inventory" or name.startswith("inventory.") for name in sys.modules)
        print("PASS isolation: world and worker have no database/auth/inventory imports")
    finally:
        keys = [key async for key in redis1.scan_iter(match=prefix+":*")]
        if keys:
            await redis1.delete(*keys)
        await redis1.aclose()
        await redis2.aclose()


def verify_socket(redis_url):
    configuration = GameSettings(redis_url, f"qa:realtime:{uuid4().hex}",
                                 "http://127.0.0.1:1", "qa-only-service-key-"+uuid4().hex,
                                 "http://127.0.0.1:8000")
    identity = dict(user_id=123, display_name="qa", session_id=str(uuid4()), fishing_enabled=True)
    with (patch("game_server.backend.BackendClient.authenticate", AsyncMock(return_value=identity)) as auth,
          patch("game_server.backend.BackendClient.outstanding", AsyncMock(return_value={"items": [], "next_cursor": None})),
          TestClient(create_app(configuration)) as client):
        try:
            with client.websocket_connect("/v1/ws/world", headers={"Origin": configuration.origin}) as socket:
                socket.receive_json()
        except WebSocketDisconnect as error:
            assert error.code == 4401
        else:
            raise AssertionError("guest socket was accepted")
        auth.assert_not_awaited()
        hello = dict(type="hello", room="world", skin="angler")
        for after_hello in (False, True):
            for kind, payload, expected in (("bytes", b"binary", 1003), ("text", "[]", 1008), ("text", "x"*2049, 1009)):
                try:
                    with client.websocket_connect("/v1/ws/world", headers={
                        "Origin": configuration.origin, "Cookie": "access_token=qa-placeholder",
                    }) as socket:
                        if after_hello:
                            socket.send_json(hello)
                            assert socket.receive_json()["type"] == "welcome"
                        if kind == "bytes":
                            socket.send_bytes(payload)
                        else:
                            socket.send_text(payload)
                        while True:
                            socket.receive_json()
                except WebSocketDisconnect as error:
                    assert error.code == expected, (after_hello, kind, error.code, expected)
                else:
                    raise AssertionError("malformed socket frame was accepted")
        with patch("game_server.world.RedisWorld.connection_alive", AsyncMock(return_value=True)):
            try:
                with client.websocket_connect("/v1/ws/world", headers={
                    "Origin": configuration.origin, "Cookie": "access_token=qa-placeholder",
                }) as socket:
                    socket.send_json(hello)
                    assert socket.receive_json()["type"] == "welcome"
                    replacement = client.portal.call(client.app.state.world.join, 123, "qa", "world", "angler")
                    socket.send_json(dict(type="move", seq=1, x=32.0, y=32.0))
                    while True:
                        socket.receive_json()
            except WebSocketDisconnect as error:
                assert error.code == 4409
            else:
                raise AssertionError("replaced connection did not close")
        client.portal.call(client.app.state.world.leave, 123, replacement["connection_id"])
    print("PASS socket: missing cookie closes 4401 without HTTP; binary/invalid/oversize frames close 1003/1008/1009 before and after hello")
    print("PASS replacement: stale move closes 4409 even before broadcast notices replacement")


def verify_socket_cleanup(redis_url):
    configuration = GameSettings(redis_url, f"qa:realtime:{uuid4().hex}",
                                 "http://127.0.0.1:1", "qa-only-service-key-"+uuid4().hex,
                                 "http://127.0.0.1:8000")
    identity = dict(user_id=124, display_name="qa", session_id=str(uuid4()), fishing_enabled=True)
    active = {"requests": 0, "status": 0}

    async def hanging_request(*args):
        active["requests"] += 1
        try:
            await asyncio.Future()
        finally:
            active["requests"] -= 1

    async def hanging_status(*args):
        active["status"] += 1
        try:
            await asyncio.Future()
        finally:
            active["status"] -= 1

    async def wait_counts(requests, status):
        async with asyncio.timeout(3):
            while active != {"requests": requests, "status": status}:
                await asyncio.sleep(0.01)

    with (patch("game_server.backend.BackendClient.authenticate", AsyncMock(return_value=identity)),
          patch("game_server.backend.BackendClient.get", hanging_request),
          patch("game_server.backend.BackendClient.outstanding", hanging_status),
          TestClient(create_app(configuration)) as client):
        with client.websocket_connect("/v1/ws/world", headers={
            "Origin": configuration.origin, "Cookie": "access_token=qa-placeholder",
        }) as socket:
            socket.send_json(dict(type="hello", room="world", skin="angler"))
            assert socket.receive_json()["type"] == "welcome"
            for _ in range(8):
                socket.send_json(dict(type="command.get", request_id=str(uuid4()), command_id=str(uuid4())))
            client.portal.call(wait_counts, 8, 1)
            # 별도 수신 루프는 업무 서버가 응답하지 않아도 ping에 응답한다.
            socket.send_json(dict(type="ping"))
            while socket.receive_json()["type"] != "pong":
                pass
            request_id = str(uuid4())
            socket.send_json(dict(type="command.get", request_id=request_id, command_id=str(uuid4())))
            while True:
                message = socket.receive_json()
                if message.get("request_id") == request_id:
                    assert message["error"]["code"] == "COMMAND_BUSY"
                    break
            socket.close()
            client.portal.call(wait_counts, 0, 0)
            # 서버의 정상 close/정리까지 기다린 뒤 TestClient 컨텍스트를 끝낸다.
            with suppress(WebSocketDisconnect):
                while True:
                    socket.receive_json()
        client.portal.call(wait_counts, 0, 0)
    print("PASS outage cleanup: eight blocked command tasks bounded, pong continues, disconnect cancels HTTP/status tasks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--redis-url", default="redis://127.0.0.1:16389/0")
    redis_url = parser.parse_args().redis_url
    asyncio.run(verify(redis_url))
    verify_socket(redis_url)
    verify_socket_cleanup(redis_url)
