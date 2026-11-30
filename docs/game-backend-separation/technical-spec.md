# 게임 서버와 FastAPI 분리 기술 명세

기준일: 2026-11-30. 상태: 구현 기준 명세. 사용자 확정 범위는 [기획 명세](README.md)를 따른다. Redis 공유 상태와 내부 HTTP, PostgreSQL 영구 접수를 기준으로 구현한다. 아직 실행 검증을 마친 계약은 아니다.

## 책임과 의존 방향

```mermaid
flowchart LR
    C[게임 클라이언트] <-->|WebSocket| G1[게임 서버 A]
    C2[게임 클라이언트] <-->|WebSocket| G2[게임 서버 B]
    G1 <--> R[(공유 월드 상태 저장소)]
    G2 <--> R
    G1 <-->|내부 HTTP| A[업무 FastAPI]
    G2 <-->|내부 HTTP| A
    A --> D[(PostgreSQL)]
    W[업무 처리기] --> D
```

| 구성 | 소유하는 책임 | 접근 범위 |
| --- | --- | --- |
| 클라이언트 | 입력, 렌더링과 서버 결과 표시 | 공개 인증 API, 게임 WebSocket |
| 게임 서버 | 방 접속, 이동과 충돌, 낚시 진행 판정, 명령 전달과 결과 통지 | 공유 월드 저장소, 내부 FastAPI |
| 업무 FastAPI | 사용자 인증과 권한, 요청 검증, 영구 접수와 결과 조회 | 인증, 사용자, 인벤토리의 기존 서비스와 PostgreSQL |
| 업무 처리기 | 접수한 명령의 트랜잭션 처리와 재시도 | 기존 업무 서비스와 PostgreSQL |
| 공유 월드 저장소 | 여러 게임 서버가 읽는 접속, 위치와 낚시 상태 | 게임 서버만 직접 접근 |
| PostgreSQL | 계정, 인벤토리와 업무 처리의 확정 기록 | FastAPI와 업무 처리기만 직접 접근 |

게임 서버는 SQLAlchemy 세션, 업무 ORM 모델이나 인벤토리 저장소를 import하지 않는다. FastAPI는 클라이언트가 보낸 아이템 종류, 수량이나 가격을 신뢰해 그대로 지급하지 않는다. 게임 서버가 검증한 낚시 성립 사실을 받아 기존 인벤토리의 보상 선택과 지급 규칙을 실행한다.

## 여러 게임 서버의 월드 공유

### 저장소

Redis를 공유 월드 저장소로 사용한다. PostgreSQL에 실시간 위치를 매번 기록하는 경로를 제거하면서 두 게임 서버가 접속과 위치를 공유한다. 이 의존성 추가는 사용자가 선택했다. 업무 요청은 외부 메시지 브로커 대신 기존 PostgreSQL에 영구 접수한다.

| 공유 데이터 | 요구사항 |
| --- | --- |
| 사용자별 접속 세대 | 새 접속이 이전 세대를 대체. 이전 연결의 수정과 정리 요청 거절 |
| 방별 플레이어 | 정원 검사와 입장 등록을 원자적으로 수행 |
| 위치와 이동 순번 | 접속 세대와 증가하는 `seq`를 함께 검사 |
| 활성 낚시 | `cast_id`, 소유자, 접속 세대, 위치, 입질 시각과 만료 시각 공유 |
| 낚시 쿨다운 | 게임 서버나 접속을 바꿔도 우회 불가 |
| 아직 영구 접수를 확인하지 못한 지급 요청 | 같은 ID로 재전송할 수 있는 상태와 복구 범위 정의 |

읽기와 쓰기 사이에 다른 게임 서버의 처리가 끼어들어도 검증된 상태를 덮어쓰지 않아야 한다. 원자 스크립트 또는 버전 비교 후 쓰기 방식으로 구현하며, 만료 가능한 분산 잠금만 획득했다고 쓰기 권한이 영원히 유지되는 것으로 간주하지 않는다.

