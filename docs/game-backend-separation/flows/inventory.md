# 낚시 성공에서 인벤토리 지급까지

게임 서버는 낚시가 성립했는지 판정한다. 업무 FastAPI는 그 요청을 PostgreSQL에 접수하고 기존 보상 규칙으로 아이템을 지급한다. 브라우저는 완료 결과를 받은 뒤에만 아이템을 표시한다.

현재 분리한 영구 명령은 `fishing.reward`다. 가방 화면과 인벤토리 조회 API는 기존 HTTP 경로를 사용한다.

## 지급 흐름

```mermaid
sequenceDiagram
    autonumber
    participant B as 브라우저
    participant G as 게임 서버
    participant R as Redis
    participant A as 업무 FastAPI
    participant W as 업무 앱 내부 처리기
    participant P as PostgreSQL

    B->>G: cast.begin (cast_id)
    G->>R: 물가, 접속 세대, 쿨다운 확인 후 투척 저장
    G-->>B: 입질 시작과 만료 시각
    B->>G: cast.catch (같은 cast_id)
    G->>R: 입질과 위치 검증, 미전달 명령과 큐 저장
    G-->>B: reply: submitting
    Note over B,G: 지급 요청의 영구 접수 확인 중
    G->>R: 전송 작업이 미전달 명령 하나를 점유
    G->>A: POST /internal/v1/game/commands
    A->>P: 중복과 세션 검사, pending 명령 commit
    A-->>G: 202 pending
    G->>R: 접수 기록 반영, 미전달 큐에서 제외
    W->>P: 처리 가능한 pending 행 잠금
    W->>P: 아이템, 지급 이력, succeeded 결과를 함께 commit
    loop 결과 조회 후 1 s 간격
        G->>A: GET /internal/v1/game/commands (미ACK 목록)
        A->>P: 사용자별 미확인 명령 조회
        A-->>G: pending 또는 완료 결과
        G-->>B: command.status (변경된 상태)
    end
    B->>B: succeeded 아이템 또는 failed 안내 표시
    B->>G: command.ack (command_id)
    G->>A: POST /internal/v1/game/commands/{id}/ack
    A->>P: acknowledged_at 기록 후 commit
    A-->>G: 204
    G-->>B: ACK 요청의 reply
```

그림은 정상 접수 후 지급에 성공하는 흐름이다. 기존 명령이 이미 완료됐거나 새 접수가 확정 거절되면 접수 API는 `200`과 해당 결과를 반환한다. 빠르게 처리되면 브라우저는 중간 `pending` 알림 없이 완료 결과를 먼저 볼 수도 있다.

## 1. 게임 서버가 낚시 성립을 판정한다

브라우저는 한 번의 낚시를 식별할 `cast_id`를 만들고 `cast.begin`을 보낸다. 게임 서버는 Redis에 있는 접속 세대, 물가 위치, 진행 중 투척과 쿨다운을 확인한다. 입질 시각은 Redis 시각을 기준으로 정하고 브라우저에 반환한다.

당기기 입력의 `cast.catch`에는 같은 `cast_id`를 넣는다. 게임 서버는 입질 구간과 투척 위치 유지 여부를 확인한다. 성공한 경우 낚시 상태, 미전달 명령과 전송 큐를 하나의 Redis 트랜잭션으로 기록하고 `submitting`을 반환한다.

이때 아이템 종류나 가격은 결정하지 않는다. 서버가 만드는 업무 명령에는 인증된 사용자와 세션, `kind: fishing.reward`, `payload.cast_id`가 들어간다. `command_id`는 `cast_id`와 같다.

관련 코드: [Redis `begin_cast`, `catch`](../../../src/game_server/world.py), [소켓 명령 분기](../../../src/game_server/app.py).

## 2. 전송 작업이 FastAPI의 접수를 확인한다

각 게임 서버에는 Redis의 미전달 명령을 보내는 `SubmissionWorker`가 있다. 전송 작업은 명령을 잠시 점유한 뒤 내부 HTTP로 보내며, 네트워크 실패나 응답 유실 시 같은 `command_id`로 재전송한다. 명령을 새 ID로 바꾸지 않는다.

업무 FastAPI는 기존 명령이 있으면 내용을 비교해 저장된 상태를 반환한다. 새 명령이면 사용자와 로그인 세션, 낚시 활성 여부를 다시 확인하고 `game_commands`에 기록한다. 정상 명령은 commit을 마친 뒤 `202 pending`으로 응답한다.

게임 서버는 접수 응답을 확인한 뒤 Redis 미전달 큐에서 제외한다. **`pending`은 PostgreSQL에 접수됐다는 뜻이며, 아직 아이템 지급 완료는 아니다.**

관련 코드: [게임 서버 전송 작업](../../../src/game_server/outbox.py), [접수 API](../../../src/game_backend/presentation/router.py), [접수 서비스](../../../src/game_backend/service.py), [명령 저장소](../../../src/game_backend/infrastructure/command_store.py).

## 3. 업무 앱 내부 처리기가 지급을 확정한다

`GameCommandWorker`는 업무 FastAPI의 lifespan에서 시작하는 비동기 작업이다. 별도 메시지 브로커가 아니라 PostgreSQL의 `pending` 행을 읽는다. 전송을 담당하는 게임 서버의 `SubmissionWorker`와 역할이 다르다.

처리기는 `FOR UPDATE SKIP LOCKED`로 작업 하나를 잡는다. 다른 처리기가 이미 잠근 행은 건너뛰므로 여러 업무 프로세스가 같은 명령을 동시에 지급하지 않는다.

