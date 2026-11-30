<p align="center">
  <img src="docs/readme/banner.svg" alt="Catch&amp;Bid, 낚시로 얻은 아이템을 경매장에서 거래하는 게임 데모" width="100%">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.13-3776AB?style=flat-square&amp;logo=python&amp;logoColor=white" alt="Python 3.13">
  <img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&amp;logo=fastapi&amp;logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/SQLAlchemy-async-D71F00?style=flat-square" alt="SQLAlchemy async">
  <img src="https://img.shields.io/badge/PostgreSQL-4169E1?style=flat-square&amp;logo=postgresql&amp;logoColor=white" alt="PostgreSQL">
  <img src="https://img.shields.io/badge/Jinja2-B41717?style=flat-square&amp;logo=jinja&amp;logoColor=white" alt="Jinja2">
</p>

<p align="center">
  <b>백엔드 4계층 구조를 직접 만들어 보며 게임 데모를 구현한 팀 프로젝트</b><br>
  <i>낚시 아이템을 경매장에서 거래하는 주제의 게임을 여섯 개의 도메인과 웹 화면으로 구현</i>
</p>

<p align="center">
  <a href="#팀원과-역할-분담">팀 소개</a> / <a href="#협업-과정">협업 과정</a> / <a href="#프로젝트-구조">프로젝트 구조</a> / <a href="#화면-미리보기">화면 미리보기</a> / <a href="#실행-방법">실행 방법</a>
</p>

## 프로젝트 소개

Catch&Bid는 _"낚시로 얻은 아이템을 경매장에서 골드로 거래하는 게임"_ 컨셉으로 백엔드 4계층 (presentation / application / domain / infrastructure) 구조를 공부하기 위해 만든 학습용 팀 프로젝트입니다. FastAPI와 PostgreSQL로 만들었고, JSON API와 서버가 직접 그리는 웹 화면(Jinja2)을 같은 앱에서 함께 제공합니다. 기능별 도메인을 나누어 팀원이 각각 맡았고, 도메인끼리는 서로의 내부를 직접 부르지 않고 계약(Protocol)과 어댑터로 연결합니다.  
_※ 다만 낚시터(world)는 외부에서 따로 만든 게임 클라이언트를 이 저장소에 연결했기 때문에 inventory · auth · users를 직접 호출하는 예외 도메인입니다._

| 구성   | 내용                                                                                      |
| ------ | ----------------------------------------------------------------------------------------- |
| 도메인 | 인증(auth) · 회원(users) · 가방(inventory) · 경매(auction) · 지갑(wallet) · 낚시터(world) |
| 구조   | presentation · application · domain · infrastructure 4계층                                |
| 백엔드 | Python 3.13 · FastAPI · Pydantic · Uvicorn                                                |
| DB     | PostgreSQL · SQLAlchemy(async) · asyncpg                                                  |
| 인증   | PyJWT · passlib(bcrypt) — 웹은 HttpOnly 쿠키, API는 Bearer 토큰                           |
| 화면   | Jinja2 서버 렌더링 + JS·CSS, 낚시터와 오프닝은 Phaser 4                                   |
| 실시간 | 경매 화면은 2초 간격 상태 확인, 낚시터는 WebSocket                                        |
| 배포   | AWS EC2 · Nginx                                                                           |
| 도구   | uv · Pillow · Docker(로컬 DB)                                                             |
| 협업   | Git, GitHub, Notion, Slack                                                                |

## 팀원과 역할 분담

