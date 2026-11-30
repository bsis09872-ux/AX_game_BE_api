# 장애와 재접속 복구

복구 기준은 **PostgreSQL 접수 트랜잭션의 commit 여부**다. 접수 전에는 Redis의 재전송 기록에 의존하고, 접수 후에는 PostgreSQL의 명령과 결과를 기준으로 처리한다. 게임 연결이 끊겨도 이미 접수된 명령을 취소하지 않는다.

[흐름 목록](README.md) / [기술 명세](../architecture/technical-spec.md) / [검증 결과](../verification/results.md)

## 접수 전후의 저장 경계

| 상태 | 의미 | 복구에 사용하는 기록 |
| --- | --- | --- |
| `submitting` | 게임 판정과 Redis 기록은 끝났지만 게임 서버가 영구 접수를 확인하지 못함 | Redis의 검증 명령과 미전달 큐. 접수 응답이 유실됐다면 PostgreSQL에도 이미 존재할 수 있음 |
| `pending` | PostgreSQL 접수 commit 완료, 아이템 지급은 처리 중 | PostgreSQL 명령 행 |
| `succeeded` | 아이템, 지급 이력과 성공 결과를 같은 트랜잭션으로 commit 완료 | PostgreSQL 아이템, 이력과 명령 결과 |
| `failed` | 접수 또는 업무 검증에서 최종 실패가 확정됨 | PostgreSQL 명령의 오류 결과 |

`submitting`을 지급 성공이나 PostgreSQL 미접수의 증거로 사용하지 않는다. FastAPI가 commit한 직후 응답이 끊기면 Redis에는 `submitting`, PostgreSQL에는 `pending` 또는 완료 결과가 동시에 남을 수 있다.

```mermaid
sequenceDiagram
    participant G as 게임 서버
    participant R as Redis
    participant S as 게임 서버의 제출기
    participant A as 업무 FastAPI
    participant D as PostgreSQL
    G->>R: 낚시 성공 판정 + 명령 + 미전달 큐를 원자 저장
    Note over G,R: 클라이언트에 submitting 알림
    S->>R: 제출할 명령을 가져와 10초 임대
    S->>A: POST commands, 동일 command_id
    A->>D: 기존 명령 확인 또는 신규 접수 후 commit
    Note over A,D: 여기부터 PostgreSQL 기록으로 복구
    alt 접수 응답 도착
        A-->>S: 202 pending 또는 200 최종 결과
        S->>R: 미전달 큐에서 제거, 제출 한도 반환
    else commit 후 응답 유실
        S->>R: submitting 유지, 재시도 예약
        S->>A: 같은 command_id와 내용으로 재전송
        A->>D: 기존 명령 조회
        A-->>S: 저장된 상태와 결과 반환
        S->>R: 미전달 큐에서 제거
    end
```

Redis 큐를 읽는 주체는 **게임 서버의 `SubmissionWorker`**다. 이 제출기가 내부 HTTP로 FastAPI에 요청한다. FastAPI가 Redis 큐를 직접 소비하거나 게임 서버로 완료 콜백을 보내는 구조가 아니다.

재전송할 때 `command_id`를 새로 만들지 않는다. 낚시에서는 `command_id == cast_id`이며, 같은 사용자와 같은 내용이면 기존 상태를 반환한다. 같은 ID의 소유자나 내용을 바꾸면 `409`로 거절한다. 이미 접수된 명령은 최초 로그인 세션이 만료되거나 ACK가 끝나도 같은 결과를 조회할 수 있다.

접수 전 기록은 [RedisWorld.catch](../../../src/game_server/world.py), 재전송은 [SubmissionWorker](../../../src/game_server/outbox.py), 중복 판정은 [accept_command](../../../src/game_backend/service.py)와 [CommandStore](../../../src/game_backend/infrastructure/command_store.py)가 담당한다.

## 게임 서버 종료와 새 연결

게임 서버 A가 종료돼도 공유 Redis가 살아 있으면 게임 서버 B의 제출기가 남은 명령을 전달할 수 있다. A가 명령을 가져간 직후 종료됐다면 10초 임대가 지난 뒤 다른 제출기가 가져간다. HTTP 오류를 받은 요청은 대기 간격을 늘려 최대 30초 간격으로 재시도한다.

새 WebSocket 연결은 FastAPI 인증을 다시 받은 뒤 Redis에서 새 `connection_id`를 발급받는다. 이전 세대의 이동은 거절하고 연결을 `4409`로 닫는다. 이전 소켓의 종료 정리도 세대를 비교하므로 새 접속 기록을 지우지 않는다.

새 세대는 아직 성공 판정을 받지 않은 이전 투척을 이어받지 않는다. 반면 이미 `submitting`으로 기록한 지급 명령은 이전 소켓이 종료됐다는 이유로 지우지 않는다. PostgreSQL에 접수된 요청도 게임 서버의 수명과 분리되어 계속 처리된다.

```mermaid
sequenceDiagram
    participant C as 클라이언트
    participant G as 새 게임 서버 B
    participant R as Redis
    participant A as 업무 FastAPI
    participant D as PostgreSQL
    C->>G: WebSocket 재연결
    G->>A: 로그인 세션 확인
    A-->>G: 인증된 사용자와 세션
    G->>R: 새 접속 세대 등록
    G-->>C: welcome
    G->>R: 사용자별 미전달 상태 조회
    G-->>C: 남아 있는 submitting 상태
    loop 1초 간격으로 다음 페이지 조회
        G->>A: GET commands, 사용자와 cursor
        A->>D: ACK되지 않은 명령 조회
        A-->>G: pending 또는 최종 결과, next_cursor
        G-->>C: command.status
    end
```