기존 인벤토리 서비스가 보상을 추첨하고 아이템과 지급 이력을 준비한다. 같은 DB 세션에서 명령의 `result`와 `succeeded` 상태까지 기록한 뒤 한 번 commit한다. 중간 오류가 나면 전부 rollback하며, 대상 사용자 문제 등 확정 실패와 재시도할 오류를 구분해 기록한다.

```mermaid
flowchart LR
    A[pending 행 잠금] --> B[기존 규칙으로 보상 추첨]
    B --> C[아이템과 지급 이력 저장]
    C --> D[succeeded 결과 저장]
    D --> E[같은 트랜잭션 commit]
```

같은 명령을 다시 보내도 PostgreSQL의 고유 ID와 내용 비교가 기존 결과를 돌려준다. 아이템, 지급 이력과 완료 결과가 따로 확정되는 구간을 만들지 않는다.

관련 코드: [업무 처리기](../../../src/game_backend/worker.py), [보상 준비](../../../src/inventory/application/fishing_service.py), [인벤토리 트랜잭션](../../../src/inventory/application/service.py), [앱 시작과 종료](../../../src/main.py).

## 4. 게임 서버가 결과를 읽고 브라우저가 표시한다

게임 서버의 결과 루프는 사용자별 미ACK 명령 목록을 내부 HTTP로 조회하고, 각 조회 주기 뒤 1 s를 기다린다. 목록이 100개를 넘으면 커서로 다음 페이지를 읽는다. Redis에서는 아직 영구 접수를 확인하지 못한 `submitting`만 통지하고, 접수 이후 상태는 PostgreSQL 응답을 기준으로 삼는다.

상태가 바뀌면 `command.status`를 WebSocket으로 보낸다. 브라우저의 화면 상태는 다음처럼 구분한다.

| 상태 | 확정된 사실 | 화면 동작 |
| --- | --- | --- |
| `submitting` | 게임 판정 후 영구 접수를 확인하지 못한 요청이 Redis에 있음 | 영구 접수 확인 중으로 표시 |
| `pending` | PostgreSQL 접수 완료 | 아이템 지급 처리 중으로 표시 |
| `succeeded` | 아이템, 이력과 결과 commit 완료 | 실제 인벤토리 아이템 표시 |
| `failed` | 업무 서버가 최종 실패를 기록 | 확정된 실패 안내 표시 |
| 응답 불확실 | 연결이나 응답을 확인하지 못함 | 실패나 새 지급으로 단정하지 않고 같은 ID 조회 |

결과를 기다리는 동안 이동과 heartbeat는 계속 처리한다. 클라이언트는 이전 보상 결과가 불명확할 때 새 낚시를 시작하지 않는다. `command.get`은 기존 기록 조회만 수행하며 지급 명령을 생성하지 않는다.

관련 코드: [게임 서버 결과 루프](../../../src/game_server/app.py), [브라우저 요청과 응답](../../../src/static/game/world-connection.js), [낚시 상태 처리](../../../src/static/game/fishing.js).

## 5. 화면 반영 뒤 ACK로 수신을 기록한다

브라우저는 성공 창이나 실패 안내가 실제 화면에 반영된 뒤 `command.ack`를 보낸다. 소켓이 결과를 받았다는 이유만으로 바로 ACK하지 않는다.

게임 서버가 ACK를 업무 FastAPI에 전달하면 소유자를 확인하고 `acknowledged_at`을 저장한다. 명령과 지급 결과 자체는 삭제하지 않는다. `pending` 명령은 아직 확인 처리할 수 없다.

ACK 전에 연결이 끊겼다면 다음 접속의 미ACK 목록으로 결과를 다시 전달한다. 브라우저는 `command_id`와 아이템 ID로 중복 표시를 줄이며, 현재 사용자와 다른 결과를 반영하지 않는다. 상세 재시도와 장애별 처리는 [복구 흐름](recovery.md)을 따른다.

관련 코드: [화면의 결과 확인 호출](../../../src/static/game/play.js), [ACK와 중복 결과 처리](../../../src/static/game/fishing.js), [DB의 `acknowledge`](../../../src/game_backend/infrastructure/command_store.py).

## 기존 가방 조회와의 차이

| 사용자 행동 | 경로 | 처리 방식 |
| --- | --- | --- |
| 게임에서 낚시하고 보상받기 | 게임 WebSocket의 `cast.*`, `command.*` | 게임 판정 후 영구 명령 접수, 결과 통지 |
| 가방 화면 열기 | `GET /inventory`, `GET /inventory/{item_id}` | 브라우저가 업무 FastAPI에 HTTP 요청, 현재 소유 아이템을 HTML로 조회 |
| 인벤토리 JSON 조회 | `GET /v1/inventory`, `GET /v1/inventory/{item_id}` | 기존 인증을 거쳐 업무 FastAPI에서 직접 조회 |

가방 조회를 게임 서버로 우회시키거나 결과 알림의 임시 목록으로 대체하지 않는다. 지급이 완료되면 기존 가방 화면에서도 같은 DB 아이템을 읽는다. 이전 게임용 HTTP 명령 `/v1/play/casts`, `/v1/play/casts/cancel`, `/v1/play/fishing-results`는 `410 GAME_COMMAND_MOVED`를 반환한다.

관련 코드: [가방 화면](../../../src/inventory/presentation/web_router.py), [인벤토리 조회 API](../../../src/inventory/presentation/router.py), [이전 게임 명령 종료 응답](../../../src/client/web_router.py).

전체 필드와 제한값은 [기술 명세](../architecture/technical-spec.md), 실행 근거는 [검증 결과](../verification/results.md)를 참고한다.

[흐름 목록으로](README.md)
