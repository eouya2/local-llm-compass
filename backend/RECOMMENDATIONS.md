# 추천 API와 서버 설치 계획

Refs #9, #52. 웹의 API 기준은 상대 경로 `/api/v1`이다. POST는 `Idempotency-Key`가 필요하다.

1. `POST /api/v1/recommendations`에 소유한 `host_id`와 최신 `report_id`, `workload`, `priority`, 사용자가 확인한 `min_context_tokens`를 보낸다. 입력이 부족하면 `needs_information`, 조건을 만족하는 후보가 없으면 `no_candidates`가 반환된다. `GET /api/v1/recommendations/{recommendation_id}`로 소유자의 저장된 결과를 읽는다.
2. `ready` 결과에서 후보를 고른 뒤 `POST /api/v1/installation-plans/generate`에 `host_id`, `recommendation_id`, `candidate_id`를 보낸다. 서버가 해당 환경의 고정 런타임과 활성 GGUF 모델 revision을 읽고 계획의 version·digest·만료를 만든다.
3. `POST /api/v1/installation-plans/{plan_id}/consents`에 확인한 `plan_version`과 `plan_digest`를 보낸다. 새 계획 version은 이전 동의를 superseded로 바꾼다. 작업 생성·배정에서 같은 런타임과 모델이 사용되는지 확인한다.

CPU llama.cpp 추론 경로를 먼저 연결한다. 지원 대상이 아닌 실행 요청은 현재 데모 범위의 후보를 만들지 않는다. 학습 설정의 config-v2 매핑은 REC·HW와 별도로 확정한다. 호스트 보고서는 관측 출처와 범위를 그대로 저장하며 수동 입력은 보고서를 요청하는 흐름으로 안내한다.

## 추천 엔진 연결

백엔드는 #69의 `rec08_selector.recommend_with_trace(request, catalog, platforms)`를 호출한다. 로컬 Python 환경에서 저장소 루트 기준 `python -m pip install ./recommendation`으로 선택기를 설치한다. 소스 트리 밖에서 실행할 때는 `REC08_PLATFORMS_PATH`에 REC-06 카탈로그 파일 경로를 지정하고 같은 디렉터리의 LICENSE 사본을 함께 제공한다. 선택기 모듈이 없거나 지정한 설정을 읽거나 검증할 수 없으면 503을 반환한다.

`REC08_CPU_INPUTS`는 서버 운영자가 제공하는 `CPUInputs` JSON 파일 경로다. `schema_version`은 `rec08-cpu-inputs-v1`이며, `reserved_bytes`와 `options`를 받는다. 각 option은 모델 ID·revision·checksum, 런타임 checksum, REC-06 플랫폼 ID, 문맥·배치·최대 문맥, 메모리 예상값·근거, 지원 근거와 유효기간을 고정한다. `cpu_model`을 지정하면 공백을 정규화한 관측 CPU 이름과 비교하고, 생략하면 해당 플랫폼의 CPU 전체에 적용한다. 조건이 있는 플랫폼은 해당 조건의 근거를 `platform_conditions`에 제공한다. REC-06 CPU 추론 row에 없는 조건 키는 설정 오류 503으로 거부한다. 순위 정책은 `quality_rank`와 `speed_rank`로 제공할 수 있다. 정확한 필드와 예시는 `recommendation_adapter.CPUInputs`와 통합 테스트를 참고한다.

지원 근거의 `collected`·`expires`와 판정 기준일 `evidence_as_of`는 모두 UTC 날짜이며 양 끝 날짜를 포함한다. 한국 시간의 기록은 UTC로 변환한 날짜를 사용한다. 모든 option이 사전 검사에서 제외되면 `missing_fields`에 모델 revision/checksum·런타임 checksum·플랫폼·CPU 이름·근거 유효기간·배치 정책의 실제 실패 사유를 구분해 반환한다. option별 사유는 저장된 `engine_decision.rec08.input_rejections`에 남는다.

서버는 소유자의 보고서에서 CPU가 직접 참조하는 실행 환경의 `system_ram` 또는 `shared_system` pool 하나의 관측 가용량을 읽는다. 같은 pool을 CPU/GPU가 공유하거나 CPU 참조에 중복 ID가 있어도 합산하지 않는다. 물리 호스트의 pool과 GPU 전용 pool은 사용하지 않는다. 예약량 정책, 관측값 또는 일치하는 모델·플랫폼 근거가 없으면 `needs_information`을 저장한다. 서버는 선택기의 요청·근거 스냅샷·판정 trace를 결과와 함께 보존한다. 테스트에서는 실제 선택기와 PostgreSQL을 사용하고, 진단 보고서·정책·모델 지원 근거와 Agent 이벤트는 테스트 데이터로 제공한다.

데모 환경의 운영값과 모델별 지원 근거는 REC·HW 확인이 필요하다. API 컨테이너에 선택기와 REC-06 계약을 함께 설치하는 작업은 인프라에서 맡는다.

서버 생성 계획의 digest는 구조화한 모델·런타임 메타데이터를 포함한다. 기존 agent 계획의 digest 계산은 호환된다. 기존 agent 계획 생성 API는 agent 전용이다.