<table>
  <tr>
    <td align="center"><a href="https://github.com/bsis09872-ux"><img src="docs/readme/team/journey.png" width="80" alt="배서인 프로필"><br><b>배서인</b></a><br>auction / leader</td>
    <td align="center"><a href="https://github.com/Cocode96"><img src="docs/readme/team/coco.png" width="80" alt="양석호 프로필"><br><b>양석호</b></a><br>auth · users · client</td>
    <td align="center"><a href="https://github.com/uogji-lee"><img src="docs/readme/team/surl.png" width="80" alt="이연지 프로필"><br><b>이연지</b></a><br>world · client</td>
    <td align="center"><a href="https://github.com/ilmae-322"><img src="docs/readme/team/ilmae.png" width="80" alt="김선규 프로필"><br><b>김선규</b></a><br>wallet</td>
    <td align="center"><a href="https://github.com/eeseuju"><img src="docs/readme/team/bongo.png" width="80" alt="이승주 프로필"><br><b>이승주</b></a><br>inventory</td>
  </tr>
</table>

| 이름   | 닉네임  | GitHub                                          | 주요 담당                                                | 구현                                                                                      |
| ------ | ------- | ----------------------------------------------- | -------------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| 배서인 | journey | [bsis09872-ux](https://github.com/bsis09872-ux) | 경매 ( 매물 · 입찰 관리 · 거래 ) · 개발 환경 관리 · 배포 | [auction](src/auction/README.md)                                                          |
| 양석호 | coco    | [Cocode96](https://github.com/Cocode96)         | 회원 · 인증 · 관리자 · 조립 · 검증 · 클라이언트 통합     | [auth](src/auth/README.md) · [users](src/users/README.md) · [world](src/client/README.md) |
| 이연지 | surl    | [uogji-lee](https://github.com/uogji-lee)       | 게임 컨셉 (낚시터) · 클라이언트 제작 · 시연 영상         | [world](src/client/README.md)                                                             |
| 김선규 | ilmae   | [ilmae-322](https://github.com/ilmae-322)       | 지갑 · 정산                                              | [wallet](src/wallet/README.md)                                                            |
| 이승주 | bongo   | [eeseuju](https://github.com/eeseuju)           | 아이템 · 인벤토리· 가방 및 경매 화면                     | [inventory](src/inventory/README.md)                                                      |

## 협업 과정

도메인별로 작업 브랜치를 나누고, 담당 변경을 Pull Request로 올려 리뷰를 거쳐 `main`에 합쳤습니다.  
브랜치 이름은 `feature/닉네임/작업명` 형태로 구분했습니다.

```text
담당 기능 구현 → 작업 브랜치에 커밋 → push → Pull Request → 리뷰 → main에 병합
```

- 여러 도메인이 만나는 곳(경매가 인벤토리·지갑·회원을 부르는 부분)은 소비하는 쪽이 계약을 정하고, 제공하는 쪽이 어댑터로 맞췄습니다.
- 도메인 사이의 import 규칙은 검증 스크립트(`scripts/verify-domain-boundaries.py`)로 확인합니다.

## 프로젝트 구조

기능별 도메인 내부에 presentation, application, domain, infrastructure의 4계층을 구성합니다.

```text
AX_game_BE_api/
├─ src/
│  ├─ auth/ users/ inventory/ auction/ wallet/   # 도메인 (각각 4계층)
│  ├─ game_server/                                # 게임 WebSocket, Redis 월드와 명령 전달
│  ├─ game_backend/                               # 내부 인증 API, 영구 접수와 보상 처리
│  ├─ world/                                      # 공용 월드 규칙과 분리 전 구현 보존
│  ├─ client/                                     # 낚시터 화면 조립
│  ├─ shared/                                     # 공통 예외, 로그, HTTP 미들웨어, 아이템 이미지
│  ├─ templates/                                  # Jinja2 화면
│  ├─ static/                                     # JS, CSS, 이미지, 폰트
│  ├─ main.py                                     # 업무 FastAPI와 영구 명령 처리기
│  ├─ game_main.py                                # 독립 게임 서버 진입점
│  └─ database.py                                 # DB 연결
├─ scripts/                                       # 검증·마이그레이션 스크립트
├─ docs/                                          # 기획, 요청 흐름, 기술, 실행, 검증과 화면
├─ compose.yaml                                   # 로컬 게임 서버 2개와 업무 API, 저장소
├─ .env.example                                   # 환경변수 예시
└─ pyproject.toml
```

현재 작업 브랜치의 실행 구성은 다음과 같습니다. 게임 서버는 업무 도메인을 직접 호출하지 않고 내부 HTTP로 인증과 지급을 요청합니다.

```mermaid
flowchart LR
    C["클라이언트: 웹 화면과 게임"] <-->|"WebSocket: 이동과 낚시"| G["게임 서버 A / B"]
    C <-->|"HTTP: 로그인과 가방, 경매, 지갑"| A["업무 FastAPI"]
    G <--> R[("Redis: 공유 월드와 전송 대기")]
    G <-->|"내부 HTTP: 인증, 접수, 결과 조회"| A
    A --> DB[("PostgreSQL: 계정, 인벤토리, 명령 결과")]
```

_※ [전체 문서 목록](docs/README.md)에서 문서를 찾을 수 있습니다. 폴더별 역할과 협업 규칙은 [프로젝트 구조 안내](docs/project-structure.md)를, 도메인별 설계와 구현 현황은 각 도메인의 README를 참고해주세요._
_※ 낚시 화면과 서버 연결은 [클라이언트 README](src/client/README.md), CORS와 요청 로그 설정은 [공통 미들웨어 문서](src/shared/core/README.md)를 확인합니다._

## 화면 미리보기

<p align="center">
  <img src="docs/readme/demo.gif" alt="Catch&amp;Bid 시연: 오프닝, 낚시터, 낚시, 가방, 경매 낙찰" width="80%">
</p>

<p align="center">
  <sub>오프닝 → 낚시터 → 낚시 → 가방 → 경매 낙찰 순서입니다. <a href="docs/readme/demo.mp4">고화질 영상 보기</a></sub>
</p>

## 실행 방법

이 브랜치는 기존 프로젝트를 확장한 게임 서버 분리 구현입니다. `feature/coco/game-backend-separation`에만 유지하며 main PR이나 병합을 하지 않습니다. [분리 문서 목록](docs/game-backend-separation/README.md), [인증과 지급 흐름](docs/game-backend-separation/flows/README.md), [상세 실행 안내](docs/game-backend-separation/operations/local-run.md), [실제 검증 기록](docs/game-backend-separation/verification/results.md)을 함께 확인합니다.

Docker Desktop과 uv를 준비하고 저장소 루트에서 실행합니다. 업무 FastAPI, 게임 서버 두 개, Redis, PostgreSQL과 NGINX를 함께 실행합니다.

```powershell
uv run --frozen python scripts/new-local-game-env.py
docker compose --env-file .private/game-local.env up --build --detach --wait
docker compose --env-file .private/game-local.env exec -T backend /app/.venv/bin/python -m inventory.infrastructure.seed --catalog-only
```

설정 파일은 한 번만 생성하고 보존합니다. 생성기는 기존 파일을 덮어쓰지 않습니다. 시드는 기본 카탈로그만 준비하며 사용자 아이템을 임의 지급하지 않습니다.

| 주소 | 내용 |
| --- | --- |
| `http://127.0.0.1:18080/register` | 회원가입 |
| `http://127.0.0.1:18080/login` | 로그인 |
| `http://127.0.0.1:18080/v1/play` | 게임 WebSocket에 연결하는 낚시 화면 |
| `http://127.0.0.1:18080/inventory` | 내 가방 |
| `http://127.0.0.1:18080/auctions` | 기존 경매 화면 |
| `http://127.0.0.1:18080/docs` | 공개 API 문서 |

종료할 때는 `docker compose --env-file .private/game-local.env down`을 사용합니다. DB와 Redis, 업로드 이미지 볼륨은 보존됩니다. Python 프로세스로 직접 실행하는 방법과 비밀 설정, 업데이트 및 데이터 복구 조건은 [로컬 실행과 데이터 복구](docs/game-backend-separation/operations/local-run.md)에 설명합니다. 운영 배포는 수행하지 않았습니다.
