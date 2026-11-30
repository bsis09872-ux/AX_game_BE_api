"""Redis가 접속 세대, 이동, 투척과 미전달 명령의 공유 소유자다."""

import asyncio
import json
import math
import secrets
from datetime import datetime, timezone
from uuid import uuid4

from redis.exceptions import WatchError

from world.domain.rules import PRESENCE_TTL, ROOM_CAPACITY, WALK_SPEED, WorldError
from world.infrastructure.map_loader import load_geometry


def encode(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def decode(value):
    return json.loads(value) if value else None


def iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


class RedisWorld:
    def __init__(self, redis, prefix, geometry=load_geometry, *, max_pending=10000, max_user_pending=32):
        self.redis, self.prefix, self.geometry = redis, prefix, geometry
        self.queue = self.key("submissions")
        self.max_pending, self.max_user_pending = max_pending, max_user_pending

    def key(self, *parts):
        return ":".join((self.prefix, *(str(part) for part in parts)))

    async def now(self, client=None):
        seconds, micros = await (client or self.redis).time()
        return seconds + micros / 1_000_000

    async def transaction(self, operation):
        for _ in range(30):
            async with self.redis.pipeline(transaction=True) as pipe:
                try:
                    return await operation(pipe)
                except WatchError:
                    await asyncio.sleep(0)
        raise WorldError("COMMAND_BUSY", "같은 접속의 요청이 겹쳤습니다. 다시 시도해 주세요.", 503)

    async def current(self, pipe, user_id, connection):
        player = decode(await pipe.get(self.key("player", user_id)))
        if player and player["connection_id"] != str(connection):
            raise WorldError("WORLD_REPLACED", "다른 창에서 접속했습니다.")
        if not player:
            raise WorldError("WORLD_DISCONNECTED", "낚시터에 다시 연결해 주세요.")
        return player

    def save_player(self, pipe, player, now):
        pipe.set(self.key("player", player["user_id"]), encode(player), ex=PRESENCE_TTL)
        pipe.zadd(self.key("room", player["room"]), {str(player["user_id"]): now + PRESENCE_TTL})

    async def join(self, user_id, nickname, room, skin):
        geometry = self.geometry(room)
        player_key, room_key = self.key("player", user_id), self.key("room", room)

        async def operation(pipe):
            await pipe.watch(player_key, room_key)
            now = await self.now(pipe)
            previous = decode(await pipe.get(player_key))
            count = await pipe.zcount(room_key, now, "+inf")
            score = await pipe.zscore(room_key, str(user_id))
            if count - int(score is not None and score >= now) >= ROOM_CAPACITY:
                raise WorldError("ROOM_FULL", "낚시터가 가득 찼습니다.")
            x, y = geometry.spawn
            if previous and previous["room"] == room and geometry.can_stand(previous["x"], previous["y"]):
                x, y = previous["x"], previous["y"]
            player = dict(user_id=user_id, connection_id=str(uuid4()), room=room, nickname=nickname,
                          x=x, y=y, face=1, direction="down", skin=skin, pose="idle", seq=-1,
                          move_credit=8.0, moved_at=now, cast_id=None)
            pipe.multi()
            if previous and previous["room"] != room:
                pipe.zrem(self.key("room", previous["room"]), str(user_id))
            pipe.zremrangebyscore(room_key, "-inf", now)
            self.save_player(pipe, player, now)
            await pipe.execute()
            return dict(connection_id=player["connection_id"], id=str(user_id), x=x, y=y, room=room)

        return await self.transaction(operation)

    async def leave(self, user_id, connection):
        key = self.key("player", user_id)

        async def operation(pipe):
            await pipe.watch(key)
            player = decode(await pipe.get(key))
            if not player or player["connection_id"] != str(connection):
                return
            pipe.multi()
            pipe.delete(key)
            pipe.zrem(self.key("room", player["room"]), str(user_id))
            await pipe.execute()

        await self.transaction(operation)

    async def connection_alive(self, user_id, connection):
        player = decode(await self.redis.get(self.key("player", user_id)))
        return player is not None and player["connection_id"] == str(connection)

    async def players(self, room):
        now = await self.now()
        ids = await self.redis.zrangebyscore(self.key("room", room), now, "+inf")
        if not ids:
            return []
        rows = await self.redis.mget([self.key("player", uid) for uid in ids])
        result = []
        for raw in rows:
            player = decode(raw)
            if player and player["room"] == room:
                result.append({"id": str(player["user_id"]), **{
                    key: player[key] for key in ("nickname", "x", "y", "face", "direction", "skin", "pose", "seq")
                }})
        return result

    async def move(self, user_id, connection, move):
        key = self.key("player", user_id)

        async def operation(pipe):
            await pipe.watch(key)
            player = await self.current(pipe, user_id, connection)
            if move.seq <= player["seq"]:
                return None
            now = await self.now(pipe)
            distance = math.hypot(move.x - player["x"], move.y - player["y"])
            credit = min(20.0, player["move_credit"] + max(0, now - player["moved_at"]) * WALK_SPEED * 1.15)
            accepted = distance <= credit and self.geometry(player["room"]).can_travel(player["x"], player["y"], move.x, move.y)
            attempt = None
            if accepted and distance > 0.1 and player["cast_id"]:
                attempt_key = self.key("attempt", player["cast_id"])
                await pipe.watch(attempt_key)
                attempt = decode(await pipe.get(attempt_key))
                player["cast_id"] = None
            player.update(seq=move.seq, moved_at=now, move_credit=credit)
            if accepted:
                player.update(x=move.x, y=move.y, face=move.face, direction=move.direction,
                              skin=move.skin, pose=move.pose, move_credit=credit-distance)
            pipe.multi()
            if attempt and attempt["status"] == "waiting":
                attempt["status"] = "cancelled"
                pipe.set(attempt_key, encode(attempt), ex=86400)
            self.save_player(pipe, player, now)
            await pipe.execute()
            return None if accepted else dict(type="correct", x=player["x"], y=player["y"], seq=move.seq)

        return await self.transaction(operation)

    @staticmethod
    def cast_view(attempt, now):
        return dict(id=attempt["id"], server_time=iso(now), bite_at=iso(attempt["bite_at"]),
                    expires_at=iso(attempt["expires_at"]), status=attempt["status"])

    async def begin_cast(self, user_id, connection, cast_id):
        cast_id = str(cast_id)
        key, attempt_key, cooldown_key = self.key("player", user_id), self.key("attempt", cast_id), self.key("cooldown", user_id)

        async def operation(pipe):
            await pipe.watch(key, attempt_key, cooldown_key)
            player = await self.current(pipe, user_id, connection)
            now = await self.now(pipe)
            attempt = decode(await pipe.get(attempt_key))
            if attempt:
                if attempt["user_id"] != user_id or attempt["connection_id"] != str(connection):
                    raise WorldError("CAST_NOT_FOUND", "낚시 시도를 찾을 수 없습니다.", 404)
                return self.cast_view(attempt, now)
            if not self.geometry(player["room"]).near_water(player["x"], player["y"]):
                raise WorldError("NOT_NEAR_WATER", "호숫가에서 낚시해 주세요.", 400)
            if player["cast_id"]:
                previous_key = self.key("attempt", player["cast_id"])
                await pipe.watch(previous_key)
                previous = decode(await pipe.get(previous_key))
                if previous and previous["status"] == "waiting" and previous["expires_at"] >= now:
                    raise WorldError("CAST_ACTIVE", "진행 중인 낚시가 있습니다.")
            available = await pipe.get(cooldown_key)
            remaining = math.ceil(float(available) - now) if available else 0
            if remaining > 0:
                raise WorldError("FISHING_COOLDOWN", "잠시 후 다시 던져 주세요.", 429, remaining)
            bite = now + (2550 + secrets.randbelow(3001)) / 1000
            attempt = dict(id=cast_id, user_id=user_id, connection_id=str(connection), room=player["room"],
                           x=player["x"], y=player["y"], bite_at=bite, expires_at=bite+1, status="waiting")
            player["cast_id"] = cast_id
            pipe.multi()
            pipe.set(attempt_key, encode(attempt), ex=86400)
            pipe.set(cooldown_key, str(now+10), ex=10)
            self.save_player(pipe, player, now)
            await pipe.execute()
            return self.cast_view(attempt, now)

        return await self.transaction(operation)

    async def cancel_cast(self, user_id, connection, cast_id):
        cast_id = str(cast_id)
        key, attempt_key = self.key("player", user_id), self.key("attempt", cast_id)

        async def operation(pipe):
            await pipe.watch(key, attempt_key)
            player = await self.current(pipe, user_id, connection)
            attempt = decode(await pipe.get(attempt_key))
            if attempt and attempt["user_id"] != user_id:
                raise WorldError("CAST_NOT_FOUND", "낚시 시도를 찾을 수 없습니다.", 404)
            now = await self.now(pipe)
            pipe.multi()
            if player["cast_id"] == cast_id:
                player["cast_id"] = None
                if attempt and attempt["status"] == "waiting":
                    attempt["status"] = "cancelled"
                    pipe.set(attempt_key, encode(attempt), ex=86400)
                self.save_player(pipe, player, now)
            await pipe.execute()

        await self.transaction(operation)

    async def catch(self, user_id, connection, cast_id, session_id):
        cast_id = str(cast_id)
        key, attempt_key, submission_key = self.key("player", user_id), self.key("attempt", cast_id), self.key("submission", cast_id)

        async def operation(pipe):
            pending_key = self.key("user-pending", user_id)
            await pipe.watch(key, attempt_key, submission_key, self.queue, pending_key)
            existing = decode(await pipe.get(submission_key))
            if existing:
                if existing["command"]["user_id"] != user_id:
                    raise WorldError("CAST_NOT_FOUND", "낚시 시도를 찾을 수 없습니다.", 404)
                return {"command_id": cast_id, "status": existing["status"]}
            player = await self.current(pipe, user_id, connection)
            attempt = decode(await pipe.get(attempt_key))
            if not attempt or attempt["user_id"] != user_id:
                raise WorldError("CAST_NOT_FOUND", "낚시 시도를 찾을 수 없습니다.", 404)
            if attempt["status"] != "waiting":
                raise WorldError("CAST_FINISHED", "이미 끝난 낚시입니다.")
            if attempt["connection_id"] != str(connection) or player["cast_id"] != cast_id:
                raise WorldError("WORLD_DISCONNECTED", "낚시터에 다시 연결해 주세요.")
            now = await self.now(pipe)
            valid = (attempt["bite_at"] <= now <= attempt["expires_at"]
                     and math.hypot(player["x"]-attempt["x"], player["y"]-attempt["y"]) <= 0.1)
            if valid and (await pipe.zcard(self.queue) >= self.max_pending
                          or await pipe.scard(pending_key) >= self.max_user_pending):
                raise WorldError("COMMAND_BUSY", "미전달 요청이 많아 접수하지 못했습니다. 잠시 후 다시 시도해 주세요.", 503, 5)
            attempt["status"] = "submitting" if valid else "missed"
            command = dict(command_id=cast_id, user_id=user_id, session_id=str(session_id),
                           kind="fishing.reward", payload={"cast_id": cast_id})
            pipe.multi()
            pipe.set(attempt_key, encode(attempt), ex=86400)
            if valid:
                pipe.set(submission_key, encode(dict(command=command, status="submitting", attempts=0, response=None)))
                pipe.zadd(self.queue, {cast_id: now})
                pipe.sadd(pending_key, cast_id)
                pipe.sadd(self.key("user-submissions", user_id), cast_id)
            await pipe.execute()
            if not valid:
                raise WorldError("FISHING_MISSED", "입질 시기를 놓쳤거나 위치가 바뀌었습니다.")
            return {"command_id": cast_id, "status": "submitting"}

        return await self.transaction(operation)

    async def submission(self, command_id, user_id):
        record = decode(await self.redis.get(self.key("submission", command_id)))
        if record and record["command"]["user_id"] == user_id:
            return record["response"] or dict(command_id=str(command_id), user_id=user_id,
                                               status="submitting", result=None, error=None)
        return None

    async def submissions(self, user_id):
        result = []
        cursor = 0
        while True:
            page, cursor = await self.submissions_page(user_id, cursor)
            result.extend(page)
            if cursor == 0:
                return result

    async def submissions_page(self, user_id, cursor=0):
        index = self.key("user-submissions", user_id)
        cursor, ids = await self.redis.sscan(index, cursor=cursor, count=64)
        result = []
        for command_id in ids:
            state = await self.submission(command_id, user_id)
            if state:
                result.append(state)
            else:
                await self.redis.srem(index, command_id)
        return result, cursor

    async def acknowledged(self, command_id, user_id):
        await self.redis.srem(self.key("user-submissions", user_id), str(command_id))
