"""단위 검증. --database는 지정한 QA DB 옆에 전용 임시 DB를 만들고 제거한다.

DATABASE_URL은 실행 환경에서 명시해야 하며 .env 파일을 직접 읽지 않는다.
허용 대상: loopback PostgreSQL, catchbid_split_qa로 시작하는 데이터베이스.
"""

import argparse
import asyncio
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import secrets
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from auth.application.dto import AuthUser, LoginSession
from auth.application.service import AuthService
from auth.domain.exceptions import InvalidTokenError
from game_backend.contracts import command_fingerprint, decode_cursor, encode_cursor, retry_delay
from game_backend.presentation.schemas import CommandRequest


class ContractTests(unittest.TestCase):
    def test_command_id_is_cast_id_and_user_id_is_strict(self):
        command_id = uuid4()
        body = {
            "command_id": str(command_id), "user_id": 1, "session_id": str(uuid4()),
            "kind": "fishing.reward", "payload": {"cast_id": str(command_id)},
        }
        self.assertEqual(CommandRequest.model_validate(body).command_id, command_id)
        for invalid in (
            {**body, "user_id": True}, {**body, "user_id": "1"},
            {**body, "user_id": 0}, {**body, "user_id": -1},
            {**body, "user_id": 9223372036854775808},
            {**body, "payload": {"cast_id": str(uuid4())}},
            {**body, "payload": {"cast_id": str(command_id), "item_id": 1}},
        ):
            with self.assertRaises(ValueError):
                CommandRequest.model_validate(invalid)

    def test_fingerprint_is_canonical_and_covers_owner(self):
        command_id = uuid4()
        a = command_fingerprint(command_id, 1, "fishing.reward", {"a": 1, "b": 2})
        self.assertEqual(a, command_fingerprint(command_id, 1, "fishing.reward", {"b": 2, "a": 1}))
        self.assertNotEqual(a, command_fingerprint(command_id, 2, "fishing.reward", {"a": 1, "b": 2}))

    def test_cursor_requires_timezone_and_valid_uuid(self):
        now, command_id = datetime.now(UTC), uuid4()
        self.assertEqual(decode_cursor(encode_cursor(now, command_id)), (now, command_id))
        for value in ("!", "null", "x" * 257, encode_cursor(now.replace(tzinfo=None), command_id)):
            with self.assertRaises(ValueError):
                decode_cursor(value)

    def test_backoff_is_bounded(self):
        self.assertEqual([retry_delay(i) for i in (1, 2, 3, 10000)], [0.5, 1.0, 2.0, 30.0])


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def make_service(self, login_session, user):
        return AuthService(
            password_hasher=Mock(), user_creator=Mock(), user_reader=Mock(find_by_id=AsyncMock(return_value=user)),
            token_codec=Mock(), transaction=Mock(), sessions=Mock(find=AsyncMock(return_value=login_session)),
            refresh_codec=Mock(),
        )

    async def test_session_must_belong_to_active_user_and_be_live(self):
        session_id = uuid4()
        live = LoginSession(session_id, 1, datetime.now(UTC) + timedelta(minutes=5))
        user = AuthUser(1, True, "not-a-real-password-hash")
        service = self.make_service(live, user)
        self.assertEqual(await service.authenticate_session(1, session_id), live)
        for record, owner, active in (
            (None, 1, user), (live, 2, user),
            (LoginSession(session_id, 1, datetime.now(UTC) - timedelta(seconds=1)), 1, user),
            (LoginSession(session_id, 1, live.expires_at, datetime.now(UTC)), 1, user),
            (live, 1, AuthUser(1, False, "unused")), (live, 1, None),
        ):
            with self.assertRaises(InvalidTokenError):
                await self.make_service(record, active).authenticate_session(owner, session_id)


