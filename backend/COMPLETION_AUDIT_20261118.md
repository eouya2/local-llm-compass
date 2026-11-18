# 백엔드 완료 조건 대조

2026-11-18. #89 `2c1ae372baa648b60395097efab09bccfbe72bd0`와 이 문서를 포함한 백엔드 후속 브랜치를 기준으로 대조한다.

검증 표시는 구현·테스트 증거의 확인이다. develop 병합, 현재 head에 대한 타 역할 승인, integration_after 완료를 뜻하지 않는다. 이슈는 열린 상태로 유지한다. 미합의 항목을 완료로 바꾸지 않는다.

검증 실행·정확한 소스 commit·실패와 성공 원문·skip 범위는 FINAL_REVIEW_20261118.md에 기록한다. 테스트 데이터와 실제 장비 증거는 구분한다.

## [[BE-01] 인증·인가 포함 API 계약과 오류 모델 설계](https://github.com/eouya2/local-llm-compass/issues/6)

| 조건 | 판정 | 코드·검증 증거 |
| --- | --- | --- |
| 모든 비공개 엔드포인트에 인증 요구가 명시된다 | 검증 | test_full_contract.py::test_operations_have_auth_errors_and_fail_closed |
| 호스트와 작업의 소유권 검사가 계약에 포함된다 | 검증 | AUTHORIZATION.md; test_full_contract.py::test_authorization_matrix |
| 400/401/403/404/409 오류가 구분된다 | 검증 | contract.py ERRORS; test_full_contract.py::test_boundary_failures |
| idempotency key 적용 대상이 정의된다 | 검증 | contract.py OPERATIONS; test_catalog_database.py::test_same_key_is_scoped_to_user_and_path |
| frontend·infrastructure 리뷰가 기록된다 | 검증 | PR #38 frontend COMMENTED / eouya2 APPROVED (역할 리뷰 기록); backend-merged-pr-review-evidence-20261118.json |
| 계약 lint와 예제 검증이 실제 실패 케이스를 포함한다 | 검증 | test_full_contract.py::test_openapi_lint_rejects_unresolved_reference |
| dataset metadata 필수 필드와 JSONL `text` schema가 OpenAPI/JSON schema에 정의된다 | 검증 | models.py Dataset/TrainingRow; test_full_contract.py::test_wire_examples |
| 누락 revision·checksum·license·source·split 또는 빈 text row를 계약 예제가 거부한다 | 검증 | test_full_contract.py::test_missing_dataset_fields_rejected_by_export / test_invalid_jsonl_rows_rejected_by_export |

## [[BE-02] 사용자·호스트·모델·추천·작업 DB 스키마 설계](https://github.com/eouya2/local-llm-compass/issues/7)

| 조건 | 판정 | 코드·검증 증거 |
| --- | --- | --- |
| 모델 revision과 license가 nullable하지 않도록 설계된다 | 검증 | migrations/versions/0001_core.py; test_database.py::test_database_rejects_inconsistent_history |
| 추천 입력·알고리즘 버전·증거 snapshot을 보존한다 | 검증 | recommendations_api.py::store_recommendation; test_recommendations_api_database.py |
| 작업 상태 전이와 이벤트 순서 제약이 있다 | 검증 | test_database.py::test_event_sequence_is_monotonic_and_atomic |
| 사용자 삭제·보존 정책이 정의된다 | 미완료 | DATABASE.md 삭제·보존 정책 초안: 일수·purge/익명화 범위 미합의 |
| migration up/down 또는 복구 절차가 검증된다 | 검증 | test_database.py::test_migration_round_trip; Alembic head/base/head |
| 대표 query의 index와 실행 계획이 기록된다 | 검증 | test_database.py::test_representative_query_plans; BE02_VERIFICATION.md 실행계획 이력 |
| dataset revision과 manifest reference가 job/recommendation snapshot에서 immutable FK로 보존된다 | 검증 | test_database.py::test_training_job_keeps_recommendation_dataset_revision |
| raw JSONL row나 gated access token이 DB column·migration fixture에 저장되지 않는다 | 검증 | test_database.py::test_raw_training_rows_and_plain_tokens_have_no_columns; manifest 전용 저장 코드 대조 |

