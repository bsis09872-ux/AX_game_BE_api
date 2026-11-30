"""별도 QA DB와 실제 Redis, HTTP 앱 2개, 게임 앱 2개로 분리 계약을 검증한다.

QA_POSTGRES_ADMIN_DSN과 QA_REDIS_URL은 로컬의 전용 QA 서비스만 지정한다.
검증이 만든 DB와 Redis 접두사만 정리하며 .env.local을 읽지 않는다.
uv run --frozen python scripts/verify-game-separation.py
"""

import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from collections import deque
from contextlib import suppress
from datetime import datetime, UTC
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import httpx
import websockets
from redis.asyncio import Redis

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from world.infrastructure.map_loader import load_geometry

ARTIFACTS = ROOT / ".private" / "game-separation-qa"
ARTIFACTS.mkdir(parents=True, exist_ok=True)


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


async def ready(base, process):
    async with httpx.AsyncClient() as client:
        for _ in range(150):
            assert process.poll() is None, "QA server exited; see private QA logs"
            try:
                if (await client.get(base + "/health")).status_code == 200:
                    return
            except httpx.RequestError:
                pass
            await asyncio.sleep(0.1)
    raise AssertionError("QA startup timeout")


class Peer:
    def __init__(self, ws):
        self.ws = ws
        self.history = []
        self.waiters = {}
        self.changed = asyncio.Event()
        self.seq = 0
        self.x = self.y = None
        self.heart = None
        self.reader = asyncio.create_task(self.read())

    async def read(self):
        try:
            async for raw in self.ws:
                message = json.loads(raw)
                self.history.append(message)
                self.changed.set()
                if message["type"] == "reply":
                    future = self.waiters.pop(message["request_id"], None)
                    if future and not future.done():
                        future.set_result(message)
                if message["type"] == "correct":
                    self.x, self.y = message["x"], message["y"]
        except websockets.ConnectionClosed:
            self.changed.set()

    async def wait(self, predicate, *, start=0, timeout=10):
        async with asyncio.timeout(timeout):
            while True:
                self.changed.clear()
                for message in self.history[start:]:
                    if predicate(message):
                        return message
                start = len(self.history)
                await self.changed.wait()

    async def request(self, kind, identifier):
        request_id = str(uuid4())
        future = asyncio.get_running_loop().create_future()
        self.waiters[request_id] = future
        field = "cast_id" if kind.startswith("cast.") else "command_id"
        await self.ws.send(json.dumps({"type": kind, "request_id": request_id, field: str(identifier)}))
        try:
            return await asyncio.wait_for(future, 8)
        finally:
            self.waiters.pop(request_id, None)

    async def heartbeat(self):
        try:
            while True:
                await self.ws.send(json.dumps(dict(
                    type="move", seq=self.seq, x=float(self.x), y=float(self.y),
                    face=1, direction="down", skin="angler", pose="idle",
                )))
                self.seq += 1
                await asyncio.sleep(0.1)
        except websockets.ConnectionClosed:
            pass

    async def close(self):
        if self.heart:
            self.heart.cancel()
            await asyncio.gather(self.heart, return_exceptions=True)
        await self.ws.close()
        await asyncio.gather(self.reader, return_exceptions=True)


async def connect(base, origin, token, room="lake"):
    ws = await websockets.connect(base.replace("http", "ws") + "/v1/ws/world",
                                  origin=origin, additional_headers={"Cookie": "access_token=" + token})
    peer = Peer(ws)
    await ws.send(json.dumps({"type": "hello", "room": room, "skin": "angler"}))
    welcome = await peer.wait(lambda m: m["type"] == "welcome")
    peer.x, peer.y = welcome["x"], welcome["y"]
    peer.heart = asyncio.create_task(peer.heartbeat())
    return peer, welcome


def water_path(geometry, start):
    queue = deque([start])
    parents = {start: None}
    while queue:
        point = queue.popleft()
        if geometry.near_water(*point):
            path = []
            while point != start:
                path.append(point)
                point = parents[point]
            return list(reversed(path))
        for dx, dy in ((4, 0), (-4, 0), (0, 4), (0, -4)):
            other = (point[0] + dx, point[1] + dy)
            if other not in parents and geometry.can_travel(*point, *other):
                parents[other] = point
                queue.append(other)
    raise AssertionError("No reachable water in QA map")