시간 판정은 서버 간 시계 차이를 고려한다. 클라이언트 시각은 입질 성공, 쿨다운 또는 접속 생존의 기준으로 사용하지 않는다. Redis를 선택하면 공유 상태의 시간 기준과 영구 업무 DB의 시각을 혼용하지 않도록 계약을 고정한다.

첫 구현에서 게임 서버 여러 개가 같은 월드를 공유하는 것과 공유 저장소 자체의 고가용성은 구분한다. Redis 복제와 자동 장애 조치까지 제공하는 것으로 표시하지 않는다. 저장소 중단 시 새 입장과 월드 변경을 거절하고 정상 상태처럼 계속 진행하지 않는다.

### 접속과 상태 전파

1. 정확한 WebSocket Origin을 검증한다.
2. FastAPI에 사용자 인증을 요청하고 성공한 사용자 ID와 공개 프로필을 받는다.
3. 공유 상태에서 접속 세대를 새로 발급하고 방 정원을 검사한다.
4. 해당 세대에 속한 이동과 낚시 명령만 처리한다.
5. 같은 방의 최신 상태를 연결된 클라이언트에 전파한다.
6. 이전 세대의 소켓 종료 처리로 새 세대의 기록을 삭제하지 않는다.

처리 지연이 긴 클라이언트 때문에 다른 연결의 전송이 막히지 않도록 전송 시간 제한과 제한된 버퍼를 둔다. 상태 스냅샷은 오래된 것을 버릴 수 있지만 업무 완료 결과는 영구 조회할 수 있어야 한다.

## 인증 경계

기존 FastAPI의 JWT, DB 세션 폐기, 만료와 활성 사용자 검사를 재사용한다. 게임 서버는 FastAPI 인증 결과를 확인하기 전 `welcome`을 보내지 않는다. 연결 중에도 기존 재검사 수준을 유지하고, 재검사 실패와 인증 서비스의 일시 장애를 서로 다른 원인으로 기록한다.

서버 간 인증과 플레이어 인증은 별개다. 내부 경로는 신뢰된 게임 서버만 호출할 수 있어야 하며 사용자 ID를 본문에 썼다는 이유만으로 권한을 부여하지 않는다. 사용자 토큰, 서버 인증 정보와 DB URL은 로그나 클라이언트 패킷에 포함하지 않는다. 설정의 실제 비밀값은 저장소에 넣지 않는다.

구현에서 인증 재검사 주기와 실패 시 연결 종료 정책을 고정하고 검증한다. DB에 접수된 정상 지급 요청은 이후의 WebSocket 단절만으로 취소하지 않는다. 계정 비활성화 등 업무 처리 시 다시 확인할 조건은 기존 인벤토리 규칙을 따른다.

## 패킷과 서버 간 API

### 공통 식별자

| 필드 | 의미 |
| --- | --- |
| `request_id` | 클라이언트가 요청과 응답을 연결하는 ID |
| `connection_id` | 공유 저장소가 관리하는 접속 세대 ID |
| `cast_id` | 한 낚시 시도의 고유 ID. 보상 요청의 중복 판정 근거 |
| `command_id` | 영구 업무 명령의 고유 ID. 낚시 보상에서는 `cast_id`와 동일하며 재시도 시 바꾸지 않음 |
| `seq` | 동일 접속 세대의 이동 순번. 감소하거나 같은 순번은 재적용하지 않음 |

같은 `command_id`로 소유자나 명령 내용을 바꾸면 충돌로 거절한다. 낚시 보상에서는 `command_id == payload.cast_id`를 강제하여 같은 낚시에 새 명령 ID를 붙이는 우회를 거절한다.

### WebSocket 계약