## [[BE-03] 모델 카탈로그 API와 revision·license 검증 구현](https://github.com/eouya2/local-llm-compass/issues/8)

| 조건 | 판정 | 코드·검증 증거 |
| --- | --- | --- |
| revision 없는 모델 등록을 거부한다 | 검증 | test_catalog_database.py; test_full_contract.py 메타데이터 거부 |
| license 없는 모델 등록을 거부한다 | 검증 | test_catalog_database.py; models.py Model.license |
| 동일 모델의 revision별 메타데이터를 분리한다 | 검증 | test_catalog_database.py::test_model_registration_revisions_evidence_and_immutable_conflict |
| 증거 출처와 확인 시각을 응답에 포함한다 | 검증 | catalog.py::serialize_record; ModelRecord.support_evidence |
| 비활성 모델은 새 추천에서 제외하되 과거 기록은 유지한다 | 검증 | test_catalog_database.py::test_deactivation_excludes_active_catalog_and_preserves_history; recommendations_api.py::active_models |
| 권한 없는 카탈로그 변경을 차단한다 | 검증 | test_catalog_database.py 인가·소유권·비활성 사용자 거부 |
| catalog 응답에 source URL·immutable revision·format·size/checksum·license·gated 상태가 있다 | 검증 | models.py ModelRecord; test_catalog_database.py 정상 등록 응답 |
| 초기 예제 dataset이 dataset_id·revision·JSONL format·checksum·license·source·split과 함께 catalog/fixture에 등록된다 | 검증 | test_catalog_database.py::test_public_example_is_provisioned_explicitly_and_not_user_mutable; examples/dataset.json |

## [[BE-04] 추천 조회·snapshot 및 인증된 작업 제어 API 구현](https://github.com/eouya2/local-llm-compass/issues/9)

| 조건 | 판정 | 코드·검증 증거 |
| --- | --- | --- |
| REC-07 요청을 검증하고 REC-08 결과의 model·runner·config·근거·catalog/algorithm revision snapshot을 저장·조회한다 | 미완료 | 추천 snapshot 저장은 테스트됨. REC-07 observed/planned runtime ID 계약 불일치는 미해결 |
| 추천 알고리즘·점수 계산은 recommendation 모듈 소유이며 backend adapter가 재구현하지 않는다 | 미완료 | REC-08 함수 호출은 확인. backend의 estimate/with_policy_ranks/measured_backend_order 경계는 REC 독립 검토 필요 |
| 동일 idempotency key의 중복 작업을 만들지 않는다 | 검증 | test_job_dispatch_database.py::test_create_job_checks_owner_references_and_replays; test_database.py 중복 key 경쟁 |
| 다른 사용자의 작업과 로그를 조회할 수 없다 | 검증 | test_job_control_database.py; test_job_dispatch_database.py 로그 소유권 거부 |
| 허용되지 않은 상태 전이를 DB와 서비스 양쪽에서 거부한다 | 검증 | test_database.py 상태 제약; test_job_control_database.py 상태 전이 |
| 취소 요청과 worker 종료 이벤트를 분리 기록한다 | 검증 | test_stop_confirmation_database.py; cancel_requested/stopped_at 분리 |
| 재시도는 원본 revision과 입력 snapshot을 참조한다 | 검증 | test_job_dispatch_database.py::test_claimed_job_runs_to_a_result_and_retry_keeps_the_input |
| 민감값을 응답과 로그에서 마스킹한다 | 검증 | privacy.py; test_job_dispatch_database.py::test_logs_are_idempotent_bounded_redacted_and_owner_only; test_request_correlation.py |
| agent와 worker는 장비·runner 유형별 최소 권한 credential로 자기 작업만 lease한다 | 검증 | test_runner_lifecycle_database.py; test_job_dispatch_database.py 배정 runner/scope 거부 |
| heartbeat 단절·lease 만료·timeout·취소·retry에서 한 작업이 동시에 두 번 실행되지 않는다 | 검증 | test_database.py lease 경쟁; test_lease_expiry_database.py; test_stop_confirmation_database.py |
| training job은 활성 catalog dataset_id/revision과 허용 JSONL format만 수락한다 | 검증 | test_datasets.py; test_dataset_formats.py; test_cuda_training_database.py 활성 dataset/허용 JSONL 검증 |
| dataset revision·checksum·split을 job snapshot에 고정하고 재시도에도 동일 reference를 사용한다 | 검증 | test_database.py::test_training_job_keeps_recommendation_dataset_revision; test_datasets.py pinned manifest/download/retry |

