# REC-07와 backend의 버전 있는 매핑 제안

2026-11-11 KST. REC #43 `3f572ba8ae898672ff3170ed3eff82a86effa883`와 BE #42 소스 `94f9523334e7d3911d9bf4177807f8cf882c6829`를 비교했다.
**협의 제안이며 OpenAPI/DTO/DB를 변경하거나 계약을 동결한 것이 아니다.** 추천·프론트·HW 소스는 수정하지 않는다.

## 확인한 실행 gate

config_version→schema_version, context_tokens→context_length만 rename하면 inference 공통 설정은 표현된다.
그러나 LoRA fixture의 training(lora_rank8/dataset_revision)을 보존해 BE Configuration에 추가하면 extra_forbidden이다.
제거하면 config-v1은 통과하지만 학습 설정을 잃으므로 그렇게 adapter를 만들지 않는다. 실제 운영 요청의 유실을 재현한 것은 아니다.
REC priority=context도 BE quality/speed/memory로 자동 치환하지 않는다. 현재 BE는400으로 거부한다.

REC와 backend가 모두 top-level `contract` py-module을 제공한다. 같은 Python process에서는 경로 순서에 따라 backend openapi_contract 또는 REC Request import가 실패한다.
각 모듈 단독 import는 정상이다. REC에는 고유 모듈/namespace(예: rec07_contract)와 통합 import 회귀 검사를 요청한다.
제품 adapter에서 sys.path 순서 조작/sys.modules 별칭으로 가리지 않는다.

## inference·응답 매핑

| REC | backend 제안/검사 |
| --- | --- |
| config_version/context_tokens | schema_version/context_length; 공통 설정 전체 보존 |
| candidate/model revision/backend/version | 서버가 제공한 접근 가능한 active 후보와 정확히 대조 |
| selected + alternatives | selected를 첫 후보로 두고 대안 순서 보존; 모든 후보의 요청/workload/revision 결합 검사 |
| ready/needs_information/no_candidates | 정상 업무 상태 보존; 정보 부족을 통신 실패로 바꾸지 않음 |
| invalid_request | 외부400/INVALID_REQUEST와 안전한 pointer/code·request ID로 변환 |
| placeholder=true | UI/fixture preview만 허용; 계획·동의·실행용 추천으로 승격 금지 |
| support/execution_validation | 별도 상태 유지; PASSED는 같은 report/runtime/device/workload/model/config 증거 대조 |
| runner 값 | 실행 방식 분류이며 인증 role/runner ID가 아님; DB host/runner 배정은 별도 검사 |

report/runtime/device/pool·bytes는 서버가 소유권 검증한 원본 보고서에서 해석한다.
null/unknown을0·무제한으로 바꾸거나 공유 pool을 중복 합산하지 않는다. 관측 가용량은 실행 시점 할당 보장이 아니다.

## 손실 없는 config-v2 제안

기존 config-v1 이력·해시를 다시 쓰지 않고 새 버전에서 다음을 명시하는 안을 제안한다.

- 공통 backend/version/model revision/workload/context/batch/quantization 유지.
- target에 원본 report 내부 runtime_id/device_id/memory_pool_id 보존 및 참조 검증. report는 immutable recommendation의 host/report 참조로 결합.
- inference training=null, lora/qlora는 training.lora_rank와 **Dataset 전체 snapshot(필수7개 metadata)** 요구.
- API 입력 dataset ID+revision으로 서버가 소유권/metadata를 해석하고 REC dataset_revision을 대조. revision 문자열만으로 다른 dataset을 선택하지 않음.
- PlanCreate.configuration에 전체 설정을 포함해 target/rank/dataset 변경이 digest·동의를 바꾸게 함. Job.dataset와 training.dataset를 함께 보관한다면 완전 일치 요구.
- backend별 추가 학습 필수값은 REC/HW와 확정하며 임의 extra dict·기본값 추정으로 채우지 않음.

합의 후 strict DTO/OpenAPI, schema-version DB 제약의 **새 migration**, candidate/plan/job/retry의 완전 일치·거부 fixture를 함께 구현한다.
기존0001~0004·과거 config-v1/plan hash를 고정한다. 현재94f에 config-v2를 보내는 것은 아직 지원하지 않는다.

## priority=context 제안과 담당

context는 문맥 길이 우선이라는 독립 목표로 유지하는 방향을 제안한다. 다른 목표로 조용히 대체하지 않는다.
FE·REC가 의미/정렬·입력 UX를 확인한 뒤 API 버전과 DB CHECK의 새 revision을 함께 변경한다.
min_context_tokens·reserved_bytes·대상 선택의 서버 정책/화면 입력 출처도 정해 입력 snapshot에 보존한다.
합의 전 현재3개 priority만 제품 계약이며 context 예제는 내부 mock/검토 자료다.

1. REC: 고유 import 이름, training/target 필수값과 모든 후보의 손실 없는 매핑 확인.
2. backend: 합의된 DTO/새 migration/adapter 및 plan hash·동의·job 거부 테스트 구현.
3. HW-03: 정확한 version/target/training의 계획 생성, 재동의·실행 직전 검사 연결.
4. frontend: context와 preview/정보 부족·선택/대안 화면 검토.

합의와 제품 인증/실행 경로 준비 전 학습 결과의 실행 전달은 보류한다. 선택 알고리즘은 REC-08 담당 범위다.