| 방향 | 메시지 | 의미 |
| --- | --- | --- |
| 클라이언트 → 게임 | `hello` | 방과 외형 선택 |
| 게임 → 클라이언트 | `welcome` | 인증과 입장 완료, 접속 ID와 초기 위치 |
| 클라이언트 → 게임 | `move` | 순번과 위치, 방향, 표시 자세 |
| 게임 → 클라이언트 | `state`, `correct` | 방 상태와 위치 보정 |
| 클라이언트 → 게임 | `cast.begin`, `cast.cancel`, `cast.catch` | 투척 시작, 취소와 당기기 |
| 게임 → 클라이언트 | `reply` | `request_id`별 요청 응답, `ok`와 `data` 또는 `error` |
| 게임 → 클라이언트 | `command.status` | `submitting`, `pending`, `succeeded`, `failed` 상태와 결과 |
| 클라이언트 → 게임 | `command.get` | 연결 복구 후 동일 명령 조회. 새 보상 생성 없음 |
| 클라이언트 → 게임 | `command.ack` | 최종 결과를 클라이언트가 실제 수신했음을 확인 |
| 양방향 | `ping`, `pong`, `error` | 생존 확인과 명시적 오류 |

게임 서버는 한 명령의 FastAPI 처리를 기다리는 동안 다른 플레이어의 이동과 상태 전파를 중단하지 않는다. `submitting`은 Redis에 재전송 기록을 만든 상태, `pending`은 PostgreSQL 영구 접수 완료이며 두 상태 모두 아이템 지급 완료가 아니다. `succeeded`의 결과만 지급 완료로 표시한다.

```json
{"type":"cast.catch","request_id":"371e31d6-d166-48c6-8be3-1882407828ea","cast_id":"991dbe42-e6fb-4105-a562-f80e9bbef64f"}
```

성공 응답은 `{type: "reply", request_id, ok: true, data}`다. 투척 응답의 `data`는 `id`, `server_time`, `bite_at`, `expires_at`, `status`이고, 당기기 응답은 `command_id`, `status`다. 오류 응답은 `ok: false`와 `error: {code, message, retry_after}`를 사용한다. `command.get`과 `command.ack`는 `cast_id` 대신 `command_id`를 받는다. UUID는 문자열, 이동 좌표는 원본 해상도의 px, 시간은 ISO 8601 UTC, 재시도 대기는 s다.

### 내부 HTTP

| 경로 | 동작 |
| --- | --- |
| `POST /internal/v1/game/auth` | `{access_token}`을 기존 인증 서비스로 확인. `user_id`, `display_name`, `session_id`, `expires_at`, `session_expires_at`, `fishing_enabled` 반환 |
| `POST /internal/v1/game/commands` | 검증된 업무 명령 영구 접수, 접수 commit 후 `202` 반환 |
| `GET /internal/v1/game/commands/{command_id}?user_id=...` | 해당 사용자에게 속한 명령의 저장된 상태와 결과 조회 |
| `GET /internal/v1/game/commands?user_id=...&cursor=...` | 미확인 명령 최대 100개와 `next_cursor` 반환 |
| `POST /internal/v1/game/commands/{command_id}/ack` | `{user_id}`와 소유자를 대조하고 최종 결과 수신 확인 기록 |

내부 경로는 `X-Game-Service-Key`로 게임 서버를 인증하며 배포 환경에서 TLS 또는 신뢰된 사설망을 사용한다. 키를 브라우저에 전달하지 않는다. 요청의 `user_id`와 `session_id`는 검증한 접속에서 게임 서버가 채우며 클라이언트 임의 값을 전달하지 않는다.

지급 명령 본문은 다음 계약을 사용한다. 예시는 형태를 설명하는 자리표시자이며 실제 사용자의 값이 아니다.

```json
{
  "command_id": "낚시 시도 UUID",
  "user_id": 123,
  "session_id": "검증된 세션 UUID",
  "kind": "fishing.reward",
  "payload": {"cast_id": "command_id와 동일한 UUID"}
}
```

새 요청은 사용자와 세션을 다시 검증한다. 무효 세션과 낚시 비활성 요청은 `failed` 결과로 기록한다. 이미 접수한 같은 내용의 재요청은 기존 결과를 반환하며 최초 세션이 만료돼도 다시 지급하지 않는다. 정상 접수 후 로그아웃만으로 요청을 취소하지 않지만 지급 시 사용자의 활성 상태는 기존 인벤토리 서비스가 검사한다.