## [[BE-05] 호스트 capability·설치 계획·동의 API 구현](https://github.com/eouya2/local-llm-compass/issues/10)

| 조건 | 판정 | 코드·검증 증거 |
| --- | --- | --- |
| 계획 hash가 바뀌면 동의가 자동 무효화된다 | 검증 | test_capabilities_database.py plan version/digest/supersede |
| 동의 없는 실행 요청 생성을 거부한다 | 검증 | test_job_dispatch_database.py 동의·계획 gate |
| 오래된 schema와 replay 보고를 탐지한다 | 검증 | test_capabilities_database.py freshness/replay; test_hw01_vendor.py |
| Docker VM 보고를 호스트 보고로 승격하지 않는다 | 검증 | test_full_contract.py::test_invalid_hardware_formats_unknown_and_probe_scope |
| 사용자와 host 소유권을 검증한다 | 검증 | test_capabilities_database.py 타 소유자·다른 runner 거부 |
| 동의·철회·실행 요청을 감사 이벤트로 남긴다 | 검증 | test_capabilities_database.py audit; test_job_control_database.py 감사 이벤트 |
| 동의는 package·image·model·backend·config의 정확한 version 집합과 plan hash에 결합된다 | 검증 | contract.py::plan_digest; test_llama_speculative_database.py; test_cuda_training_database.py 런타임·모델·설정 변경 대조 |

## [[BE-06] 추천·동의·작업 증적 번들 내보내기 구현](https://github.com/eouya2/local-llm-compass/issues/11)

| 조건 | 판정 | 코드·검증 증거 |
| --- | --- | --- |
| 번들에 사용자 비밀과 인증 토큰이 포함되지 않는다 | 검증 | test_evidence_bundle_database.py::test_owner_bundle_has_verifiable_artifacts_and_omits_private_fields; evidence_bundle.py allowlist |
| 모든 artifact에 checksum 또는 명시적 absent 사유가 있다 | 검증 | test_evidence_bundle_database.py checksum/absent reason; test_artifact_store_database.py 파일 검증 |
| 근거와 추정 항목이 별도 필드로 유지된다 | 검증 | EvidenceManifest.estimate/execution/performance 분리; test_artifact_store_database.py evidence v2 |
| unknown 입력이 누락값과 구분된다 | 검증 | evidence_bundle.py::observation_value; test_evidence_bundle_database.py unknown/missing 대조 |
| 재현 명령과 서비스 version이 포함된다 | 검증 | evidence_bundle.py::reproduce; test_artifact_store_database.py 재현 설정·서비스 version |
| 내보내기 권한과 감사 이벤트를 검증한다 | 검증 | test_evidence_bundle_database.py 타 소유자/runner 거부와 job.evidence_exported 감사 |

## 공통 종료 전 조건

- REC-07 runtime binding 합의·실제 adapter 연결과 REC 역할 검토.
- REC-04에서 사용하지 않은 allocation 정책 출처와 모순된 nested quantization metadata의 처리 수정·재검증.
- #89에 백엔드 후속 수정을 인수하고 독립 리뷰 기록을 확인. 이번 검토에서 frontend/HW/infra 전체 승인을 대신하지 않는다.
- 삭제·보존 기간과 purge/익명화 범위의 운영 합의. 현재 tombstone은 완전 삭제가 아니다.
- 로컬 시험 기록과 계정 제한으로 미실행한 Actions를 구분. 수업 외 OSS 해당 여부와 다른 장비 실측은 별도 확인.