async def main():
    admin_dsn = os.environ.get("QA_POSTGRES_ADMIN_DSN", "postgresql://postgres@127.0.0.1:55439/postgres")
    redis_url = os.environ.get("QA_REDIS_URL", "redis://127.0.0.1:16389/0")
    # This verifier intentionally refuses remote resources and non-QA names.
    from urllib.parse import urlsplit, urlunsplit
    for value in (admin_dsn, redis_url):
        assert urlsplit(value).hostname in {"127.0.0.1", "localhost", "::1"}, "QA services must be local"
    name = "qa_game_split_" + uuid4().hex[:12]
    prefix = "qa:split:" + uuid4().hex
    parsed = urlsplit(admin_dsn)
    db_dsn = urlunsplit(parsed._replace(path="/" + name))
    admin = await asyncpg.connect(admin_dsn)
    await admin.execute(f'CREATE DATABASE "{name}"')
    db = await asyncpg.connect(db_dsn)
    redis = Redis.from_url(redis_url, decode_responses=True)
    processes, logs, peers = [], [], []
    checks = []
    backend_port, worker_port, port_a, port_b = [free_port() for _ in range(4)]
    api, worker_api, game_a, game_b = [f"http://127.0.0.1:{p}" for p in (backend_port, worker_port, port_a, port_b)]
    key = secrets.token_urlsafe(48)
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"),
           "DATABASE_URL": db_dsn.replace("postgresql://", "postgresql+asyncpg://", 1),
           "JWT_SECRET_KEY": secrets.token_urlsafe(48), "WEB_ORIGIN": api,
           "GAME_SERVICE_KEY": key, "GAME_BACKEND_URL": api,
           "GAME_REDIS_URL": redis_url, "GAME_REDIS_PREFIX": prefix,
           "GAME_WEBSOCKET_URL": game_a.replace("http", "ws") + "/v1/ws/world",
           "GAME_COMMAND_WORKER_ENABLED": "false"}

    def launch(module, port, label, environment):
        log = (ARTIFACTS / f"{label}.log").open("w", encoding="utf-8")
        logs.append(log)
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", module + ":app", "--app-dir", "src", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=environment, stdout=log, stderr=subprocess.STDOUT,
        )
        processes.append(process)
        return process

    def check(label):
        checks.append(label)
        print("PASS " + label, flush=True)

    try:
        backend = launch("main", backend_port, "backend", env)
        await ready(api, backend)
        game_env = {k: v for k, v in env.items() if k not in {"DATABASE_URL", "JWT_SECRET_KEY"}}
        a_process = launch("game_main", port_a, "game-a", game_env)
        b_process = launch("game_main", port_b, "game-b", game_env)
        await asyncio.gather(ready(game_a, a_process), ready(game_b, b_process))
        check("two independent game processes start without DATABASE_URL or JWT signing key")
        await db.execute("""INSERT INTO item_definitions(code,name,category,rarity,start_price,weight,fishable,icon)
                            VALUES ('qa_carp','QA 붕어','FISH','COMMON',100,1,true,'fish_carp')""")
        async with httpx.AsyncClient(base_url=api) as public:
            tokens, users = [], []
            for index in range(2):
                login = "qa_" + uuid4().hex[:10]
                password = secrets.token_urlsafe(20)
                response = await public.post("/v1/auth/register", json={"login_id": login, "display_name": f"QA 낚시꾼 {index+1}", "password": password})
                assert response.status_code == 201, response.status_code
                users.append(response.json()["id"])
                response = await public.post("/v1/auth/token", data={"username": login, "password": password})
                assert response.status_code == 200, response.status_code
                tokens.append(response.json()["access_token"])

            guest = await public.post("/internal/v1/game/commands", json={})
            assert guest.status_code == 401
            check("public callers cannot invoke internal commands")
            try:
                await websockets.connect(game_a.replace("http", "ws") + "/v1/ws/world", origin="https://foreign.invalid")
                raise AssertionError("foreign origin admitted")
            except websockets.exceptions.InvalidStatus:
                pass
            guest_socket = await websockets.connect(game_a.replace("http", "ws") + "/v1/ws/world", origin=api)
            await guest_socket.wait_closed()
            assert guest_socket.close_code == 4401
            check("foreign origin and missing user authentication rejected")

            a, welcome_a = await connect(game_a, api, tokens[0])
            b, welcome_b = await connect(game_b, api, tokens[1])
            peers.extend((a, b))
            await asyncio.gather(*[p.wait(lambda m: m["type"] == "state" and {q["id"] for q in m["players"]} == set(users)) for p in (a,b)])
            check("players on different game servers share the same room")

            geometry = load_geometry("lake")
            path = water_path(geometry, (a.x, a.y))
            target = path[-1] if path else (a.x, a.y)
            for point in path:
                a.x, a.y = point
                await asyncio.sleep(0.12)
            await b.wait(lambda m: m["type"] == "state" and any(p["id"] == users[0] and (p["x"],p["y"]) == target for p in m["players"]))
            assert await db.fetchval("SELECT count(*) FROM world_presences") == 0
            assert await db.fetchval("SELECT count(*) FROM fishing_attempts") == 0
            check("validated movement is shared through Redis with no PostgreSQL world writes")

            cast_id = str(uuid4())
            response = await a.request("cast.begin", cast_id)
            assert response["ok"], response
            cast = response["data"]
            await asyncio.sleep(max(0, datetime.fromisoformat(cast["bite_at"]).timestamp() - time.time()) + 0.07)
            response = await a.request("cast.catch", cast_id)
            assert response["ok"] and response["data"]["status"] == "submitting", response
            pending = await a.wait(lambda m: m["type"] == "command.status" and m["command_id"] == cast_id and m["status"] == "pending")
            assert await db.fetchval("SELECT count(*) FROM inventory_items") == 0
            before = len(b.history)
            a.x -= 4
            await b.wait(lambda m: m["type"] == "state" and any(p["id"] == users[0] and p["x"] == a.x for p in m["players"]), start=before)
            check("durable pending command does not award an item or stop movement")

            # A's process is stopped after durable acceptance. B recovers the command.
            a_process.terminate()
            await asyncio.to_thread(a_process.wait, 10)
            recovered, _ = await connect(game_b, api, tokens[0])
            peers.append(recovered)
            await recovered.wait(lambda m: m["type"] == "command.status" and m["command_id"] == cast_id and m["status"] == "pending")
            check("another game server recovers an accepted command after process loss")

            worker = launch("main", worker_port, "backend-worker", {**env, "GAME_COMMAND_WORKER_ENABLED": "true"})
            await ready(worker_api, worker)
            result = await recovered.wait(lambda m: m["type"] == "command.status" and m["command_id"] == cast_id and m["status"] == "succeeded")
            assert await db.fetchval("SELECT count(*) FROM inventory_items") == 1
            assert await db.fetchval("SELECT count(*) FROM item_events") == 1
            queried = await recovered.request("command.get", cast_id)
            assert queried["ok"] and queried["data"]["result"]["id"] == result["result"]["id"]
            ack = await recovered.request("command.ack", cast_id)
            assert ack["ok"]
            assert (await recovered.request("command.ack", cast_id))["ok"]
            assert await db.fetchval("SELECT acknowledged_at IS NOT NULL FROM game_commands WHERE command_id=$1", UUID(cast_id))
            check("worker commits one item and one event, result replay and repeated ACK are safe")

            async with httpx.AsyncClient(base_url=api, headers={"X-Game-Service-Key": key}) as internal:
                claims = (await internal.post("/internal/v1/game/auth", json={"access_token": tokens[0]})).json()
                payload = dict(command_id=cast_id, user_id=int(users[0]), session_id=claims["session_id"], kind="fishing.reward", payload={"cast_id": cast_id})
                replies = await asyncio.gather(*[internal.post("/internal/v1/game/commands", json=payload) for _ in range(6)])
                assert all(r.status_code == 200 and r.json()["result"]["id"] == result["result"]["id"] for r in replies)
                assert (await internal.post("/internal/v1/game/commands", json={**payload, "user_id": int(users[1])})).status_code == 409
                assert (await internal.get(f"/internal/v1/game/commands/{cast_id}", params={"user_id": users[1]})).status_code == 404
                assert await db.fetchval("SELECT count(*) FROM inventory_items") == 1
                check("concurrent resubmission is idempotent and owner mismatch is denied")

            public.cookies.set("access_token", tokens[0])
            for path in ("/v1/play", "/inventory", "/auctions", "/wallet"):
                assert (await public.get(path)).status_code == 200, path
            old = await public.post("/v1/play/fishing-results", headers={"Origin": api}, json={"cast_id": cast_id})
            assert old.status_code == 410
            assert (await public.post("/v1/fishing-results", headers={"Authorization": "Bearer " + tokens[0]}, json={"cast_id": cast_id})).status_code == 404
            check("web pages remain available and retired HTTP reward paths cannot award")

            # A newer connection on B invalidates the prior connection on B too.
            newer, _ = await connect(game_b, api, tokens[0])
            peers.append(newer)
            await asyncio.wait_for(recovered.ws.wait_closed(), 5)
            assert recovered.ws.close_code == 4409
            assert (await newer.request("command.get", cast_id))["ok"]
            check("new connection fences the old connection without deleting the new state")
            response = await public.post("/v1/auth/logout", headers={"Authorization": "Bearer " + tokens[0]})
            assert response.status_code == 204
            await asyncio.wait_for(newer.ws.wait_closed(), 8)
            assert newer.ws.close_code == 4401
            check("live session revocation closes the game connection")

        report = {"checks": checks, "count": len(checks), "database": name,
                  "redis_version": (await redis.info("server"))["redis_version"],
                  "postgres_version": await db.fetchval("SHOW server_version"),
                  "scope": "local real PostgreSQL and Redis; two game processes and two backend processes"}
        (ARTIFACTS / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"PASS {len(checks)} integration scenarios", flush=True)
    finally:
        await asyncio.gather(*(p.close() for p in peers), return_exceptions=True)
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try:
                    await asyncio.to_thread(process.wait, 8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    await asyncio.to_thread(process.wait, 5)
        for log in logs:
            log.close()
        keys = [key async for key in redis.scan_iter(match=prefix + ":*")]
        if keys:
            await redis.delete(*keys)
        await redis.aclose()
        await db.close()
        assert name.startswith("qa_game_split_") and len(name) == len("qa_game_split_") + 12
        await admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
        await admin.close()


if __name__ == "__main__":
    asyncio.run(main())
