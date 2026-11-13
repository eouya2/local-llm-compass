# 추천 API와 서버 설치 계획

Refs #9, #52. 웹의 API 기준은 상대 경로 `/api/v1`이다. POST는 `Idempotency-Key`가 필요하다.

1. `POST /api/v1/recommendations`에 소유한 `host_id`와 최신 `report_id`, `workload`, `priority`, 사용자가 확인한 `min_context_tokens`를 보낸다. 입력이 부족하면 `needs_information`, 조건을 만족하는 후보가 없으면 `no_candidates`가 반환된다. `GET /api/v1/recommendations/{recommendation_id}`로 소유자의 저장된 결과를 읽는다.
2. `ready` 결과에서 후보를 고른 뒤 `POST /api/v1/installation-plans/generate`에 `host_id`, `recommendation_id`, `candidate_id`를 보낸다. 서버가 해당 환경의 고정 런타임과 활성 GGUF 모델 revision을 읽고 계획의 version·digest·만료를 만든다.
3. `POST /api/v1/installation-plans/{plan_id}/consents`에 확인한 `plan_version`과 `plan_digest`를 보낸다. 새 계획 version은 이전 동의를 superseded로 바꾼다. 작업 생성·배정에서 같은 런타임과 모델이 사용되는지 확인한다.

CPU llama.cpp 추론 경로를 먼저 연결한다. 지원 대상이 아닌 실행 요청은 현재 데모 범위의 후보를 만들지 않는다. 학습 설정의 config-v2 매핑은 REC·HW와 별도로 확정한다. 호스트 보고서는 관측 출처와 범위를 그대로 저장하며 수동 입력은 보고서를 요청하는 흐름으로 안내한다.

## 추천 엔진 연결

추천 순위와 메모리 계산은 REC 담당 구현을 호출한다. 현재 브랜치의 **임시 Python 호출 형태**는 `rec08_engine.recommend(request=..., report=..., models=..., runtime=..., catalog_revision=..., algorithm_revision=...)`이며, 모듈에 고정된 `ALGORITHM_REVISION`을 요구한다. REC 담당의 실제 공개 함수와 입력 형식이 정해지면 이 경계와 이미지 패키징을 맞춘다. 엔진이 필요한 요청에 설치된 모듈이 없으면 503을 반환한다.

서버는 접근 가능한 활성 카탈로그 목록, 고정 runtime, 요청값과 입력 출처를 바탕으로 엔진을 호출한다. 결과의 report·catalog·algorithm revision, 실행 환경, 고정 모델과 후보 설정을 대조하고 저장한다. 실제 여유 메모리 정책과 지원 여부·정렬 구현은 REC 입력과 함께 확정한다. 테스트는 합성 엔진 결과를 주입해 HTTP·PostgreSQL 저장, 계획 생성·동의·작업 배정을 검증한다.

서버 생성 계획의 digest는 구조화한 모델·런타임 메타데이터를 포함한다. 기존 agent 계획의 digest 계산은 호환된다. 기존 agent 계획 생성 API는 agent 전용이다.
