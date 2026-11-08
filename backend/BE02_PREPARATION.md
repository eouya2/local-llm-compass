# BE-02 준비안 — BE-01 합의 전 검토용

Refs #7. 착수 전 작성한 준비 이력이다. 현재 사용자 요청으로 BE-02 검토용 구현을 진행했으며 DATABASE.md와 BE02_VERIFICATION.md가 최신 상태다.
PostgreSQL은 기존 backend CI의 postgres:17 기준이다. 연결은 SQLAlchemy Core, migration은 Alembic 고정 SQL을 사용한다. BE-01/REC/HW 합의 뒤 변경을 반영한다.

## 저장 대상과 제약

| 테이블 묶음 | 저장할 값 | 먼저 확인할 제약 |
| --- | --- | --- |
| users / hosts | 내부 사용자 ID, host owner, 이름 | host.owner_id FK, 요청 body의 owner 무시/거부 |
| runners / credentials | host/kind/state, credential 해시·만료·폐기 | 최소 권한 scope, enrollment secret 1회 소비; raw secret 영구 저장 금지 |
| diagnostics / capability_reports | host/runner, schema_version, 원본 보고서, received_at | (host_id, report_id) unique, immutable report, schema/format/의미/replay 검사 |
| hardware_snapshots | owner, 수동 입력과 출처, 생성 시각 | null=unknown 보존, 관측값 덮어쓰기 금지 |
| models / model_revisions / licenses / support_evidence | 출처/revision/license/size/checksum/gated/증거 시각 | (model_id, revision) unique, revision/license NOT NULL, 비활성화는 과거 FK 보존 |
| datasets / dataset_revisions | source/license/split/checksum/manifest 참조 | revision immutable, raw JSONL rows·gated token 저장 금지 |
| recommendations | 입력·candidate/config·근거, algorithm/catalog revision | owner FK, 참조 revision 보존, 생성 시 snapshot 고정 |
| installation_plans / consents / audit_events | 정확한 변경 버전·configuration·digest·동의자·상태/만료 | 계획 immutable, 변경/철회/만료 시 실행 gate 무효화, 감사 기록 |
| jobs / job_events / leases | owner/host/runner, 상태, 원본 snapshot, retry_of, 순서 | job당 활성 lease 최대 1, 허용 상태 전이, (job_id, sequence) unique |
| job_logs / artifacts | 정제 로그, artifact ID/checksum/size/type | owner로 접근 제한, 경로·토큰·원문 학습 입력 제외 |
| idempotency_records | principal/method/path/key, payload hash, status/response, TTL | 복합 unique와 업무 변경을 한 transaction으로; raw secret 포함 응답은 암호화/만료 |

## 구현할 때의 순서

1. ERD와 소유권/immutable FK/삭제 정책을 리뷰한다. user 삭제 시 credential 즉시 폐기, 개인 데이터 삭제와 재현용 비식별 기록 보존 범위를 합의한다.
2. Alembic 환경과 첫 migration을 작성한다. constraints/index 이름을 명시하고 운영 데이터가 있는 downgrade의 위험 및 복구 절차를 문서화한다.
3. 임시 DB에서 upgrade → downgrade → upgrade를 실제 실행한다. 기존 개발자 DB나 볼륨을 테스트로 삭제하지 않는다.
4. revision/license 누락, 중복 revision, 존재하지 않는 owner FK, 중복 lease/event, 허용되지 않은 상태 전이를 거부하는 통합 테스트를 만든다.
5. idempotency/lease 경쟁에서 한 작업만 생성/배정되는지 별도 연결로 검증한다. 정책 함수 단위 테스트로 DB 경쟁 검증을 대체하지 않는다.
6. 사용자별 작업 이력, 최신 host 보고서, 활성 catalog 조회의 EXPLAIN을 기록하고 필요 인덱스를 확인한다.
7. 실제 migration CI를 통과시키고 recommendation/infrastructure 리뷰를 받는다.

## 현재 질문

- 사용자 인증 principal 식별자/삭제·보존 정책은 무엇인가?
- REC-01/07의 catalog/algorithm revision과 snapshot 필수 필드는 무엇인가?
- capability 메시지 자체 서명이 필요한가? 필요한 경우 대상 bytes·키 회전·nonce 계약은 무엇인가?
- BE-01 PR은 계약 CI를, BE-02 이후는 migration CI도 실행하도록 어떤 규칙을 적용할 것인가?

실제 테이블과 검증 범위는 DATABASE.md를 따른다. 동의·lease TTL 등 미확정 값은 DB 상수로 굳히지 않았다.
