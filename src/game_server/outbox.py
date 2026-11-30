"""Redis에 남은 검증 명령을 FastAPI의 영구 접수까지 재전송한다."""

import asyncio
import logging

from game_server.backend import BackendError
from game_server.world import decode, encode

logger = logging.getLogger(__name__)

CLAIM = """
local clock = redis.call('TIME')
local now = tonumber(clock[1]) + tonumber(clock[2]) / 1000000
local jobs = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', now, 'LIMIT', 0, 1)
if #jobs == 0 then return nil end
redis.call('ZADD', KEYS[1], now + 10, jobs[1])
return jobs[1]
"""


class SubmissionWorker:
    def __init__(self, world, backend):
        self.world, self.backend = world, backend
        self.task = None

    def start(self):
        self.task = asyncio.create_task(self.run(), name="game-submissions")

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    async def process_one(self):
        world = self.world
        command_id = await world.redis.eval(CLAIM, 1, world.queue)
        if not command_id:
            return False
        key = world.key("submission", command_id)
        record = decode(await world.redis.get(key))
        if record is None:
            # 정상 쓰기는 record와 queue를 같은 Redis 트랜잭션에 넣는다.
            logger.error("game_submission_record_missing command_id=%s", command_id)
            await world.redis.zadd(world.queue, {command_id: await world.now()+30})
            return True
        try:
            result = await self.backend.submit(record["command"])
            if (not isinstance(result, dict) or result.get("command_id") != command_id
                    or result.get("user_id") != record["command"]["user_id"]
                    or result.get("status") not in {"pending", "succeeded", "failed"}):
                raise BackendError(502)
        except BackendError as error:
            # 키 오류, 충돌, 전송 실패는 아이템 지급 실패로 꾸며내지 않는다.
            async def retry(pipe):
                await pipe.watch(key)
                current = decode(await pipe.get(key))
                if current is None or current["status"] != "submitting":
                    return
                current["attempts"] += 1
                delay = min(30, 2 ** min(current["attempts"], 5))
                next_at = await world.now(pipe)+delay
                pipe.multi()
                pipe.set(key, encode(current))
                pipe.zadd(world.queue, {command_id: next_at})
                await pipe.execute()

            await world.transaction(retry)
            logger.warning("game_submission_retry command_id=%s status=%s", command_id, error.status)
            return True

        async def save(pipe):
            await pipe.watch(key)
            current = decode(await pipe.get(key))
            if current and current["status"] in {"succeeded", "failed"}:
                return
            record.update(status=result["status"], response=result)
            pipe.multi()
            pipe.set(key, encode(record), ex=86400)
            pipe.zrem(world.queue, command_id)
            pipe.srem(world.key("user-pending", record["command"]["user_id"]), command_id)
            await pipe.execute()

        await world.transaction(save)
        return True

    async def run(self):
        while True:
            try:
                if not await self.process_one():
                    await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.error("game_submission_worker_failed error_type=%s", type(error).__name__)
                await asyncio.sleep(1)
