# 프로젝트 문서

게임의 소개와 빠른 실행은 [프로젝트 README](../README.md), 폴더 역할과 공통 협업 규칙은 [프로젝트 구조 안내](project-structure.md)에서 확인한다. 게임 서버와 업무 FastAPI의 분리 설계와 실행 기록은 별도 문서 묶음으로 관리한다.

| 위치 | 담고 있는 내용 |
| --- | --- |
| [project-structure.md](project-structure.md) | 기존 도메인 구조, 의존성 원칙, 공통 화면과 관리자 기능의 연결 |
| [game-backend-separation/](game-backend-separation/README.md) | 분리 기획, 요청 흐름, 기술 명세, 로컬 실행과 실제 검증 결과 |
| [screenshots/](screenshots/) | 로그인, 관리자, 페이지 전환, 게임 클라이언트와 서버 분리 검증 화면 |
| [readme/](readme/) | 프로젝트 README의 배너, 시연 영상과 팀 이미지 |

## 게임 서버 분리 문서 바로가기

- [기획과 구현 범위](game-backend-separation/planning/product-spec.md)
- [인증, 인벤토리 지급과 장애 복구 흐름](game-backend-separation/flows/README.md)
- [책임 경계와 패킷 계약](game-backend-separation/architecture/technical-spec.md)
- [로컬 실행과 데이터 복구](game-backend-separation/operations/local-run.md)
- [검증 기준과 실제 결과](game-backend-separation/verification/results.md)

도메인 내부의 설계와 변경 사항은 각 `src` 도메인의 README를 기준으로 한다. 도메인 문서 위치는 [프로젝트 구조 안내의 바로가기](project-structure.md#도메인-바로가기)에 모아 두었다.
