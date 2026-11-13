# BE-05 검증 기록

날짜: 2026-11-10 (KST). Refs #10, Draft PR #42.
소스 revision: `4c57a9fe54de2f1814934766a37297722d5e4084`.
최신 develop `0e9f9e1`에서 분기해 BE-03 `e36a544` 선행 구현을 포함했다.
기존 migration 0001~0004, HW-01 vendor, 팀원의 frontend/HW/추천/CI 실행 환경은 변경하지 않았다.

## 로컬 검사

Windows / Python 3.14.5, backend 디렉터리:

```text
python app.py
python -m pytest -m 'not database' -q
270 passed, 104 deselected, 1 warning in 7.21s
git diff --check
exit 0
```

DB 미실행을 성공으로 계산하지 않았다. 로컬 PostgreSQL/Docker/물리 장비/제품 인증·설치 실행은 실행하지 않았다.
경고는 기존 Starlette/httpx TestClient deprecation 1개다.

## 실제 PostgreSQL

기존 backend-test Workflow의 PostgreSQL 17 일회용 test DB에서 수행한다.
모듈별 UUID schema를 만들어 migration/seed/HTTP 테스트 후 자기 schema만 제거한다. 운영 데이터/개발자 schema를 초기화하지 않는다.

```text
python -m pip install -e '.[test]'
python -m alembic upgrade head
python -m alembic downgrade base
python -m alembic upgrade head
python -m pytest tests --junitxml=test-results/backend.xml
```

소스 4c57a9f의 실제 결과:

```text
DB: 374 passed, 1 warning in 15.93s
Contract: 270 passed, 104 deselected, 1 warning in 7.13s
```

