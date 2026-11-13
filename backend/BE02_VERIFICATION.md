# BE-02 검증 증적

Refs #7. 팀 계약 합의·HW/REC 실연동·제품 인증/실행 완료 증거와 구분한다.

- 코드 revision: `ba21ea3a9e9a113750fd0471078941572b1f30ae` (이후 증적 문서만 추가).
- 실행 시각(UTC): `2026-11-08T11:42:59.097261+00:00`.
- Python: `3.14.5 (tags/v3.14.5:5607950, May 10 2026, 10:43:50) [MSC v.1944 64 bit (AMD64)]`.
- DB: PostgreSQL 17.11 on x86_64-windows, compiled by msvc-19.44.35229, 64-bit.
- 전용 임시 DB: 127.0.0.1:55437 / compass_be02_test. 기존 개발 DB/볼륨은 사용하지 않았다.
- Docker 엔진 연결 실패 후 PostgreSQL 공식 사이트가 안내한 EDB 휴대용 바이너리를 사용했다.
- 한글 경로에서 initdb UTF8 오류가 발생하여 별도 영문 테스트 폴더에서 실행했다. 시스템 서비스/PATH는 변경하지 않았다.
- 생성한 업무 테이블: 25개. full pytest: 계약 217개 + 실제 DB 54개 = 271개, skip 0.
- 아래 출력은 실행 원문이며 개인 로컬 경로만 `<workspace>`로 치환했다.

## 패키지

- SQLAlchemy: 2.0.57
- alembic: 1.20.1
- psycopg: 3.3.8
- pytest: 9.2.0
- fastapi: 0.162.2
- pydantic: 2.14.3

## 실행 명령·결과

실행 위치: 저장소 backend. DATABASE_URL은 위 임시 DB의 테스트 전용 자격 증명을 환경변수로 전달했다.
처음 downgrade는 검토 중 스키마를 비운 뒤 최종 migration을 처음부터 검증하기 위한 것으로 임시 DB에만 실행했다.

### `python app.py`

종료 코드: 0

```text
(출력 없음)
```

### `python -m alembic downgrade base`

종료 코드: 0

```text
(출력 없음)
```

### `python -m alembic upgrade head`

종료 코드: 0

```text
(출력 없음)
```

### `python -m alembic downgrade base`

종료 코드: 0

```text
(출력 없음)
```

### `python -m alembic upgrade head`

종료 코드: 0

```text
(출력 없음)
```

### `python -m alembic current`

종료 코드: 0

```text
0001_core (head)
```

### `python -m pytest tests -q --junitxml=test-results/backend.xml`

종료 코드: 0

```text
........................................................................ [ 26%]
........................................................................ [ 53%]
........................................................................ [ 79%]
.......................................................                  [100%]
============================== warnings summary ===============================
..\..\be02-venv\Lib\site-packages\fastapi\testclient.py:1
  <workspace>\be02-venv\Lib\site-packages\fastapi\testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient as TestClient  # noqa

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
271 passed, 1 warning in 13.84s
```

### `python -m pytest tests/test_database.py::test_representative_query_plans -q -s`

종료 코드: 0

```text
owner_history
Limit  (cost=0.28..9.21 rows=50 width=27) (actual time=0.014..0.030 rows=50 loops=1)
  Buffers: shared hit=6
  ->  Index Scan using ix_jobs_owner_created on jobs  (cost=0.28..893.96 rows=5003 width=27) (actual time=0.012..0.025 rows=50 loops=1)
        Index Cond: ((owner_id)::text = 'alice'::text)
        Buffers: shared hit=6
Planning:
  Buffers: shared hit=51
Planning Time: 4.010 ms
Execution Time: 0.051 ms

latest_report
Limit  (cost=0.28..0.38 rows=1 width=19) (actual time=0.106..0.106 rows=1 loops=1)
  Buffers: shared hit=3
  ->  Index Only Scan using ix_reports_host_received on capability_reports  (cost=0.28..491.55 rows=5001 width=19) (actual time=0.104..0.105 rows=1 loops=1)
        Index Cond: (host_id = 'host1'::text)
        Heap Fetches: 1
        Buffers: shared hit=3
Planning:
  Buffers: shared hit=43
Planning Time: 3.474 ms
Execution Time: 0.122 ms

active_catalog
Limit  (cost=0.27..28.59 rows=50 width=51) (actual time=0.130..0.153 rows=50 loops=1)
  Buffers: shared hit=16
  ->  Index Only Scan using ix_models_active on model_revisions  (cost=0.27..284.06 rows=501 width=51) (actual time=0.127..0.148 rows=50 loops=1)
        Heap Fetches: 50
        Buffers: shared hit=16
Planning:
  Buffers: shared hit=29
Planning Time: 4.900 ms
Execution Time: 0.173 ms
.
1 passed in 3.72s
```

## 검증 범위와 한계

- 제약 실패 경로: 누락 metadata, 타인 FK/소유권, immutable 수정/삭제, 잘못된 설정/작업 전이, 동의 초과 만료/재활성화, credential 소비 되돌림, 잘못된 runner-host 연결을 실제 DB가 거부했다.
- 두 독립 연결에서 같은 job lease를 경쟁하면 1개만 commit된다. 같은 idempotency key 경쟁에서도 업무 job/response 기록은 1개만 commit된다. 잘못된 업무 저장은 key도 rollback한다.
- terminal 결과 누락 시 deferred constraint가 실패하며 결과+상태를 함께 저장하면 통과한다. 순서 위반 event는 거부한다.
- 학습 추천과 작업은 동일 dataset ID/revision을 유지한다. 다른 dataset으로 바꾼 job은 거부한다.
- query plan의 각 5,000행은 합성 데이터다. 기본 planner에서 3개 index 사용을 관측했으나 제품 처리량/지연 보장이나 실제 장비 측정으로 해석하지 않는다.
- Starlette/httpx 경고 1건은 기존 TestClient deprecation이다.
- DB 통합 테스트의 최소 report/plan/암호문 fixture는 SQL 관계 검사 전용이다. 전체 HW schema/계획 검증·암호화의 증거가 아니다. 전체 schema/예제 검사는 기존 계약 테스트가 별도 수행한다.
- HTTP persistence·로그 제거·키 관리/암호화·인증·실제 중지/재시도·보존/삭제 정책 확정은 미완료. 외부 리뷰/연결 전 BE-01/02를 닫지 않는다.