접수 응답에는 명령 ID와 현재 상태를 넣는다. 완료된 동일 명령의 재요청은 저장된 결과를 반환한다. 다른 소유자나 다른 내용으로 ID를 재사용하면 `409`를 반환한다. 미접수 명령과 처리 중 명령, 최종 실패는 구분한다. 상태 조회는 보상 지급을 다시 수행하지 않는다.

게임 서버는 1 s 간격으로 내부 결과 API를 한 페이지씩 조회하여 WebSocket으로 전달한다. FastAPI가 게임 서버에 직접 콜백하지 않는다. 연결별 동시 업무 요청은 8개, 상태 중복 전송 캐시는 512개로 제한한다. 결과가 많으면 페이지를 이어 읽으므로 전달 지연은 미확인 결과 수에 영향을 받는다.

결과 수신 확인은 브라우저가 실제 결과를 받은 뒤에만 전송한다. 서버가 WebSocket 전송 함수를 호출했다는 이유만으로 수신 확인하지 않는다. ACK 후에도 명령과 결과의 DB 기록을 삭제하지 않는다. ACK 전 결과는 재접속 시 다시 전달할 수 있으므로 클라이언트도 `command_id`로 표시를 중복 적용하지 않는다. 최대 100개 목록을 사용하는 복구 루프는 확인 완료된 항목 이후 남은 항목을 계속 조회해야 한다.

## 영구 접수와 트랜잭션

### 접수 트랜잭션

1. 서버와 사용자의 호출 권한, 명령 종류와 payload를 검사한다.
2. `command_id`와 업무 출처의 중복 여부를 검사한다.
3. 명령 종류, 사용자, 업무 출처, 정규화한 입력과 초기 상태를 PostgreSQL에 기록한다.
4. 접수 기록의 commit이 성공한 후에만 접수 완료 응답을 보낸다.

프로세스 메모리의 큐에 넣거나 FastAPI `BackgroundTasks`에 함수를 등록한 것만으로 영구 접수됐다고 응답하지 않는다. 작업 실행 수단과 접수의 내구성을 구분한다.

### 업무 처리 트랜잭션

1. 처리 가능한 명령을 하나 선택하고 잠근다.
2. 이미 완료된 명령은 재실행하지 않는다.
3. 기존 인벤토리의 검증과 보상 선택을 실행한다.
4. 아이템, 지급 이력과 최종 명령 결과를 같은 DB 세션에 기록한다.
5. 하나의 commit으로 확정한다. 중간 실패 시 모두 rollback한다.

DB 트랜잭션을 연 상태에서 외부 네트워크 응답을 기다리지 않는다. 여러 처리기가 같은 명령을 실행하지 않도록 행 잠금과 유일 제약을 함께 사용한다. `SELECT ... FOR UPDATE SKIP LOCKED`로 처리할 명령을 선택한다. 이 방식은 일반 조회 결과의 일관성을 대체하는 수단이 아니다.

실행 중 프로세스가 종료되면 잠금 해제와 rollback 후 재처리할 수 있어야 한다. 실행 중 상태를 별도 commit하는 구현을 선택하면 임대 만료와 복구 규칙도 구현해야 한다. 복구할 수 없는 영구 `processing` 상태를 만들지 않는다.

### 상태와 재시도

```text
submitting → pending → succeeded
                         → failed
                         → 재시도 대기 → succeeded / failed
```

처리기는 0.2 s 간격으로 대기 명령을 찾는다. DB 오류와 보상 카탈로그 없음은 `pending`을 유지하며 0.5 s부터 최대 30 s 간격으로 재시도한다. 지급 대상 없음은 `failed`다. 이전 worker의 늦은 실패 기록이 다른 worker의 최신 재시도 시각을 덮지 않도록 시도 횟수와 이전 시각을 비교한다.

