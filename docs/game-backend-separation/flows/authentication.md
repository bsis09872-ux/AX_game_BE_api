# 인증에서 게임 입장까지

사용자는 업무 FastAPI에서 로그인한다. 게임 서버는 브라우저가 연결할 때 전달한 쿠키를 내부 인증 API로 확인하고, 인증에 성공한 사용자만 Redis 월드에 등록한 뒤 `welcome`을 보낸다.

## 로그인과 입장 흐름

```mermaid
sequenceDiagram
    autonumber
    participant B as 브라우저
    participant A as 업무 FastAPI
    participant P as PostgreSQL
    participant G as 게임 서버
    participant R as Redis

    B->>A: POST /login (로그인 ID, 비밀번호)
    A->>P: 회원 확인, 로그인 세션 저장
    P-->>A: 세션 commit
    A-->>B: HttpOnly 쿠키 발급, /me로 이동
    B->>A: GET /v1/play
    A-->>B: 게임 화면과 공개 WebSocket URL
    B->>G: WS /v1/ws/world 연결, hello 전송
    Note over B,G: 브라우저가 연결 요청에 access_token 쿠키를 첨부
    G->>G: Origin 검사, access_token 확인
    G->>A: POST /internal/v1/game/auth
    Note over G,A: access_token 본문, X-Game-Service-Key 헤더
    A->>P: 세션과 활성 회원 확인
    A-->>G: 사용자, 세션, 만료 시각과 낚시 활성 여부
    G->>R: 방 정원 확인, 새 접속 세대와 플레이어 등록
    R-->>G: 입장 상태
    G-->>B: welcome
    loop 접속 중 5 s마다
        G->>A: 같은 연결 토큰으로 인증 재검사
        A-->>G: 현재 인증 결과
    end
```

