# 서버 사이의 요청 흐름

브라우저는 로그인과 가방 조회를 업무 FastAPI에 HTTP로 요청하고, 이동과 낚시는 별도 게임 서버와 WebSocket으로 주고받는다. 게임 서버 여러 개가 Redis에서 같은 월드 상태를 공유하며, 영구 아이템 지급은 업무 FastAPI와 PostgreSQL이 처리한다.

게임 서버도 FastAPI의 WebSocket 기능으로 작성되어 있다. 여기서 **업무 FastAPI**는 `main:app`, **게임 서버**는 `game_main:app`을 뜻하며 서로 다른 프로세스다.

## 전체 연결

```mermaid
flowchart LR
    B[브라우저] -->|로그인, 화면, 가방 HTTP| N[공개 NGINX]
    B <-->|이동, 낚시 WebSocket| N
    N -->|일반 HTTP| A[업무 FastAPI]
    N <-->|연결별 배분| G1[게임 서버 A]
    N <-->|연결별 배분| G2[게임 서버 B]
    G1 <--> R[(Redis 공유 월드)]
    G2 <--> R
    G1 <-->|내부 HTTP| A
    G2 <-->|내부 HTTP| A
    A --> P[(PostgreSQL)]
```

NGINX는 `/v1/ws/world` 연결을 게임 서버에 배분하고, 나머지 공개 HTTP 요청은 업무 FastAPI로 보낸다. 서버 간 `/internal/` 경로는 공개 NGINX에서 차단한다. 이미 연결된 소켓의 패킷마다 게임 서버를 다시 고르는 방식은 아니다.

| 구성 | 이 흐름에서 맡는 일 |
| --- | --- |
| 브라우저 | 입력 전송, 상태 표시, 완료 결과를 화면에 반영한 뒤 ACK 전송 |
| 게임 서버 | 인증 결과 확인 후 입장, 이동과 낚시 판정, 지급 요청 전달, 결과 통지 |
| Redis | 여러 게임 서버가 공유하는 접속, 위치, 투척, 쿨다운과 미전달 요청 |
| 업무 FastAPI | 기존 사용자 인증, 명령 영구 접수, 결과 조회와 가방 화면 |
| 업무 FastAPI 내부 처리기 | 접수된 명령을 읽고 보상과 결과를 한 트랜잭션으로 확정 |
| PostgreSQL | 계정과 세션, 소유 아이템, 지급 이력과 명령 결과 |

게임 서버는 PostgreSQL에 직접 접근하지 않는다. 움직일 때마다 업무 DB에 위치를 쓰던 경로를 Redis로 옮겼다. 인증 재검사와 지급 결과 조회를 위한 내부 HTTP 통신은 계속 존재한다.

## 읽는 순서

| 순서 | 문서 | 확인할 내용 |
| --- | --- | --- |
| 1 | [인증과 입장](authentication.md) | 로그인 쿠키가 게임 서버의 인증과 Redis 입장으로 이어지는 과정 |
| 2 | [낚시 보상과 인벤토리](inventory.md) | 낚시 성공, 영구 접수, 지급, 결과 표시와 ACK의 경계 |
| 3 | [재연결과 장애 복구](recovery.md) | 응답 유실, 프로세스 종료와 미확인 결과를 복구하는 과정 |

## 목적별 문서 위치

흐름 문서는 한 요청을 따라가며 각 서버가 무엇을 하는지 설명한다. 필드 전체와 제한값, 실행 절차와 검증 결과는 아래 문서에서 관리한다.

| 폴더 | 문서 | 용도 |
| --- | --- | --- |
| `planning/` | [기획 명세](../planning/product-spec.md) | 이번 분리의 목적, 확정 범위와 사용자 동작 |
| `architecture/` | [기술 명세](../architecture/technical-spec.md) | 모듈 책임, 패킷, 데이터와 오류 계약 |
| `flows/` | 현재 문서와 개별 흐름 | 인증, 지급과 복구를 요청 순서대로 이해 |
| `operations/` | [로컬 실행](../operations/local-run.md) | 설정 생성, 실행과 종료 |
| `verification/` | [검증 결과](../verification/results.md) | 실제 실행한 검사, 환경과 남은 제약 |

## 코드를 읽을 때 시작할 곳

- [업무 앱 진입점](../../../src/main.py): 공개 HTTP, 내부 API와 업무 처리기의 조립.
- [게임 앱 진입점](../../../src/game_main.py), [소켓 처리](../../../src/game_server/app.py): 입장부터 연결 종료까지의 수명.
- [공개 NGINX 라우팅](../../../deploy/nginx.conf): HTTP와 WebSocket의 분기.
- [클라이언트 연결](../../../src/static/game/world-connection.js): 소켓 요청과 응답, 재연결과 대기 요청 정리.

[서버 분리 문서 처음으로](../README.md)