Redis 제출기는 FastAPI의 200/202를 확인할 때까지 재전송하며 최대 대기 간격은 30 s다. 내부 계약의 409/422나 서비스 키 오류도 성공/지급 실패로 꾸미지 않고 재시도하므로 구성 또는 프로토콜을 수정해야 한다. 별도 격리 큐는 없다. 전체 미전달 요청 10,000건, 사용자별 32건을 넘으면 `COMMAND_BUSY`로 새 제출을 거절한다. 영구 접수 확인 후 슬롯을 반환한다. 이 한도는 저장소의 실제 메모리나 디스크 여유를 보장하지 않는다.

## 오류와 복구 계약

| 실패 지점 | 기대 동작 |
| --- | --- |
| 인증 응답 전 연결 종료 | 입장 완료로 표시하지 않음 |
| FastAPI 접수 전 연결 실패 | 영구 접수 여부를 동일 ID로 확인. 성공으로 표시하지 않음 |
| 접수 commit 후 응답 유실 | 같은 명령 재전송 또는 조회로 기존 접수 확인 |
| 지급 저장 중 예외 | 아이템, 이력과 완료 결과 모두 rollback |
| 지급 commit 후 결과 전송 유실 | 저장된 완료 결과를 재조회. 지급 반복 없음 |
| 게임 서버 A 종료 | 다른 게임 서버로 재접속, 공유 접속 세대 갱신과 접수된 명령 결과 확인 |
| 업무 처리기 종료 | 접수된 미완료 명령을 재시작 후 처리 |
| 공유 저장소 중단 | 새 월드 상태 변경 거절, 영구 접수된 업무는 PostgreSQL 기준으로 보존 |
| 느린 클라이언트 | 전송 제한 적용, 다른 플레이어 처리 지속 |

Redis에만 존재하고 FastAPI에 아직 접수되지 않은 명령은 PostgreSQL 영구 접수 보장에 포함되지 않는다. Compose는 Redis AOF `everysec`와 `noeviction`을 사용한다. Redis 자체 장애로 최근 쓰기가 손실될 수 있으며, 이 경우 접수 전 진행 중 낚시와 제출은 복구되지 않을 수 있다. 이미 영구 접수된 요청은 PostgreSQL의 미ACK 목록으로 복구한다. Redis 복제, Cluster와 자동 장애 조치는 구현하지 않았다.

## 기존 규칙과 수치

다음은 분리 전 코드에서 확인한 값이며 새 성능 목표가 아니다. 조정 시 이유와 검증 결과를 기록한다.

| 항목 | 현재 값과 단위 | 근거 |
| --- | --- | --- |
| 걷기 속도 | 60 px/s | `src/world/domain/rules.py` |
| 이동 허용 여유 | 기준 속도의 1.15배, 무차원 배수 | `src/world/application/service.py` |
| 접속 생존 제한 | 15 s | `src/world/domain/rules.py` |
| 방 정원 | 30명 | `src/world/domain/rules.py` |
| 클라이언트 이동 전송 | 100 ms 간격 | `src/static/game/world-connection.js` |
| 상태 전파 | 0.2 s 간격 | `src/world/presentation/router.py` |
| 인증 재확인 | 약 5 s 간격 | `src/world/presentation/router.py` |
| 낚시 쿨다운 | 10 s | `src/inventory/infrastructure/shared_fishing_cooldown.py` |
| 입질 입력 구간 | 1 s | `src/world/application/service.py` |

## 전환과 실행 구성

게임 진입점은 `src/game_main.py`, 업무 API는 `src/main.py`다. 게임 앱도 FastAPI의 ASGI/WebSocket 기능을 사용하지만 업무 도메인과 DB 모듈은 불러오지 않는다. 게임 서버의 `DATABASE_URL`과 JWT 서명 키 없이 독립 실행한다.

