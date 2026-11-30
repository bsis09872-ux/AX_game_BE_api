# 로컬 실행과 데이터 복구

기존 기술 명세의 실행, 설정과 복구 안내를 모은 문서다. 아래 명령은 실행 방법이며, 실제 수행한 검증과 미검증 범위는 [검증 결과](../verification/results.md)를 따른다. 운영 배포 절차를 검증한 것으로 해석하지 않는다.

[문서 목록](../README.md) / [기술 명세](../architecture/technical-spec.md) / [장애 복구 흐름](../flows/recovery.md)

실행 구성의 원본은 [compose.yaml](../../../compose.yaml), [설정 생성기](../../../scripts/new-local-game-env.py), [NGINX 설정](../../../deploy/nginx.conf)이다.

## 로컬 전체 구성

Docker Desktop과 uv를 준비하고 저장소 루트에서 실행한다. 새 DB에 카탈로그만 넣으며 시연용 아이템은 지급하지 않는다.

```powershell
uv run --frozen python scripts/new-local-game-env.py
docker compose --env-file .private/game-local.env up --build --detach --wait
docker compose --env-file .private/game-local.env exec -T backend /app/.venv/bin/python -m inventory.infrastructure.seed --catalog-only
```

`http://127.0.0.1:18080/register`에서 가입하고 `/v1/play`에 접속한다. NGINX가 WebSocket 연결을 두 게임 서버로 배분하며 Redis가 월드를 공유한다. `/internal/`은 공개 프록시에서 차단한다. PostgreSQL과 Redis, 업무 API와 개별 게임 포트는 호스트에 공개하지 않는다. 컨테이너 재생성 시 내부 DNS를 5 s 주기로 다시 조회한다.

설정 생성기는 기존 파일을 덮어쓰지 않는다. `.private/game-local.env`를 보존하며 PostgreSQL 볼륨을 재사용하는 동안 비밀번호를 임의 재생성하지 않는다. Compose의 일반 종료 명령은 `docker compose --env-file .private/game-local.env down`이며 볼륨은 보존한다.

## 설정과 변경 위치

| 설정 또는 코드 | 역할 |
| --- | --- |
| `GAME_BACKEND_URL`, `GAME_SERVICE_KEY` | 게임 서버의 내부 API 주소와 별도 32바이트 이상 서버 인증 값 |
| `GAME_REDIS_URL`, `GAME_REDIS_PREFIX` | 공유 Redis 주소와 동일 월드를 구분하는 접두사 |
| `GAME_MAX_PENDING_SUBMISSIONS`, `GAME_MAX_USER_PENDING_SUBMISSIONS` | 미전달 명령 전체/사용자별 상한, 기본 10000/32 |
| `WEB_ORIGIN` | 브라우저의 정확한 출처. 경로나 끝 슬래시 없이 지정 |
| `GAME_WEBSOCKET_URL` | 브라우저가 접속할 공개 WebSocket URL. Compose에서는 `/v1/ws/world` |
| `DATABASE_URL`, `DATABASE_PASSWORD` | 업무 DB 연결. Compose는 비밀번호를 별도 값으로 전달하여 URL 예약 문자를 보존 |
| `GAME_COMMAND_WORKER_ENABLED` | 업무 처리기 실행 여부, 기본 true. false는 접수만 유지하며 자동 완료되지 않음 |
| `src/game_server/world.py` | Redis 접속 세대, 이동, 투척 판정과 공유 쿨다운 |
| `src/game_backend/worker.py` | 영구 접수한 보상의 트랜잭션 처리 |
| `src/static/game/fishing.js` | 접수 확인 중/처리 중/완료 표시와 결과 ACK |

직접 Python으로 실행할 때는 업무 앱에 `.env.local`을 준비하고, 게임 서버 환경은 실행 셸에 별도로 설정한다. 게임 앱은 `.env.local`을 자동으로 읽지 않는다. 업무 앱은 `uv run uvicorn main:app --app-dir src --port 8000`, 게임 앱은 `uv run uvicorn game_main:app --app-dir src --port 8001`로 실행한다. 두 번째 게임 앱은 같은 Redis/접두사와 다른 포트를 사용한다.

## 데이터와 버전 복구

추가 테이블은 `game_commands`이며 기존 테이블을 삭제하거나 데이터를 옮기지 않는다. 시작 시 기존 `Base.metadata.create_all` 방식으로 추가 테이블을 만든다. 이 방식은 이후의 컬럼 변경 마이그레이션을 자동 처리하지 않으므로 후속 스키마 변경은 별도 마이그레이션이 필요하다.

이전 통합 버전으로 되돌릴 때는 게임 서버의 새 접수를 중단하고 Redis 미전달 큐 및 `game_commands.status='pending'`을 확인한다. 미완료 요청이 있으면 업무 처리기를 유지해 완료하거나 명시적인 처리 정책을 정해야 한다. 새 처리기를 중단한 채 과거 버전만 실행하면 pending이 영원히 남는다. DB 백업과 Redis AOF, 업로드 이미지 볼륨을 보존하고 이전 앱 버전으로 전환한다. 기존 버전은 새 결과 통지 프로토콜을 모르므로 클라이언트도 함께 되돌린다. 이 분기 자체는 사용자 결정에 따라 main에 병합하거나 PR을 만들지 않는다.