[실제 PostgreSQL 전체 job](https://github.com/eouya2/local-llm-compass/actions/runs/42824746555/job/129859020508),
[계약 job](https://github.com/eouya2/local-llm-compass/actions/runs/42824746597/job/129859019875).
270 비DB + 104 실제 DB이며 DB job의 skip은 없다. migration CLI 왕복도 통과했다.
이 문서를 추가한 후속 head의 Checks는 PR 본문에서 별도로 확인한다. source가 다른 실행 시간을 혼용하지 않는다.

## 실패 검출·수정

최초 소스 `593a89ea3665b98a9da0b8efdf8a608748c31b54`:

```text
FAILED tests/test_capabilities_database.py::test_report_age_rejects_without_state_or_idempotency_reservation[601] - AssertionError: assert 400 == 409
1 failed, 367 passed, 1 warning in 14.82s
```

[실패 job](https://github.com/eouya2/local-llm-compass/actions/runs/42823356165/job/129854216662).
created_at만 과거로 옮겨 증거 recorded_at/observed_at이 보고서보다 미래가 된 합성 fixture가 HW 의미 검증에서 먼저 400으로 거부됐다.
998728e에서 합성 timestamp들을 일관되게 맞추고 `validate_payload('ReportUpload', value)` 정상 control을 추가했다.
검증/expected409/Workflow를 약화하지 않았고 실제 age gate까지 도달하도록 고쳤다.
수정 후 [실제 DB job](https://github.com/eouya2/local-llm-compass/actions/runs/42823640345/job/129855167164)은
`368 passed, 1 warning in 19.62s`였다. 이후 경합·scope·정수 범위 검사를 추가했다.

## 검증한 동작과 한계

- BE-05 추가 비DB 12개/실제 DB 22개. 기존 카탈로그/DB/계약 회귀도 함께 실행한다.
- HW schema/format/의미·example/ID 한계·시각 거부, report 저장과 diagnostic succeeded 원자성, 취소/실패 뒤 늦은 보고서 거부.
- 타인404/다른 host agent403/worker403, DB 활성 runner binding, runner별 key 분리와 폐기 후 replay 거부.
- plan digest/후보 설정/증가 version/30분 제안 만료, 잘못된 hash/version/이전 계획/타인 동의 거부, 원본 계획 보존.
- 동의·철회 감사 이벤트, 반복 철회 중복 방지, 미배정 queued 취소+결과, running/leased 작업의 취소 요청과 중지 미확인 구분.
- 두 연결을 사용한 취소 commit→보고서 재검사, 계획 lock→대기한 동의의 최신 version 재검사.
- 암호화 key 누락503의 원문 비노출·작업 rollback, 기존 catalog replay scope 호환성, 모든 비공개 경로 기본401/501 회귀.

FastAPI dependency override는 테스트 파일 안에만 있다. 실제 credential 검증/서명 성공 증거가 아니다.
tests/fixtures/synthetic-capability.json은 HW-02 266f048의 apple-m5-max-macos.json 합성 Fastfetch 출력을 normalize한 test-only wrapper다.
테스트가 ID와 시각을 합성해도 제품/실제 장비 보고서로 seed하지 않는다. 원본 collector 구현은 변경하지 않았다.
추천 후보는 DB test fixture이며 REC 알고리즘의 실제 추천 출력과 구분한다.

실제 인증·메시지 서명 정책/키 운영·TTL·보존 합의, HW-03/프론트 연결, 실행 요청/실행기 중지와 감사(BE-04),
독립 리뷰와 선행 PR 통합은 남아 있다. #10을 닫거나 PR을 병합할 근거로 쓰지 않는다.

## 하드웨어 소비자 재검토 및 중지 확인 경계 수정

2026-11-10 KST, `fdeac26` 위에 적용한 수정이다. 위의 작성자 Windows/PG17 검증과 아래의 macOS/PG16.2 검증은 서로 다른 실행이며 혼용하지 않는다.

- 기존 구현에서 queued 작업의 lease 발급 → runner 폐기(lease 해제, 중지 ACK 없음) → 동의 철회 또는 새 계획 supersede 순서를 재현했다.
- 두 경로 모두 `cancelled`와 `stopped_at`을 잘못 기록하여 회귀 테스트가 각각 실패했다. 해제된 lease를 미배정 상태로 오인한 것이 원인이다.
- 즉시 취소는 **lease 이력이 전혀 없는** queued 작업에만 적용하도록 수정했다. 과거 lease가 있으면 `cancel_requested=true`, `stopped_at=NULL`, 기존 nonterminal 상태를 보존하고 결과 행을 만들지 않는다. 실제 중지 확인·정리는 BE-04/HW 후속 경로의 책임이다.
- `test_released_lease_without_stop_ack_does_not_assert_cleanup`는 실제 runner 폐기 DB trigger를 거쳐 철회·supersede 두 진입점을 검사한다.

수정 후 backend 전체 검사:

```sh
PYTHONPATH=. PYTHONUTF8=1 python -m pytest tests -q
```

일회용 test DB의 `DATABASE_URL`을 설정한 결과는 **376 passed, 1 warning in 7.66s**다. DB 테스트를 skip하지 않았으며 기존 TestClient deprecation 경고 1개는 유지된다. 수정 전 같은 전체 범위는 374 passed였고, 새 회귀 2개는 수정 전 실패·수정 후 통과했다.

### 실제 HTTP·DB smoke

macOS M5 Max, Python 3.13.13, 일회용 PostgreSQL 16.2와 localhost Uvicorn 서버에서 실행했다.

- 현재 HW-02 `266f048` CLI로 새 보고서를 수집했다: exit 0, 수집 오류 0개.
- 진단 생성 → running 이벤트 → 실제 보고서 업로드(201) → 조회/동일 요청 replay까지 원본 report 객체가 그대로 유지되고 진단이 succeeded로 전환됐다.
- 다른 host의 agent 조회는 403, 다른 소유자의 보고서 조회는 404, 잘못된 plan version 동의는 409였다.
- runner 폐기로 해제된 lease 이력에 철회·supersede를 각각 적용했다. 두 경로 모두 `status=queued`, `cancel_requested=true`, `stopped_at=null`, 결과 행 0개를 확인했다.

서버의 identity는 **검증용 Principal override**다. host/runner·추천 후보·작업·lease는 합성 DB 데이터이고 하드웨어 report만 이번 로컬 실측이다. 제품 로그인/등록·서명, 실제 worker 중지 ACK, 설치·모델/GPU 실행, Spark·WSL 재실측을 검증한 것이 아니다. 검증 서버·DB와 임시 스크립트는 종료·제거하며 제품 인증 경로는 계속 fail-closed다.
