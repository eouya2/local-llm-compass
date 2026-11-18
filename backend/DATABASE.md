# BE-02 DB 스키마·migration 리뷰 초안

2026-11-18 현재 구현·실제 검사 기준은 README.md와 FINAL_REVIEW_20261118.md다. 아래 stub/미구현 설명과 초기 수치는 당시 revision의 이력이다. 현재 #89 후속에서 실제 API·DB를 검사했지만 보존 일수·purge/익명화 운영 정책은 여전히 미합의이며, tombstone을 완전 삭제로 취급하지 않는다. 완료 조건은 COMPLETION_AUDIT_20261118.md를 따른다.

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
`0004_runner_lease_gate`는 lease 신규 배정과 runner 폐기를 같은 runner 행 lock으로 직렬화한다.
폐기가 먼저면 배정은 대기 후 거부되고, 배정이 먼저 commit되면 폐기가 해당 lease 해제와 job 중지 요청을 함께 반영한다.
역방향 변경은 두 trigger 함수의 기존 동작만 복원하며 저장된 이력을 변경하지 않는다. 이전 runner 경쟁 방어도 함께 제거된다.
`0005_job_dispatch`는 `jobs.input`(추론 prompt/max_tokens, 형식 CHECK, 신규 추론 작업에 필수인 insert trigger), `leases.runtime`(claim 때 전달한 런타임 프로필 snapshot), `job_logs.lease_id`(lease FK)와 로그 4096자 CHECK를 추가한다.
`guard_lease`는 갱신(UPDATE)에 한해 취소 요청된 작업의 lease 연장을 허용해 runner가 취소를 알고 중지를 보고할 수 있게 한다. 신규 배정 조건과 잠금 순서는 0004와 같다.
역방향 변경은 0004의 `guard_lease`를 복원하고 추가 열을 삭제하므로 저장된 추론 입력·런타임 snapshot·로그 lease 연결이 사라진다. 일회용 DB에서만 수행한다.
`0006_lease_outlives_consent`는 claim된 lease의 갱신을 계획·동의 만료와 분리한다(동의가 active이거나 취소 요청이면 갱신 허용).
`0007_chat_messages`는 `jobs.input` CHECK에 대화 형식(`mode`="chat", 정수 `idle_timeout_seconds` 60~3600)을 추가하고, 작업별 대화 표 `chat_messages`(작업 FK `ON DELETE CASCADE`, 저장 순서 `seq`, user/assistant 형식 CHECK, 메시지당 답 1개 unique index)와 trigger를 만든다. `chat_session_start`는 대화 작업 생성 시 prompt를 1번 메시지로 넣고, `guard_chat_message`는 대화 작업이 아닌 곳의 메시지와 원문 변경, `pending`→`answered|failed` 외 상태 변경을 거부한다.
역방향 변경은 대화 표를 삭제하며, 대화 작업이 남아 있으면 입력 CHECK 복원이 실패해 이력을 보존한다.
`0008_model_discovery`는 `model_revisions`에 `origin`(curated|discovered, 기본 curated), `architecture`·`hf`·`files`(jsonb)와 CHECK(discovered는 architecture·hf 필수, `files`는 discovered MLX만)를 추가하고, 소유자별 Hugging Face 검색 결과 표 `model_discoveries`(24시간 만료)를 만든다. 새 열도 revision 불변 trigger가 보호한다. 기존 curated 데모 revision은 (model_id, revision, checksum)이 일치할 때만 고정 파일에서 읽은 architecture로 한 번 채운다(trigger를 그 UPDATE 동안만 끔). 역방향 변경은 표와 열을 삭제하며 discovered 행은 메타데이터 없는 일반 행으로 남는다. 자세한 내용은 `MODEL_DISCOVERY.md`.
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
    jobs ||--o{ artifact_uploads : stores
    leases ||--o{ artifact_uploads : uploaded_under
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
| 어댑터 파일 | `artifact_uploads`(0013)는 live lease에서 검증해 저장한 파일의 checksum·size·파일명을 수정·삭제 없이 기록. `kind=adapter` artifacts 행은 같은 작업·id·checksum·size·media_type의 업로드가 있어야 insert 가능([ARTIFACTS.md](ARTIFACTS.md)) |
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

### Runner 폐기와 lease lock 순서

신규 lease는 active runner에 `UPDATE runners SET state=state` → job `FOR UPDATE` 순서로 잠근다.
runner 상태값은 그대로지만 tuple을 갱신한다. `FOR KEY SHARE`는 state 변경을 차단하지 못하고,
`FOR SHARE`만 사용하면 오래된 `REPEATABLE READ` snapshot에서 폐기가 새 lease를 보지 못할 수 있다.
runner 폐기는 runner 변경 lock을 보유한 채 credential을 폐기하고, 미해제 lease를 `(job_id, id)` 순서로 모두 잠근 뒤 job 중지 요청과 lease 해제를 수행한다.
lease 사전 잠금은 `FOR NO KEY UPDATE`를 사용한다. 갱신과는 직렬화하지만 이벤트의 lease FK 검사(`FOR KEY SHARE`)와 공존하므로, job을 먼저 잠근 이벤트 기록과 폐기 사이에 잠금 순환을 만들지 않는다.
runner lock 때문에 새 배정이 폐기 조회 사이로 들어오지 못한다. `READ COMMITTED`에서 배정이 먼저 commit된 경우에는 trigger의 후속 조회에서 그 lease를 확인한다.
`REPEATABLE READ`의 오래된 snapshot으로 폐기하려 하면 runner tuple 변경 때문에 SQLSTATE `40001`로 transaction이 실패한다.
호출자는 전체 transaction을 rollback한 뒤 새 snapshot으로 재시도해야 한다. 배정마다 runner tuple 쓰기와 같은 runner의 배정 직렬화 비용을 감수한다.

기존 lease의 UPDATE는 BEFORE ROW trigger 전에 이미 lease 행을 잠근다.
갱신은 runner lock을 추가하지 않고 lease → job 순서를 유지하며, 폐기도 같은 순서를 사용해 서로 역순으로 기다리지 않는다.
갱신이 먼저면 폐기는 그 갱신이 끝난 뒤 해제하고, 폐기가 먼저면 해제된 lease의 갱신은 거부된다.
만료 후 갱신 금지, 해제 후 변경 금지, 해제 자체는 유효기간/runner gate와 별개로 가능한 기존 규칙을 유지한다.
후속 scheduler/API도 runner를 변경/잠글 때는 먼저 runner, 기존 lease와 job을 함께 변경할 때는 lease → job 순서를 지켜야 한다.
특히 terminal 결과 transaction은 lease를 해제한 뒤 job 상태를 변경하며, 여러 lease는 `(job_id, id)` 순서로 잠근다.
이 순서가 없는 임의 다중 statement transaction 전체의 deadlock을 방지한다는 뜻은 아니다.
consent/catalog gate의 별도 동시성 설계로 범위를 확대하지 않는다.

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
runner 경쟁 회귀는 두 연결에서 폐기 우선/배정 우선 및 기존 lease 갱신을 각각 고정 순서로 실행한다.
sleep 대신 `pg_blocking_pids`로 실제 lock 대기를 확인하며, 연결 lock/statement timeout과 관찰 deadline을 둔다.
결과는 폐기 후 배정 거부 또는 선행 배정의 해제·중지 요청이며, 폐기된 runner에 미해제 lease가 남지 않아야 한다.
별도 `REPEATABLE READ` 회귀는 배정 이전 snapshot의 폐기가 `40001`로 실패하고 새 transaction에서 다시 폐기하면 lease가 해제되는지 검사한다.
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