async def check_database():
    import asyncpg
    import httpx
    from sqlalchemy.engine import make_url

    source = os.environ.get("DATABASE_URL")
    if not source:
        raise RuntimeError("QA DATABASE_URL을 실행 환경에 지정해야 합니다.")
    base = make_url(source)
    if base.host not in {"127.0.0.1", "localhost", "::1"} or not (base.database or "").startswith("catchbid_split_qa"):
        raise RuntimeError("명시한 loopback catchbid_split_qa 데이터베이스만 검증에 사용할 수 있습니다.")
    database_name = "catchbid_split_qa_commands_" + uuid4().hex[:12]
    admin = await asyncpg.connect(
        host=base.host, port=base.port or 5432, user=base.username,
        password=base.password, database=base.database,
    )
    await admin.execute(f'CREATE DATABASE "{database_name}"')
    os.environ["DATABASE_URL"] = base.set(database=database_name).render_as_string(hide_password=False)
    os.environ["JWT_SECRET_KEY"] = secrets.token_hex(32)
    os.environ["GAME_SERVICE_KEY"] = secrets.token_hex(32)
    os.environ["DEMO_FISHING_ENABLED"] = "true"
    engine = None
    try:
        from fastapi import FastAPI
        from sqlalchemy import func, select, text, update
        from database import AsyncSessionLocal, Base, engine
        import auth.infrastructure.models
        import users.infrastructure.models
        import inventory.infrastructure.models
        from auth.infrastructure.models import LoginSessionModel
        from auth.wiring import build_auth_service
        from game_backend.infrastructure.models import GameCommand
        from game_backend.presentation.router import router
        from game_backend.worker import GameCommandWorker
        from inventory.infrastructure.models import InventoryItemModel, ItemDefinitionModel, ItemEventModel
        from users.infrastructure.models import UserModel

        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with AsyncSessionLocal() as session:
            auth = build_auth_service(session)
            user = await auth.register_user("qa_" + uuid4().hex[:20], "QA user", secrets.token_urlsafe(24))
            user_id = user.id
            login_id = uuid4()
            session.add(LoginSessionModel(id=login_id, user_id=user_id, expires_at=datetime.now(UTC) + timedelta(hours=1)))
            session.add(ItemDefinitionModel(code="qa_fish", name="QA fish", category="FISH", rarity="COMMON", start_price=10))
            await session.commit()
            token = auth.token_codec.issue(user_id, login_id).access_token

        app = FastAPI()
        app.include_router(router)
        headers = {"X-Game-Service-Key": os.environ["GAME_SERVICE_KEY"]}
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        worker = GameCommandWorker(AsyncSessionLocal)
        prefix = "/internal/v1/game"

        def body(command_id=None, owner=None, session_id=None):
            command_id = command_id or uuid4()
            return {
                "command_id": str(command_id), "user_id": owner or user_id,
                "session_id": str(session_id or login_id), "kind": "fishing.reward",
                "payload": {"cast_id": str(command_id)},
            }

        async def counts():
            async with AsyncSessionLocal() as session:
                return tuple([await session.scalar(select(func.count()).select_from(model)) for model in (InventoryItemModel, ItemEventModel)])

        async def due(command_id):
            async with AsyncSessionLocal() as session:
                await session.execute(update(GameCommand).where(GameCommand.command_id == command_id).values(next_attempt_at=func.clock_timestamp()))
                await session.commit()

        async with httpx.AsyncClient(transport=transport, base_url="http://qa", headers=headers) as client:
            guest = await client.post(prefix + "/auth", headers={"X-Game-Service-Key": "wrong"}, json={"access_token": token})
            assert guest.status_code == 401
            valid = await client.post(prefix + "/auth", json={"access_token": token})
            assert valid.status_code == 200 and valid.json()["session_id"] == str(login_id)
            assert "access_token" not in valid.json()

            command_id = uuid4()
            command = body(command_id)
            replies = await asyncio.gather(*[client.post(prefix + "/commands", json=command) for _ in range(8)])
            assert all(response.status_code == 202 for response in replies)
            assert (await client.post(prefix + "/commands", json={**command, "user_id": user_id + 1000})).status_code == 409
            assert (await client.post(prefix + "/commands", json={**command, "payload": {"cast_id": str(uuid4())}})).status_code == 422
            assert (await client.get(prefix + f"/commands/{command_id}", params={"user_id": user_id + 1})).status_code == 404
            assert (await client.post(prefix + f"/commands/{command_id}/ack", json={"user_id": user_id})).status_code == 409
            assert await counts() == (0, 0)

            # 결과 저장에 실패시키면 이미 flush한 아이템과 이력도 함께 rollback한다.
            async with engine.begin() as connection:
                await connection.execute(text("""CREATE FUNCTION qa_reject_command() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN IF NEW.status = 'succeeded' THEN RAISE EXCEPTION 'QA rollback'; END IF; RETURN NEW; END; $$"""))
                await connection.execute(text("CREATE TRIGGER qa_reject_command BEFORE UPDATE ON game_commands FOR EACH ROW EXECUTE FUNCTION qa_reject_command()"))
            assert await worker.run_once()
            assert await counts() == (0, 0)
            state = await client.get(prefix + f"/commands/{command_id}", params={"user_id": user_id})
            assert state.json()["status"] == "pending"
            async with engine.begin() as connection:
                await connection.execute(text("DROP TRIGGER qa_reject_command ON game_commands"))
                await connection.execute(text("DROP FUNCTION qa_reject_command()"))
            await due(command_id)
            outcomes = await asyncio.gather(*[GameCommandWorker(AsyncSessionLocal).run_once() for _ in range(4)])
            assert sum(outcomes) == 1
            assert await counts() == (1, 1)
            result = (await client.get(prefix + f"/commands/{command_id}", params={"user_id": user_id})).json()
            assert result["status"] == "succeeded"
            replay = await client.post(prefix + "/commands", json={**command, "session_id": str(uuid4())})
            assert replay.status_code == 200 and replay.json() == result
            for _ in range(2):
                assert (await client.post(prefix + f"/commands/{command_id}/ack", json={"user_id": user_id})).status_code == 204
            assert (await client.post(prefix + f"/commands/{command_id}/ack", json={"user_id": user_id + 1})).status_code == 404
            assert (await client.get(prefix + "/commands", params={"user_id": user_id})).json()["items"] == []
            assert (await client.post(prefix + "/commands", json=command)).json() == result
            assert await counts() == (1, 1)
            print("PASS commands: concurrent receipt, single grant, rollback, replay and ACK", flush=True)

            missing_catalog = uuid4()
            await client.post(prefix + "/commands", json=body(missing_catalog))
            async with AsyncSessionLocal() as session:
                await session.execute(update(ItemDefinitionModel).values(fishable=False))
                await session.commit()
            await worker.run_once()
            async with AsyncSessionLocal() as session:
                row = await session.get(GameCommand, missing_catalog)
                assert row.status == "pending" and row.last_error_code == "FISHING_NO_REWARD" and row.attempt_count == 1
                await session.execute(update(ItemDefinitionModel).values(fishable=True))
                await session.commit()
            await due(missing_catalog)
            assert await GameCommandWorker(AsyncSessionLocal).run_once()
            assert await counts() == (2, 2)

            invalid = await client.post(prefix + "/commands", json=body(session_id=uuid4()))
            assert invalid.status_code == 200 and invalid.json()["status"] == "failed"
            os.environ["DEMO_FISHING_ENABLED"] = "false"
            disabled = await client.post(prefix + "/commands", json=body())
            assert disabled.status_code == 200 and disabled.json()["error"]["code"] == "FISHING_DISABLED"
            os.environ["DEMO_FISHING_ENABLED"] = "true"

            deleted_user_command = uuid4()
            await client.post(prefix + "/commands", json=body(deleted_user_command))
            async with AsyncSessionLocal() as session:
                await session.execute(update(UserModel).where(UserModel.id == user_id).values(deleted_at=func.now()))
                await session.commit()
            await worker.run_once()
            assert (await client.get(prefix + f"/commands/{deleted_user_command}", params={"user_id": user_id})).json()["status"] == "failed"
            async with AsyncSessionLocal() as session:
                await session.execute(update(UserModel).where(UserModel.id == user_id).values(deleted_at=None))
                await session.commit()
            print("PASS recovery: missing catalog retry, invalid session, disabled fishing and deleted recipient", flush=True)

            # 처리 취소 시 잠금과 아이템 변경이 남지 않으며 다른 worker가 재개한다.
            cancelled_id = uuid4()
            await client.post(prefix + "/commands", json=body(cancelled_id))
            entered = asyncio.Event()
            from inventory.wiring import build_fishing_service as real_builder

            def blocked_builder(session):
                real_service = real_builder(session)
                async def blocked_reward(owner, now):
                    await real_service.prepare_verified_reward(owner, now)
                    entered.set()
                    await asyncio.Event().wait()
                return Mock(prepare_verified_reward=blocked_reward)

            with patch("game_backend.worker.build_fishing_service", blocked_builder):
                task = asyncio.create_task(worker.run_once())
                await asyncio.wait_for(entered.wait(), 5)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            assert await counts() == (2, 2)
            assert await GameCommandWorker(AsyncSessionLocal).run_once()
            assert await counts() == (3, 3)

            # 미확인 결과가 100건을 넘어도 안정적인 커서로 모두 조회한다.
            for _ in range(102):
                response = await client.post(prefix + "/commands", json=body(session_id=uuid4()))
                assert response.status_code == 200
            seen = set()
            cursor = None
            while True:
                params = {"user_id": user_id}
                if cursor:
                    params["cursor"] = cursor
                page = (await client.get(prefix + "/commands", params=params)).json()
                for item in page["items"]:
                    assert item["command_id"] not in seen
                    seen.add(item["command_id"])
                cursor = page["next_cursor"]
                if not cursor:
                    break
            assert len(seen) == 107, len(seen)
            assert (await client.get(prefix + "/commands", params={"user_id": user_id, "cursor": "!"})).status_code == 422
            print("PASS cancellation and pagination: rollback after cancel, fresh worker recovery, all unacknowledged results", flush=True)

            # 존재하지 않는 사용자도 최종 거절을 영구 기록해 계속 재전송하지 않는다.
            nonexistent = await client.post(prefix + "/commands", json=body(owner=user_id + 100000, session_id=uuid4()))
            assert nonexistent.status_code == 200 and nonexistent.json()["status"] == "failed"

            # 오래된 실패 기록이 나중 worker의 새로운 대기 시각과 횟수를 덮지 않는다.
            race_id = uuid4()
            assert (await client.post(prefix + "/commands", json=body(race_id))).status_code == 202
            old_worker = GameCommandWorker(AsyncSessionLocal)
            failed, resume = asyncio.Event(), asyncio.Event()
            record_failure = old_worker._record_failure

            async def delayed_failure(*args):
                failed.set()
                await resume.wait()
                await record_failure(*args)

            old_worker._record_failure = delayed_failure
            from inventory.domain.exceptions import NoFishableDefinitionError
            unavailable = Mock(prepare_verified_reward=AsyncMock(side_effect=NoFishableDefinitionError()))
            with patch("game_backend.worker.build_fishing_service", return_value=unavailable):
                older = asyncio.create_task(old_worker.run_once())
                await asyncio.wait_for(failed.wait(), 5)
                assert await GameCommandWorker(AsyncSessionLocal).run_once()
                async with AsyncSessionLocal() as session:
                    current = await session.get(GameCommand, race_id)
                    expected = (current.attempt_count, current.next_attempt_at)
                resume.set()
                await older
                async with AsyncSessionLocal() as session:
                    current = await session.get(GameCommand, race_id)
                    assert (current.attempt_count, current.next_attempt_at) == expected
                    assert current.attempt_count == 1
            await due(race_id)
            assert await GameCommandWorker(AsyncSessionLocal).run_once()
            assert await counts() == (4, 4)
            print("PASS stale retry guard: earlier failure preserves newer backoff, missing user is terminal", flush=True)
    finally:
        if engine is not None:
            await engine.dispose()
        await admin.execute(f'DROP DATABASE "{database_name}" WITH (FORCE)')
        await admin.close()
        os.environ["DATABASE_URL"] = source


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", action="store_true")
    args = parser.parse_args()
    suite = unittest.TestSuite([
        unittest.defaultTestLoader.loadTestsFromTestCase(ContractTests),
        unittest.defaultTestLoader.loadTestsFromTestCase(SessionTests),
    ])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    if args.database:
        asyncio.run(check_database())


if __name__ == "__main__":
    main()
