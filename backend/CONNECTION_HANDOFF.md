# 백엔드 연결 인계

## 2026-11-18 현재 기준

#89 `2c1ae37` 및 백엔드 후속 수정 기준이다. 최신 기능·명령은 README.md, 완료 조건은 COMPLETION_AUDIT_20261118.md, 실제 검사와 한계는 FINAL_REVIEW_20261118.md를 따른다.

프론트는 상대 경로 `/api/v1`을 사용한다. 로컬 소유자 인증 `GET /me` → host → runner 설치/등록 → 진단 → capabilities → 추천 → 계획/digest 동의 → jobs → logs/result 순서다. 이번 검토는 백엔드 API·실DB이며 web 프록시·Agent 전체 여정과 구분한다. 통합 브랜치의 새 기능이 develop에 모두 반영됐다고 표시하지 않는다.

runtime의 observed/planned 계약, REC-04 정책·metadata 검증, 보존/purge 운영 합의는 남아 있다. 아래 stub·미구현 설명은 이전 revision의 이력이며 현재 전체 API 상태로 해석하지 않는다.

## 이전 revision의 연결 기록

Refs #7. 백엔드 소유 범위의 연결 조건이다. web·Dockerfile/이미지·Compose·통합 실행 환경은 각 담당자가 구현한다.
현재 프로젝트의 web→api→DB 업무 데이터 저장·조회·재기동 검증이 완료되었다는 증거가 아니다.

## 백엔드가 제공하는 것

- 진입점: backend에서 `python -m uvicorn app:app --host 0.0.0.0 --port 8000`.
- 설정: `DATABASE_URL=postgresql+psycopg://<user>:<password>@<db-host>:5432/<database>`.
- schema 적용: 같은 backend 코드에서 `python -m alembic upgrade head`. 서버가 자동으로 migration하거나 초기화하지 않는다.
- 생존 확인: `GET /health` → 200, DB 사용 가능 여부와 별개.
- DB 준비 확인: `GET /health/ready` → 실제 연결과 현재 코드의 모든 migration head가 일치하면 200 `{"status":"ready"}`.
- 미설정·잘못된 driver·DB 연결 실패·migration 미적용/불일치 → 503 `{"status":"not_ready"}`. 접속/statement timeout을 제한하고 연결 문자열·SQL/예외 원문을 응답하지 않는다.
- 준비 확인은 읽기 전용이다. 실제 업무 API의 인증·저장/조회·모델 실행 완료를 뜻하지 않는다.

## 실행 파일과 경로

현재 flat-module 구조는 backend를 작업 디렉터리로 사용한다.
실행 코드 외에도 `alembic.ini`, `migrations/`, `examples/`, `vendor/hw01/`이 같은 backend 루트에 필요하다.
컨테이너 이미지에 Python 모듈만 설치하면 계약 예제/HW schema/migration을 찾지 못할 수 있으므로 전체 실행 자산을 함께 제공해야 한다.
API 포트는 8000이다. 프록시 경로·브라우저 인증·배포 origin 정책은 FE/인프라와 합의 전이다.

## 현재 구현 경계

기본 인증은 미연결 상태다. 토큰 누락 401, 제공 시에도 검증되지 않은 신원이므로 501을 반환한다.
enrollment 역시 501이다. 프론트가 임의 Bearer 문자열을 넣어 성공한 것처럼 연결하면 안 된다.
API의 저장/조회는 BE-03/04/05의 기능 구현과 인증 계약 합의에 맞춰 진행한다.
전체 사용자 흐름 통합은 인프라·프론트와 연결한 뒤 별도 검증한다.

## 인계 후 필요한 통합 검증

인프라 담당은 실제 web/api/db 서비스와 volume을 구성하고, backend의 위 실행/준비 확인 조건을 연결한다.
업무 API가 구현되면 프론트와 함께 API를 통한 데이터 생성→조회→Compose down(볼륨 유지)→up→동일 데이터 조회를 검증한다.
그 전에 DB에 SQL로 넣은 값만 확인하거나 임시 테스트 웹/가짜 API를 통과시킨 결과를 제품 E2E 성공으로 기록하지 않는다.
개발자 DB의 `downgrade base`·`down -v`·volume 삭제로 검증하지 않는다.

## 이번 로컬 실행 제약

2026-11-08 KST, Docker Desktop 엔진은 API 500을 반환했다.
권한을 달리한 재확인에서도 동일했으며 Windows의 `wsl --status` 원문은 다음과 같다.

```text
가상화가 활성화되지 않은 이 컴퓨터에서는 WSL2를 시작할 수 없습니다.
```

Windows 구성/펌웨어 변경·재부팅·Docker 구성 변경은 이번 백엔드 작업에서 수행하지 않았다.
이 PC에서 Docker 컨테이너를 검증했다고 주장하지 않는다. 백엔드의 실제 DB 검증은 기존 PostgreSQL 증적과 새 GitHub backend CI 결과를 구분해 기록한다.
## BE-03 추가 인계

BE-03 branch의 카탈로그 8개 동작은 실제 저장/조회 구현과 HTTP→PostgreSQL 테스트가 있다.
기본 인증 검증기가 여전히 401/501로 거부하므로 실제 로그인/업무 E2E 준비 완료를 뜻하지 않는다.
신뢰된 principal/권한 공급, CATALOG_ACTIVE_KEY_VERSION/CATALOG_DATA_KEYS 운영 배포와 보존 정책 검토가 필요하다.
구현/환경 계약은 CATALOG.md, 실제 성공·실패 증적은 BE03_VERIFICATION.md를 참조한다.

BE-05 브랜치에서는 진단/capability/설치 계획/동의 12개 동작의 HTTP→DB 구현을 추가했다.
현재 신원은 테스트에서만 주입하며 실제 agent 접속·메시지 서명·HW-03 설치·job 실행은 미연결이다.
CAPABILITIES.md의 잠금/plan version/digest/취소 경계를 BE-04 및 HW/frontend 담당에게 인계한다.