기존 쿠키 HTTP 게임 경로 `/v1/play/casts`, `/v1/play/casts/cancel`, `/v1/play/fishing-results`는 인증된 요청에 410을 반환한다. Bearer 지급 경로 `/v1/fishing-results`와 업무 API의 WebSocket 라우트는 등록하지 않는다. 새 클라이언트와 게임 서버를 함께 전환해야 한다. 기존 `world` 구현은 과거 동작 대조용으로 남지만 현재 `main`에 등록하지 않는다.

기존 `world_presences`, `fishing_attempts`와 보상 이력은 첫 전환에서 자동 삭제하지 않는다. 기존 완료 결과의 조회 범위와 신규 명령 처리 경계를 구분한다. 되돌릴 때 신규 접수 명령이 유실되거나 두 처리 경로가 중복 지급하지 않도록 접수 중단, 대기 명령 확인과 버전 복구 절차를 검증한다.

### 로컬 전체 구성

Docker Desktop과 uv를 준비하고 저장소 루트에서 실행한다. 새 DB에 카탈로그만 넣으며 시연용 아이템은 지급하지 않는다.

```powershell
uv run --frozen python scripts/new-local-game-env.py
docker compose --env-file .private/game-local.env up --build --detach --wait
docker compose --env-file .private/game-local.env exec -T backend /app/.venv/bin/python -m inventory.infrastructure.seed --catalog-only
```

`http://127.0.0.1:18080/register`에서 가입하고 `/v1/play`에 접속한다. NGINX가 WebSocket 연결을 두 게임 서버로 배분하며 Redis가 월드를 공유한다. `/internal/`은 공개 프록시에서 차단한다. PostgreSQL과 Redis, 업무 API와 개별 게임 포트는 호스트에 공개하지 않는다. 컨테이너 재생성 시 내부 DNS를 5 s 주기로 다시 조회한다.

설정 생성기는 기존 파일을 덮어쓰지 않는다. `.private/game-local.env`를 보존하며 PostgreSQL 볼륨을 재사용하는 동안 비밀번호를 임의 재생성하지 않는다. Compose의 일반 종료 명령은 `docker compose --env-file .private/game-local.env down`이며 볼륨은 보존한다.

### 설정과 변경 위치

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

### 데이터와 버전 복구

추가 테이블은 `game_commands`이며 기존 테이블을 삭제하거나 데이터를 옮기지 않는다. 시작 시 기존 `Base.metadata.create_all` 방식으로 추가 테이블을 만든다. 이 방식은 이후의 컬럼 변경 마이그레이션을 자동 처리하지 않으므로 후속 스키마 변경은 별도 마이그레이션이 필요하다.

이전 통합 버전으로 되돌릴 때는 게임 서버의 새 접수를 중단하고 Redis 미전달 큐 및 `game_commands.status='pending'`을 확인한다. 미완료 요청이 있으면 업무 처리기를 유지해 완료하거나 명시적인 처리 정책을 정해야 한다. 새 처리기를 중단한 채 과거 버전만 실행하면 pending이 영원히 남는다. DB 백업과 Redis AOF, 업로드 이미지 볼륨을 보존하고 이전 앱 버전으로 전환한다. 기존 버전은 새 결과 통지 프로토콜을 모르므로 클라이언트도 함께 되돌린다. 이 분기 자체는 사용자 결정에 따라 main에 병합하거나 PR을 만들지 않는다.

## 참고

- [FastAPI Background Tasks](https://fastapi.tiangolo.com/tutorial/background-tasks/): 응답 후 작업 실행 기능과 별도 작업 도구를 고려할 조건
- [PostgreSQL SELECT](https://www.postgresql.org/docs/current/sql-select.html): 행 잠금과 `SKIP LOCKED`
- [SQLAlchemy AsyncSession](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html): 동시 작업별 세션 분리 원칙. 실제 구현 시 저장소의 설치 버전에 맞춰 확인
- [Redis AOF](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/): 저장 방식과 장애 시 유실 구간
- [NGINX upstream resolve](https://nginx.org/en/docs/http/ngx_http_upstream_module.html#server): 컨테이너 주소 변경 시 DNS 재조회
