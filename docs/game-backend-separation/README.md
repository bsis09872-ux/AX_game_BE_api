# 게임 서버와 FastAPI 분리 문서

게임 WebSocket 서버는 이동, 월드 공유와 낚시 판정을 맡고, 업무 FastAPI는 인증과 명령의 영구 접수, 인벤토리 트랜잭션을 맡는다. 여러 게임 서버가 Redis의 월드를 공유하며, 처리 결과는 게임 서버가 FastAPI에서 조회해 WebSocket으로 전달한다.

이 확장 작업은 `feature/coco/game-backend-separation`에서 관리한다. 로컬 실행과 검증 결과가 기록되어 있으며, 운영 배포와 미검증 범위는 [검증 결과](verification/results.md)에 구분한다.

[전체 문서 목록](../README.md) / [프로젝트 README](../../README.md)

## 읽는 순서

1. [기획 명세](planning/product-spec.md)에서 분리 목적, 확정한 방향과 이번 구현 범위를 확인한다.
2. [요청과 복구 흐름](flows/README.md)에서 인증, 인벤토리 지급과 장애 복구의 순서를 따라간다.
3. [기술 명세](architecture/technical-spec.md)에서 책임 경계, WebSocket 패킷과 내부 API, 트랜잭션 계약을 확인한다.
4. [로컬 실행과 데이터 복구](operations/local-run.md)에 따라 환경을 준비하고 설정과 버전 전환 조건을 확인한다.
5. [검증 기준과 실제 결과](verification/results.md)에서 수행한 검사와 아직 확인하지 않은 범위를 구분한다.

## 폴더별 역할

| 폴더 | 문서의 기준 |
| --- | --- |
| [planning/](planning/product-spec.md) | 무엇을 분리하고 어떤 사용자 동작을 유지하는지 |
| [flows/](flows/README.md) | 요청과 결과가 각 서버를 어떤 순서로 통과하는지 |
| [architecture/](architecture/technical-spec.md) | 각 구성 요소의 책임과 데이터, 패킷, 처리 계약 |
| [operations/](operations/local-run.md) | 로컬 실행 명령, 환경 설정, 데이터 보존과 버전 복구 |
| [verification/](verification/results.md) | 검수 기준, 실제 실행 결과, 화면 증거와 남은 검증 범위 |

검증 화면은 [screenshots/game-backend-separation/](../screenshots/game-backend-separation/)에 보관한다. 실행 방법은 `operations`, 검증 결과는 `verification`에서 관리하여 설계 설명과 실행 기록을 구분한다.
