# BE-02 DB 스키마·migration 리뷰 초안

Refs #7. 사용자 요청으로 BE-01 합의 전 진행 가능한 구현을 별도 브랜치에 작성했다.
BE-01 #38을 포함한 검토용 초안이며 선행 계약 합의·독립 승인·HW/REC 연결 완료를 뜻하지 않는다.

## 실행과 변경 관리

PostgreSQL 17, SQLAlchemy Core 연결, Psycopg 3, Alembic을 사용한다.
기존 Compose/CI의 PostgreSQL 17 및 `postgresql+psycopg` URL에 맞췄다.
별도 ORM 모델 계층은 만들지 않았다. 스키마 원본은 `migrations/versions/0001_core.py`와 후속 Alembic revision이다.
`0002_conditional_evidence`는 REC-01의 conditional 지원 근거를 그대로 저장하도록 CHECK를 확장한다. 기존 revision은 수정하지 않았다.
conditional 행이 남아 있는 상태의 역방향 변경은 검증 실패로 차단하며, 근거를 삭제하거나 unknown으로 바꿔 rollback하지 않는다.
`0003_candidate_json_types`는 context_length/batch_size가 JSON number인지 CHECK로 검사하며 기존 trigger의 양의 정수 검사도 유지한다.
기존에 저장된 숫자 문자열이 있으면 migration은 실패하고 원본 이력/이전 head를 보존한다. 자동 형변환·삭제는 하지 않으며 별도 검토된 복구가 필요하다.
공유된 migration은 수정하지 않고 새 revision으로 변경한다. 자동 생성은 사용하지 않는다.
`database.py`는 연결만 만들며 import 시 접속하거나 테이블을 생성하지 않는다.

Python 3.13 이상, backend에서:

```sh
python -m pip install -e '.[test]'
# DATABASE_URL은 환경변수로 설정한다. 실제 비밀번호를 문서/커밋에 넣지 않는다.
python -m alembic upgrade head
python -m alembic current
python -m pytest tests -q
```

PowerShell 설정 예: `$env:DATABASE_URL='postgresql+psycopg://<user>:<password>@127.0.0.1:5432/compass_test'`.
DB 테스트는 이름이 `_test`로 끝나거나 `test_`로 시작하는 DB만 허용한다.
매 실행에서 무작위 전용 schema를 만들고 그 schema만 정리하며 기존 public schema를 초기화하지 않는다.
DATABASE_URL이 없으면 DB 테스트가 명시적으로 skip된다. 계약 job은 `-m 'not database'`,
기존 migration job은 PostgreSQL 서비스에서 전체 테스트를 실행한다. 기존 migration job 검사를 완화하지 않았다.

**`downgrade base`는 테이블·이력을 삭제한다.** 데이터가 없는 임시 DB에서만 왕복 검증한다.
실제 사용 DB는 백업 복구를 먼저 검증하고 새 forward migration으로 수정한다.
정책·키 관리·제품 API가 미완료이므로 이 초안을 운영 DB에 적용하거나 인계 완료로 표시하지 않는다.

## 관계

```mermaid
erDiagram
    users ||--o{ hosts : owns
    hosts ||--o{ runners : binds
    runners ||--o{ credentials : authenticates
    hosts ||--o{ diagnostics : requests
    diagnostics ||--o| capability_reports : produces
    users ||--o{ hardware_snapshots : reports_manually
    capability_reports ||--o{ recommendations : freezes
    hardware_snapshots ||--o{ recommendations : previews
    models ||--o{ model_revisions : versions
    licenses ||--o{ model_revisions : describes
    model_revisions ||--o{ support_evidence : supports
    model_revisions ||--o{ candidates : references
    datasets ||--o{ dataset_revisions : versions
    dataset_revisions |o--o{ recommendations : training_input
    recommendations ||--o{ candidates : proposes
    candidates ||--o{ installation_plans : configures
    installation_plans ||--o{ consents : authorizes
    consents ||--o{ jobs : gates
    dataset_revisions |o--o{ jobs : freezes
    jobs ||--o{ leases : assigns
    runners ||--o{ leases : claims
    jobs ||--o{ job_events : orders
    jobs ||--o| job_results : completes
    job_results ||--o{ artifacts : references
    jobs ||--o{ job_logs : records
    users ||--o{ audit_events : audits
```

idempotency_records는 검증된 principal 종류/ID·method·path·key의 복합 기본키를 가진다.
사용자 인증의 외부 ID 표현은 미합의이므로 users는 내부 ID와 생성/비활성화 시각만 가진다.

## DB가 보장하는 범위