상태 복구는 [게임 앱의 statuses 루프](../../../src/game_server/app.py)가 수행한다. 한 페이지는 최대 100건이며 다음 페이지를 이어 읽는다. 결과가 많거나 업무 서버가 지연되면 전달도 늦어질 수 있다. Redis 복구와 인증이 끝나 정상 연결을 만든 뒤에는 PostgreSQL에 접수된 결과를 다시 조회할 수 있다.

## 업무 처리 중 실패와 재시도

FastAPI의 `GameCommandWorker`는 PostgreSQL에서 처리 시각이 된 `pending` 행을 `FOR UPDATE SKIP LOCKED`로 선택한다. 아이템 지급, 지급 이력과 명령의 성공 결과를 한 트랜잭션으로 확정한다.

```mermaid
flowchart TD
    P["PostgreSQL pending 명령"] --> L["worker가 행 잠금 획득"]
    L --> W["기존 인벤토리 규칙으로 지급 준비"]
    W --> T{"처리 결과"}
    T -->|성공| C["아이템 + 이력 + succeeded를 함께 commit"]
    T -->|예외 또는 종료| R["미확정 변경 rollback, 잠금 해제"]
    R --> K{"실패 조건"}
    K -->|지급 대상 없음| F["failed 결과 기록"]
    K -->|DB 오류 또는 보상 카탈로그 없음| B["pending 유지, 재시도 시각 기록"]
    K -->|프로세스 종료| P
    B --> P
```

프로세스가 commit 전에 종료되면 미확정 변경은 rollback되고 다른 worker가 `pending`을 다시 처리한다. commit이 끝난 뒤 종료됐다면 이미 `succeeded`이므로 다시 지급하지 않는다. 영구적인 `processing` 상태를 따로 남겨 복구를 막지 않는다.

처리 중 오류의 재시도 간격은 0.5초부터 최대 30초다. rollback 후 실패 이력을 기록할 때도 이전 시도 횟수와 재시도 시각을 비교하므로, 늦게 돌아온 worker가 다른 worker의 완료나 새 재시도 기록을 덮어쓰지 않는다. 구체적인 처리는 [GameCommandWorker](../../../src/game_backend/worker.py)에 있다.

## 완료 결과 유실과 ACK

WebSocket 전송 성공은 화면 표시 완료를 뜻하지 않는다. 클라이언트는 성공 창이나 실패 안내를 실제 화면에 반영한 뒤 `command.ack`를 보낸다. ACK는 PostgreSQL의 `acknowledged_at`을 기록하며, 명령과 아이템 결과를 삭제하지 않는다.

| 끊긴 지점 | 복구 동작 |
| --- | --- |
| 지급 commit 후 `command.status` 전달 전 | 새 연결에서 미ACK 목록을 읽어 완료 결과를 다시 전달 |
| 화면 표시 후 ACK 요청 유실 | 클라이언트가 같은 ID로 ACK 재시도. 계속 실패하면 재접속 시 미ACK 목록으로 다시 복구 |
| ACK commit 후 응답 유실 | 같은 ACK를 다시 보내도 기록을 중복 생성하지 않음. 이후 미ACK 목록에서는 제외 |
| 요청 응답을 확인하지 못함 | `command.get`으로 먼저 조회. 명령이 없다는 응답일 때만 같은 `cast_id`의 `cast.catch`를 다시 시도 |

`command.get`은 조회만 수행하며 새 보상을 만들지 않는다. 클라이언트는 현재 화면 수명 안에서 명령 ID와 아이템 ID로 중복 표시를 막는다. 브라우저를 다시 열었을 때 미ACK 결과가 다시 표시될 수 있지만, 서버의 동일 명령 지급이 반복되는 것은 아니다. 화면 표시와 ACK 재시도는 [Fishing](../../../src/static/game/fishing.js), 서버의 ACK 저장은 [CommandStore.acknowledge](../../../src/game_backend/infrastructure/command_store.py)를 참고한다.

## 복구 보장의 한계

- [Compose 설정](../../../compose.yaml)은 Redis AOF를 켜고 `appendfsync everysec`를 사용한다. 매 요청마다 디스크 동기화를 완료하는 설정이 아니므로 비정상 종료 시 최근 쓰기가 손실될 수 있다. PostgreSQL에 접수되지 않은 투척과 `submitting` 명령은 이 경우 복구되지 않을 수 있다.
- Redis 정상 재시작에서 AOF 보존은 검증했지만 전원 손실, Redis 복제, Cluster와 자동 장애 조치는 검증하지 않았다. 게임 서버 여러 개를 실행하는 것만으로 Redis의 고가용성이 확보되지는 않는다.
- 서비스 키 오류와 내부 계약의 `409`/`422`는 성공이나 지급 실패로 임의 확정하지 않는다. 미전달 큐에서 재시도하므로 설정이나 프로토콜을 수정해야 한다. 별도 격리 큐는 없다.
- 미전달 요청은 기본 전체 10,000건, 사용자별 32건까지 받는다. 한도를 넘으면 새 요청을 `COMMAND_BUSY`로 거절한다. 이 한도와 `noeviction` 설정이 디스크나 메모리 여유를 보장하지는 않는다.
- PostgreSQL 접수 후의 복구도 해당 DB 기록이 보존된다는 조건에 따른다. 게임 서버 종료 복구와 DB 자체 손실의 복구는 별개이며, 실제 수행한 백업/복원과 미검증 범위는 [검증 결과](../verification/results.md)에 구분한다.
