# 낚시 클라이언트와 분리 서버

업무 FastAPI가 게임 화면과 로그인, 가방, 경매와 지갑을 제공합니다. 게임의 양방향 통신은 별도 `game_main:app`으로 연결하며 여러 게임 서버가 Redis의 월드를 공유합니다. [분리 문서 목록](../../docs/game-backend-separation/README.md)에서 기획과 기술 명세를 찾을 수 있으며, [요청과 복구 흐름](../../docs/game-backend-separation/flows/README.md)과 [로컬 실행 안내](../../docs/game-backend-separation/operations/local-run.md)를 함께 확인합니다.

## 실행과 조작

루트 README의 Compose 구성으로 실행한 뒤 `/v1/play`에 접속합니다. WASD/방향키로 이동하고 물가에서 클릭/스페이스로 낚싯대를 꺼내 투척합니다. 입질 시간 안에 다시 당기면 게임 서버가 판정합니다. `world`, `lake`, `halloween` 맵을 지원합니다.

가방과 경매 버튼은 기존 화면을 게임 위에 엽니다. 이번 작업은 서버와 통신 경계의 검증이며 정식 기획의 인게임 현장 경매 UI나 루트 모션을 구현한 것은 아닙니다.

## 통신과 지급

| 경로 또는 패킷 | 역할 |
| --- | --- |
| 업무 API `GET /v1/play` | 쿠키 인증한 게임 화면과 공개 WS 주소 제공 |
| 게임 서버 `WS /v1/ws/world` | 정확한 Origin 확인, FastAPI 인증 후 입장 |
| `hello`, `welcome`, `move`, `state`, `correct` | 입장, 이동과 공유 월드 상태 |
| `cast.begin`, `cast.cancel`, `cast.catch` | 투척 시작, 취소, 서버 판정 |
| `reply` | `request_id`에 대응하는 즉시 요청 결과 |
| `command.status` | 전송 확인 중/영구 접수/지급 완료/실패 통지 |
| `command.get`, `command.ack` | 결과 조회와 화면 반영 후 수신 확인 |

아이템과 이력, 명령 결과가 함께 commit된 `succeeded`를 받은 뒤에만 아이템을 표시합니다. `submitting`과 `pending` 동안은 이동할 수 있고 새로운 낚시는 막습니다. 시간 초과 시 동일 ID로 결과를 조회하며 조회 자체가 지급을 만들지 않습니다. 결과를 화면에 반영한 뒤 ACK하고, 일시 실패 시 제한된 재시도를 수행합니다.

이전 쿠키 게임 HTTP 경로는 410을 반환하며 `/v1/fishing-results`는 등록하지 않습니다. 과거 DB 월드와 Redis 월드를 혼용하지 않도록 화면을 새로고침해야 합니다. FastAPI에 영구 접수된 보상은 게임 프로세스가 종료돼도 처리와 재조회가 가능합니다.

## 코드 위치

| 파일 | 변경할 내용 |
| --- | --- |
| `web_router.py` | 화면과 공개 WS 주소, 이전 HTTP 경로 종료 |
| `../static/game/world-connection.js` | 소켓 수명, 재접속, 요청 대기와 상태 통지 |
| `../static/game/api.js` | WebSocket 게임 명령 어댑터 |
| `../static/game/fishing.js` | 낚시 화면 상태, 결과 복구와 ACK |
| `../game_server/` | Redis 공유 월드와 FastAPI 연결 |
| `../game_backend/` | 영속 명령 접수와 인벤토리 트랜잭션 |

공통 page-renderer가 화면 수명을 소유합니다. 페이지 `signal` 중단 시 소켓, 타이머, 대기 요청을 정리하며 같은 게임 화면을 반복 클릭할 때 캔버스를 중복 생성하지 않습니다. 맵 변경 시 서버의 Tiled 기하 캐시를 갱신하도록 게임 프로세스를 재시작합니다.

## 검증

```powershell
node --test scripts/check-fishing-client.mjs
uv run --frozen python scripts/test-game-commands.py --database
uv run --frozen python scripts/test-redis-world.py
uv run --frozen python scripts/verify-game-separation.py
uv run --frozen --with playwright python scripts/verify-game-browser.py
```

DB/Redis 검증은 별도 로컬 QA 서비스를 요구합니다. 설정과 실제 수행 결과는 [검증 기록](../../docs/game-backend-separation/verification/results.md)에 있습니다. 과거 `verify-game-integration.py`는 분리 전 HTTP 게임 계약을 검증하므로 현재 분리 검증에 사용하지 않습니다. 방 정원 30명은 코드 제한값이며 수용 성능을 보장하는 부하 시험 결과가 아닙니다.

## 리소스 출처

화면과 리소스는 팀의 게임 클라이언트 작업본에서 선별했습니다. 서버의 메모리 방 구현과 본문 없는 보상 지급은 가져오지 않았습니다.

- Phaser 4.2.1: [MIT 라이선스](../static/vendor/phaser/LICENSE.md), 로컬 파일 한 벌 사용
- 캐릭터, UI, 오프닝 관객은 게임 작업본의 Kenney Tiny 팩 기반 리소스입니다. 기존 타일 리소스의 [Kenney 라이선스](../static/tiles/LICENSE-kenney.txt)와 [Land of Pixels 라이선스](../static/tiles/LICENSE-land-of-pixels.txt)를 함께 유지합니다.
- 오프닝용 로고: 팀 게임 작업본의 `catch-and-bid-logo-opening.png`

원본 설명 중 메모리 방, 이전 `/play` 경로, 기존에 없는 테스트 경로와 통신 메시지는 현재 구현에 맞게 수정했습니다.