그림의 브라우저 요청은 공개 NGINX를 거친다. 로그인과 게임 HTML은 업무 FastAPI로, WebSocket은 게임 서버 A 또는 B로 연결된다. NGINX 분기는 [전체 연결](README.md#전체-연결)을 참고한다.

## 1. 업무 FastAPI가 로그인 세션을 만든다

`POST /login`은 로그인 정보와 요청 Origin을 확인한다. 기존 인증 서비스가 비밀번호와 회원 활성 상태를 검사하고 PostgreSQL에 로그인 세션을 commit한 뒤 토큰을 발급한다.

응답은 `access_token`과 `refresh_token`을 `HttpOnly`, `SameSite=Lax`, `Path=/` 쿠키로 저장한다. `Secure` 속성은 웹 실행 설정을 따른다. 게임 JavaScript가 토큰 원문을 읽어 패킷에 넣지 않는다.

사용자가 `/v1/play`를 열 때도 업무 FastAPI가 로그인 상태를 확인한다. HTML에는 `GAME_WEBSOCKET_URL`에서 정한 공개 소켓 주소를 넣는다. 기본값은 같은 호스트의 `/v1/ws/world`다.

관련 코드: [로그인 웹 라우터](../../../src/auth/presentation/web_router.py), [쿠키와 Origin 처리](../../../src/auth/presentation/web_dependencies.py), [인증 서비스](../../../src/auth/application/service.py), [게임 화면 라우터](../../../src/client/web_router.py).

## 2. 게임 서버가 업무 FastAPI에 인증을 맡긴다

게임 서버는 WebSocket 요청의 Origin이 설정과 정확히 같은지 확인하고 `access_token` 쿠키를 읽는다. 이어 내부 `POST /internal/v1/game/auth`를 호출한다.

이 호출에는 두 종류의 인증 정보가 있다.

| 정보 | 확인하는 대상 | 전달 위치 |
| --- | --- | --- |
| `access_token` | 어떤 플레이어가 접속했는지, 세션이 유효한지 | 내부 인증 요청 본문 |
| `X-Game-Service-Key` | 허용한 게임 서버의 호출인지 | 내부 HTTP 헤더 |

업무 FastAPI가 토큰 서명과 만료를 검사하고, 연결된 로그인 세션의 폐기 여부와 활성 회원 여부를 확인한다. 성공 응답의 `user_id`, `session_id`를 이후 게임 요청의 신원으로 사용한다. 클라이언트가 보낸 사용자 ID를 신원으로 삼지 않는다.

게임 서버에는 업무 DB 연결 정보와 JWT 서명 키가 필요하지 않다. 내부 서비스 키는 게임 서버와 업무 FastAPI가 공유하며 브라우저에는 내려주지 않는다. 공개 NGINX를 통한 `/internal/` 접근도 차단한다.

관련 코드: [게임 소켓의 `world_socket`](../../../src/game_server/app.py), [내부 HTTP 클라이언트](../../../src/game_server/backend.py), [내부 인증 라우터](../../../src/game_backend/presentation/router.py).

## 3. 인증 성공 후 Redis 월드에 등록한다

게임 서버는 `hello`의 방과 외형을 검증하고 Redis의 방 정원을 확인한다. 입장하면서 새 `connection_id`를 발급해 해당 사용자의 접속 세대를 기록한다. 게임 서버 A와 B 모두 같은 Redis 상태를 읽으므로 서로 다른 서버에 연결된 플레이어도 같은 방에서 만난다.

`welcome`은 인증과 Redis 입장이 끝난 뒤 전송한다. WebSocket 전송 연결을 수락하는 `accept()`와 게임 입장이 확정되는 `welcome`은 별개다. 소켓이 열렸다는 이유만으로 게임 조작을 허용하지 않는다.

같은 계정이 다른 창에서 새로 들어오면 새 접속 세대가 이전 접속을 대체한다. 이전 소켓의 이동이나 종료 처리가 새 플레이어 기록을 덮어쓰거나 삭제하지 않도록 세대를 비교한다.

관련 코드: [Redis `join`, `current`, `leave`](../../../src/game_server/world.py), [클라이언트의 `welcome` 처리](../../../src/static/game/world-connection.js).

## 4. 연결 중에도 인증을 재검사한다

게임 서버는 인증 재검사를 5 s 간격으로 수행한다. 이동 수신과 월드 전파는 별도 비동기 작업으로 실행한다. 재검사 결과의 사용자와 세션이 처음 접속한 신원과 같은지도 확인한다.

| 상황 | 서버와 브라우저의 동작 |
| --- | --- |
| 토큰 없음 또는 인증 실패 | 게임 서버가 코드 `4401`로 종료한다. 브라우저가 기존 세션 확인과 갱신을 시도하고, 실패가 확정되면 로그인 화면으로 이동한다. |
| 인증 API 일시 장애 | 게임 서버가 코드 `1013`으로 종료한다. 브라우저가 지연을 두고 재연결한다. |
| 다른 창의 새 접속이 기존 접속을 대체 | 기존 연결이 코드 `4409`로 종료된다. 해당 창은 자동 재접속 경쟁을 멈추고 안내를 표시한다. |
| 화면을 떠남 | 클라이언트가 소켓과 타이머를 정리하고, 서버가 해당 접속 세대의 상태를 정리한다. |

이미 열린 소켓은 최초 연결 시 읽은 access token을 계속 검사한다. 쿠키가 갱신됐다고 열린 소켓의 토큰이 자동 교체되지는 않으며, 재연결할 때 새 쿠키를 읽는다.

관련 코드: [인증 루프와 종료 코드](../../../src/game_server/app.py), [브라우저 재연결](../../../src/static/game/world-connection.js), [브라우저 세션 갱신](../../../src/static/auth-session.js).

이후 지급 명령을 새로 접수할 때도 업무 FastAPI가 사용자와 로그인 세션을 다시 확인한다. 해당 과정은 [낚시 보상과 인벤토리](inventory.md)에서 이어진다. 재연결 후 상태 복구는 [복구 흐름](recovery.md), 세부 계약은 [기술 명세](../architecture/technical-spec.md)를 참고한다.

[흐름 목록으로](README.md)