| 대상 | 제약 |
| --- | --- |
| metadata | model/dataset revision·license·source·checksum은 NOT NULL. revision은 40/64자리 hex. dataset format/split 제한 |
| 소유권 연결 | host+owner, report+host+owner, snapshot+owner, plan+version+digest+owner, consent+plan+owner의 복합 FK 및 job/plan trigger로 혼합 참조 거부 |
| 재현성 | report·수동 snapshot·추천·후보·계획·결과/이벤트/감사는 수정·삭제 금지. catalog revision은 active만 변경 가능. 과거 FK 유지 |
| 학습 데이터 | manifest metadata만 컬럼으로 저장. ready 학습 추천은 dataset FK 필수. job은 추천과 같은 ID/revision. private dataset은 소유자만 사용 |
| 설정 | candidate의 model/revision/workload 일치 검사. plan/job은 candidate의 정확한 configuration에 연결. 생성 후 변경 금지 |
| 동의 | exact plan/version/digest/owner FK, plan 이하의 유효기간, active에서 일방향 상태 전이. 철회 시 미종료 job에 cancel_requested 설정 |
| 신규 실행 | 무효한 동의/계획, 비활성 user, 비활성 model/dataset이면 job 생성 거부. lease에서도 동의/계획/runner/user 재검사 |
| 상태/결과 | queued→running/cancelled/timed_out, running→terminal만 허용. terminal 복귀 금지. 최종 결과·lease 해제를 같은 transaction의 commit 시 요구 |
| 이벤트 | job 행 lock으로 sequence 직렬화. 중복·역순·현재 상태 불일치 거부. job/event는 같은 transaction에서 갱신 |
| lease/retry | job당 미해제 lease 1개. 만료 lease 자동 재사용 금지. retry는 원본 terminal+stopped_at 필수, snapshot 유지, 동시 미종료 retry 1개 |
| credential | 고엔트로피 secret의 hash·만료·소비/폐기 시각 저장. 소비/폐기 되돌림 금지 |
| idempotency | 복합키로 동시 예약 배제. 업무 변경·HTTP status·response ciphertext를 같은 transaction에 저장하고 실패 시 함께 rollback 가능 |

소유자 인증·목록 filter·HTTP 오류 변환은 후속 API가 구현한다. DB는 요청 principal을 인증하지 않는다.
RLS는 도입하지 않았으며 API용 DB 자격 증명을 최종 사용자에게 배포하지 않는다.
DB owner/superuser의 DDL 권한까지 방어하는 기능은 아니다.

## JSON·비밀값·감사

HW 보고서·수동 입력·decision snapshot·configuration은 JSONB로 보존한다.
DB의 주요 타입/binding 검사는 전체 OpenAPI/HW schema 검증을 대체하지 않는다.
저장 전에 `validation.validate_payload`로 검증하고 로그/decision snapshot의 비밀값을 제거해야 한다.
임의 JSON/로그에 비밀값이 없다는 것을 컬럼명 검사만으로 보장했다고 주장하지 않는다.
raw training rows·gated token·절대 artifact 경로·평문 secret/token 전용 컬럼은 없다.
job_logs.redacted_message는 **후속 구현이 제거를 완료한 값만 기록**하는 경계이며 제거기 자체는 미구현이다.

idempotency 응답은 ciphertext/key version 컬럼만 준비했다. 암호화·키 공급·복호화/replay는 미구현이다.
경쟁 테스트의 ciphertext는 합성 fixture이며 암호화 동작의 증거가 아니다.
서명·enrollment 발급·credential 검증·lease scheduler·실제 프로세스 중지는 BE-04/05 및 HW/인프라 협업 범위다.
plan digest는 `contract.plan_digest`로 서버가 계산한다. DB는 형식·참조·변경 불가 규칙을 검사한다.

## 삭제·보존 정책 초안

user는 내부 ID를 남기고 비활성화하며 복구를 허용하지 않는 tombstone 방식이다.
같은 transaction에서 runner/credential을 폐기하고 active consent를 철회하며 미종료 job에 중지를 요청한다.
runner 폐기는 lease도 해제한다. 실제 장비 중지나 개인정보 완전 삭제가 완료된 것으로 취급하지 않는다.
FK/이력 보호로 일반 물리 삭제가 과거 실행 참조를 깨뜨리지 못하게 한다.

**보존 일수·개인정보 삭제·비식별화 범위는 미합의**이며 장기 보관 정책을 확정한 것이 아니다.
사용자 삭제 API 전에 host 이름/HW 보고서/로그의 삭제 범위, 작업 중지 확인, 감사 정책을
recommendation/인프라와 합의하고 보수용 purge/익명화 migration과 검증을 추가한다.
TTL은 각 행의 expires_at을 사용하며 미합의 시간값을 DB 상수로 고정하지 않는다.

## 조회와 검증

- 사용자 작업 이력: `(owner_id, created_at DESC, id)`.
- 최신 host 보고서: `(host_id, received_at DESC, id)`.
- active model catalog: `WHERE active` 부분 index `(model_id, revision)`.
- lease/idempotency 만료, host 대기 job에도 부분 index/만료 index를 둔다.

`tests/test_database.py`는 실제 PostgreSQL에서 제약·migration 왕복·두 연결 경쟁·실행 계획을 검증한다.
실행 계획은 각 5,000행의 합성 데이터와 기본 planner로 확인하며 scan을 강제하지 않는다.
명령/revision/출력은 BE02_VERIFICATION.md에 기록한다. 제품 성능 측정 결과는 아니다.

## 남은 합의·연결

- BE-01: frontend/인프라 계약 리뷰. 선행 Issue가 완료된 것으로 취급하지 않는다.
- HW-01: PR #35 수정 후 공통 schema 연결, 보고 시각/재전송/서명 경계.
- REC-01/07: catalog/algorithm revision 형식, 학습 설정·metadata, decision snapshot 필드.
- recommendation/인프라: DB 타입·삭제/보존·키 관리·CI 적용 독립 리뷰.
- HTTP·실DB·runner·실제 장비 연결은 후속 Issue. 업무 API는 계속 401/501 계약 stub이다.

합의 후 새 migration으로 변경을 반영한다. 확인 전에 #6/#7을 닫거나 PR을 병합하지 않는다.
참고: [Alembic migration 환경](https://alembic.sqlalchemy.org/en/latest/tutorial.html),
[SQLAlchemy PostgreSQL](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html).
