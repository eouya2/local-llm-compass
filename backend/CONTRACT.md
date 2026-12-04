# BE-01 API·인증·작업 계약 (리뷰 초안)

Refs #6. 구현 언어 Python, 미리보기 FastAPI, 교환 명세 OpenAPI 3.1 / JSON Schema 2020-12.
이 문서의 규칙은 제안이며 frontend/infrastructure 승인 전이다. 외부 IdP를 선정하지 않는다.
`contract.py`가 경로·역할·소유권 원본이고 `models.py`가 DTO 원본이다. `python app.py`로 `openapi.json`을 생성한다.
소비자는 Pydantic만 호출하지 말고 OpenAPI JSON Schema(format 포함) 및 아래 의미 제약을 함께 검증해야 한다.
`validation.validate_payload`는 JSON Schema → Pydantic 교차 필드 → HW 의미 검사 순서의 오프라인 검증 진입점이다. HTTP 스텁에 인증 성공 경로를 추가한 것은 아니다.
BE-03 브랜치의 catalog 구현/실DB 테스트와 인증 공급자 미연결 경계는 CATALOG.md에 기록한다. 기본 인증 401/501 동작은 유지한다.

## 인증 경계

- `/health`, `/health/ready`, `/docs`, `/openapi.json`은 공개 경로다. 서버는 기본적으로 127.0.0.1에 바인딩한다.
- `/health`는 프로세스 생존만 뜻한다. `/health/ready`는 DB 연결과 Alembic head 일치를 읽기 전용으로 검사해 200/503을 반환하며 연결 문자열·예외 원문을 노출하지 않는다. 업무 API나 전체 제품 흐름의 구현 완료를 뜻하지 않는다.
- 업무 API는 Bearer 필요. 유효성·발급자·대상·만료·폐기 검증 후 서버가 user/agent/worker principal을 만든다.
- 사용자 최초 로그인/토큰 발급은 인프라·프론트 협의 대상이다. 브라우저 영구 localStorage 저장을 요구하지 않는다. 외부 IdP 강제 없음.
- runner 등록은 host 소유 사용자만 가능하다. 서버는 host에 묶인 일회용 enrollment secret(최소 256bit 무작위, 해시 저장, 10분 만료 제안)을 반환한다.
- `/runners/{runner_id}/enrollment`만 Bearer 대신 본문 secret으로 인증한다. 공개 등록 아님. 소유자가 로컬 runner에 전달한 secret을 1회 원자적으로 소비하고 1시간 만료 scoped credential을 발급한다. 만료/사용됨/잘못됨 모두 401. 인증 성공 전 runner 존재 여부를 노출하지 않는다.
- enrollment 응답 유실 시 자동 재사용하지 않고 소유자가 기존 runner를 폐기하고 새로 등록한다. secret/credential 응답은 no-store, 로그 금지.
- 유효한 heartbeat는 같은 scoped access token의 만료를 연장하고 `credential_expires_at`을 반환한다. 동일 key 재생은 재연장하지 않는다. 만료·폐기 후에는 소유자 재등록이 필요하다. revoke 즉시 token·배정 lease를 무효화하고 해당 runner의 이후 요청은 401이다. 작업 정리는 아래 연결 끊김 규칙을 적용한다.
- user 토큰은 runner API에, agent/worker 토큰은 사용자 API에 사용할 수 없다. role/scope 오류 403.
- runner lifecycle 브랜치는 scoped agent/worker credential의 발급·검증·폐기와 heartbeat를 구현한다. 사용자 로그인·검증기는 연동 대기 중이며 미검증 사용자 Bearer에는 501을 반환한다. 구현 및 설정은 [RUNNER_LIFECYCLE.md](RUNNER_LIFECYCLE.md)를 따른다.

## 소유권과 오류

`AUTHORIZATION.md`의 전체 endpoint 매트릭스와 OpenAPI `x-roles`, `x-ownership`을 함께 본다.

- 서버만 owner_id를 정한다. 생성 요청에 owner_id 추가 시 400. host/job/plan/report/snapshot 조회는 본인 것만 허용한다.
- 미존재·타인 리소스는 동일한 404. 목록은 본인 것만 필터링한다. agent/worker는 credential의 host_id/runner_id에 묶인다.
- 본문 참조도 모두 검사한다. job의 host, recommendation, candidate, plan, consent는 동일 사용자에 속해야 한다. dataset은 본인 소유 또는 명시적 공용 catalog 항목만 허용한다. plan의 host/recommendation/candidate 및 consent의 plan/version/digest가 정확히 일치해야 한다.
- plan은 해당 host agent만 제출한다. worker는 배정된 job/lease에만 접근한다. 사용자가 payload에 runner_id를 써서 배정을 변경할 수 없다.
- 카탈로그 모델은 인증 사용자 공통 읽기. 데이터셋 목록은 본인 등록 + 운영자가 제공한 공용 예제만 노출. 사용자 등록만으로 공용 전환하지 않는다.
- 공용 모델 등록·비활성화는 검증된 user principal에 서버가 부여한 `catalog:write` 권한까지 필요하다. 역할 이름이나 요청 본문으로 권한을 부여하지 않는다. 권한 부여/운영 절차는 인프라 리뷰 대상이다. 데이터셋 비활성화는 등록 소유자만 가능하며 공용 예제는 운영 프로비저닝으로 관리한다.
- 모델·데이터셋은 ID+revision별 immutable metadata다. 동일 조합의 다른 metadata는 409. 새 등록은 active=true, 비활성화는 active=false로 전환한다. 반복 비활성화는 현재 결과를 반환한다. 새 추천/작업에는 활성 항목만 허용하며, 과거 snapshot과 정확한 revision 조회는 보존한다.
- 400 입력 형식·schema·교차 필드 오류, 401 인증 실패, 403 역할/scope 불허, 404 없음/타인 소유, 409 상태·중복 키·동의·lease 충돌.
- catalog·capability·runner lifecycle의 DB/암호화 key 이용 불가는 원문을 노출하지 않는 503/UNAVAILABLE이다.
- 모든 응답에 서버 생성 UUID `X-Request-ID`. 오류 본문 `request_id`와 같아야 한다. 클라이언트 헤더로 덮어쓰지 않는다: web(nginx)이 클라이언트 값을 버리고 자기 `$request_id`를 api에 넘기며, api는 그 값이 UUID 형식일 때만 UUID로 정규화해 쓰고 아니면 새로 만든다. 같은 ID가 nginx 접근 로그(`rid=`), api 접근 로그(JSON 한 줄, query string 없음·토큰/홈 경로 마스킹)와 `audit_events.request_id`에 남는다(INF-06, `docs/OPERATIONS.ko.md`).
- 오류 details는 JSON Pointer field와 안정된 code(REQUIRED/INVALID_VALUE/CONFLICT)만 반환한다. 원문 데이터·토큰·경로·스택은 반환하지 않는다.
- 목록은 limit 1..100(기본 50), after_id 이후 ID 오름차순. 빈 배열로 마지막 페이지 표시. 소유권 필터를 먼저 적용한다. 카탈로그 목록은 active 항목의 (ID, revision) 순 opaque cursor와 X-Next-Cursor를 사용한다. cursor는 사용자/필터에 묶고 마지막 페이지에서는 헤더를 생략한다. 로그는 after_sequence 이후 순서대로 조회한다.

## Idempotency-Key

enrollment를 제외한 모든 POST에 16..128자 `[A-Za-z0-9_-]` 키를 요구한다. heartbeat/lease 갱신도 매 논리 호출 새 키, 네트워크 재시도는 같은 키다.
키 범위는 검증된 principal ID + HTTP method + 정규화 경로 + key. JSON 객체 키 순서에 영향받지 않는 canonical payload hash를 저장한다.
같은 키·같은 payload면 최초 HTTP status/body를 반환하되 현재 요청의 X-Request-ID는 새로 생성한다. 다른 payload면 409.
현재 인증·소유권·폐기 검사를 통과한 후에만 기존 응답을 반환한다. 동시에 진행 중이면 409와 재시도 안내.
DB 트랜잭션으로 키 예약·상태 변경·최초 응답을 함께 저장한다. 최소 24시간 보존하며, 24시간 초과 자동 재시도는 금지하고 리소스를 조회한다.
enrollment는 일회용 소비 규칙이 우선한다. runner 등록의 secret 포함 응답은 TTL 동안 암호화 저장 후 폐기하며 평문 로그를 금지한다.
이 저장·재생 동작은 BE-02/04/05 구현 대상이며 이번 테스트는 DB 동시성을 검증하지 않는다.
BE-03 catalog에는 기존 idempotency_records를 사용하는 transaction·실제 Fernet 암호화/replay·동시 요청 검사를 구현했다. 키 공급 운영은 아직 미합의다. 다른 업무 경로는 이 구현을 자동 사용하지 않는다.

## 하드웨어·수동 입력·추천

- 업로드 report는 HW-01 v0.1.0 전체 필드와 출처를 보존한다. 서버의 host_id/received_at, diagnostic_id는 envelope에 둔다.
- diagnostic이 host에 속하고 queued/running일 때 결과를 받는다. 보고서 업로드와 diagnostic succeeded는 원자적으로 처리한다. 같은 report ID에 다른 내용은 409.
- agent의 diagnostic events는 running/failed를 보고한다. failed에는 안정된 error_code만 필수이며 원문 예외는 금지한다. 사용자 cancel은 terminal이 아니면 cancelled로 전환한다. 취소/timeout 이후 늦은 보고서는 409이며 상태를 되돌리지 않는다. terminal 상태의 반복 cancel은 현재 결과를 반환한다.
- capability 업로드는 검증된 agent credential과 HTTPS 경계를 전제로 한다. host binding·schema version·report_id 중복·시각의 허용 범위를 함께 검사한다. 허용 report age 10분, future skew 60초는 제안이다. 메시지 자체 서명이 필요한지, 서명 대상/키 수명/배포는 BE-05·HW·인프라 협의 항목이며 서명 검증을 구현했다고 주장하지 않는다.
- live 업로드는 report_kind=observation만 허용한다. example은 계약 테스트 전용이다.
- `hardware.validate_hardware`가 JSON Schema → date-time/URI format → HW 의미 검사를 순서대로 수행한다. PR #35의 e5af805 checker를 고정해 local_probe/reference·관찰 범위와 immutable model revision을 검사한다.
- unknown은 null을 유지한다. GPU inventory partial/unknown을 GPU 없음으로 바꾸지 않는다. memory pool은 ID 기준이고 CPU RAM과 공유 GPU 메모리를 합산하지 않는다.
- 수동 입력 snapshot은 provenance=user_report이고 executable=false다. 입력값 null은 unknown이며 0으로 치환하지 않는다. 관측 보고서를 덮어쓰지 않는다. **구현됨**(`hardware_snapshots.py`): `POST /hardware-snapshots`(user, 서버가 owner 지정, Idempotency-Key 재생)와 `GET /hardware-snapshots/{id}`(본인만, 그 외 404). 행은 불변 이력이다.
- 추천은 host_id+report_id 또는 snapshot_id 중 하나만 받는다. snapshot 추천은 **실행 불가 미리보기**다. os·architecture·ram_total_bytes 중 null이 있으면 엔진·실시간 검색 없이 `needs_information`과 그 필드명을 돌려준다. 모두 있으면 값을 HW-01 `reported`(관측 아님) 사실로 만든 미리보기 보고서로 REC-08을 실행한다(가용 메모리=입력 총 RAM 가정, macOS/aarch64는 Apple GPU·통합 메모리로 간주, 그 외 GPU는 VRAM 입력이 없어 평가하지 않음). 저장 snapshot의 `preview_report`는 `reported`로 남고 응답 `notices`에 미리보기·가정을 밝힌다. 추천 행의 host_id/report_id가 NULL이므로 계획 생성(404)·DB plan 트리거·job 생성이 모두 거부한다. 실제 실행은 host에 묶인 최신 observation 기반 추천으로 다시 계산한다.
- workload(inference/lora/qlora), priority(quality/speed/memory), backend/config 필드는 REC-07 리뷰 대상 제안이다. needs_information/no_candidates는 정상 응답이고 통신 오류와 다르다.
- 추천 snapshot에는 algorithm_revision과 catalog_revision을 고정한다. backend는 추천 알고리즘·점수 계산을 재구현하지 않는다. Configuration은 config-v1 schema, backend_version과 model_revision을 포함한다. 학습은 `training={dataset_revision,lora_rank,num_layers,iters,max_seq_length}`와 공통 `batch_size`를 동의 digest까지 보존한다.
- 실행 검증 PASSED/FAILED/NOT_TESTED는 job 상태와 별개다. estimated_memory_bytes는 추정이며 실측으로 표시하지 않는다.
- `examples/api.json`은 개별 DTO fixture 모음이다. 서로 연결된 실행 시나리오나 실제 장비/설치 증거가 아니다.

## 설치 동의·작업·연결 끊김

- agent가 버전 있는 설치 변경 목록과 예상 다운로드 크기·권한을 제출한다. backend는 plan ID, 만료(30분 제안), canonical JSON SHA-256 digest를 생성한다.
- canonical digest 대상은 PlanCreate 전체(host_id, recommendation_id, candidate_id, configuration, version, changes)다. UTF-8, 객체 키 정렬, 공백 없는 JSON, 리스트 순서 유지, NaN 금지. `contract.plan_digest`가 검증된 DTO에서 계산한다. backend_version, model_revision, context/batch/quantization과 package/image/model 변경 버전도 digest에 포함된다. 클라이언트 계산 digest는 신뢰하지 않는다.
- consent는 정확한 plan/version/digest에 대한 소유자 동의다. plan 변경/만료/다른 host이면 409이며 다시 표시하고 동의받는다.
- consent 상태는 active/revoked/expired/superseded. revoke는 소유자만 수행하고 감사 이벤트를 남긴다. 반복 철회는 revoked 응답을 반환한다. 미시작 작업을 취소하고 진행 작업에는 취소 요청을 전파한다. 이미 수행한 설치를 자동 롤백하거나 즉시 정리 완료로 주장하지 않는다. 이후 생성/claim은 거부한다.
- job 생성 시 소유권, 최신 host observation(10분 이내), 추천 후보/설정 일치, plan/consent 유효성, 후보가 고른 런타임 프로필이 최신 report에서 여전히 선택되는지 검사한다. claim 시 runner 연결/역할, 취소 요청 없음, 활성 모델, plan/consent 유효성을 재검사하고 계획(또는 후보)에 묶인 런타임이 그 시점 최신 report에서 여전히 선택되는지 확인한다(신선도는 생성 시 확인). 수동 snapshot만으로 job 생성 불가.
- 설치/모델 다운로드도 동의된 계획 범위에서만 실행한다. 임의 명령 문자열을 API로 실행하지 않는다.
- queued → running → succeeded/failed/cancelled/timed_out. queued → cancelled/timed_out도 가능. terminal 상태는 되돌리지 않는다.
- cancel은 요청 상태 cancel_requested=true와 완료 cancelled를 구분한다. lease 이력이 전혀 없는 queued만 즉시 취소하고, 과거/해제된 lease라도 있거나 running이면 실제 중지 확인 전 완료를 확정하지 않는다. runner 폐기의 released_at은 stop ACK가 아니다. 이미 terminal이면 같은 결과를 반환한다.
- claim은 상태를 바꾸므로 GET 대신 POST. host/runner에 맞는 queued job 1개를 원자 배정하고 runner offline 기준(`offline_after_seconds`, 제안 60초)과 같은 TTL의 lease를 발급한다. 응답은 job·lease와 함께 후보가 고른 고정 런타임 프로필(runtime: GPU 후보는 `accelerator`와 `extra_artifacts`를 가진 GPU 프로필, MLX 후보는 wheel `extra_artifacts`를 가진 MLX 프로필, CPU 후보는 CPU 프로필)과 모델 revision(model; MLX는 고정 manifest의 `files` 포함)을 담고, 없음은 job/lease_id/expires_at/runtime/model 모두 null인 200.
- lease 갱신은 20초 주기 제안. runner_id+job_id+lease_id가 일치하고 유효할 때만 허용한다. 취소 요청 뒤에도 갱신은 성공하며 응답의 job.cancel_requested로 중지를 알린다. 늦은 이벤트/갱신은 409. event sequence는 lease 안에서 단조 증가하며 같은 sequence 다른 payload는 409. 로그 sequence는 작업별 별도 카운터다.
- heartbeat 20초, 60초 무응답이면 offline. lease 만료 시 job은 timed_out. 중복 실행 방지를 위해 자동 재배정하지 않는다. runner는 갱신 실패 시 로컬 실행을 중지하고 수동 재시도는 새 작업으로 생성한다.
- job events는 running 진행 상황만 갱신한다. terminal 결과는 POST /jobs/{job_id}/result에서 활성 lease·sequence·본문 job_id=경로 job_id를 확인한 뒤 상태 변경과 결과/artifact 참조를 원자 저장한다. runner는 timed_out을 선언하지 못하며 서버가 lease 만료로 생성한다. 동일 key 재전송은 최초 결과 재생, 다른 늦은 보고는 409다.
- 로그 업로드는 활성 lease와 log_id/sequence 중복을 검사하고 저장 전에 서버가 runner 자격 증명 형태(`lc_runner_`/`lc_enroll_`)를 제거한다. 클라이언트가 redacted라고 주장해도 신뢰하지 않지만 그 밖의 경로·비밀을 넣지 않는 것은 runner 책임이다. owner만 로그/결과를 조회한다. artifact는 ID·종류·checksum·크기·media type을 보관하며 로컬 절대 경로나 접근 토큰을 응답하지 않는다. 결과가 아직 준비되지 않았으면 409, 타인/미존재 작업은 404다.
- retry는 원본이 failed/cancelled/timed_out이고 원본 실행 중지가 확인된 경우에만 새 job ID를 만든다. 원본 job_id를 retry_of_job_id에 보존한다. config/dataset/model/algorithm/catalog snapshot은 원본을 유지하며 payload override는 400이다. 요청은 현재 유효한 consent_id만 받는다. 변경된 호스트/비활성 catalog/만료 계획/미확인 프로세스 정리로 재검증에 실패하면 409이고 새 추천·계획·동의 흐름을 사용한다.
- 위 시간/TTL 수치는 제안이며 인프라/HW 리뷰에서 확정한다. 실제 스케줄러·프로세스 중지는 후속 구현이다.

## 첫 학습 데이터

dataset_id/revision/format/checksum/license/source/split 모두 필수. revision은 40/64자리 소문자 hex 고정 식별자 제안이다.
`format=jsonl-text-v1`은 `TrainingRow`의 `{"text":"..."}` 행만, `format=jsonl-chat-v1`은 `ChatTrainingRow`의 `{"messages":[{"role":"user","content":"..."},{"role":"assistant","content":"..."}]}` 행만 허용한다. 두 형식은 별개이며 서로의 별칭이 아니다. chat은 system/user/assistant role과 비어 있지 않은 content를 사용하며 user·assistant를 포함하고 assistant 답변으로 끝나야 한다. DATASET_DIR 파일은 선언된 형식으로 각 JSONL 행을 검증한 뒤 제공한다. 메타데이터 등록 API(`POST /datasets`)는 원문을 받지 않는다. 원문은 `POST /datasets/upload`만 받으며, 소유자 전용 비공개 `jsonl-chat-v1` revision으로 저장한다.
checksum은 원본 파일 bytes SHA-256. dataset_id+revision은 immutable하며 다른 metadata로 덮어쓰기 시 409.
학습 job은 Dataset 전체 snapshot 필수, inference에는 dataset 금지다. 생성 시 전체 파일 checksum·size 및 원본 manifest bytes digest를 `dataset_manifest`에 고정한다. runner는 같은 소유자·host·runner의 활성 training lease로만 파일을 받으며, 실제 응답 바이트와 lease의 integrity metadata를 다시 대조한다.
추천에 dataset이 없으면 needs_information이며 ready 학습 추천에는 immutable dataset metadata가 필수다. 실측 option은 요청 dataset revision과 같아야 한다. 다른 dataset이면 새 추천·계획·동의가 필요하다. 성공 학습 결과에는 구조화된 전후 비교 `training_metrics`가 필수이고 추론 결과에는 금지한다. 자세한 wire와 결과 해석은 TRAINING.ko.md를 참고한다.
license/source 문자열이 존재한다는 것이 라이선스 진위·접근 허가·checksum 일치의 증거는 아니다.

## 완료 전 검토

- frontend: 필드/오류/unknown/needs_information과 화면 연결, 사용자 인증 UX.
- infrastructure: 사용자 인증 발급·보관, runner enrollment/폐기, TTL/lease/CI 단계 분리.
- HW-01: e5af805 pin 반영과 PR #35 develop 병합 완료. 실제 제품 인증의 agent 연결·최종 HW 통합은 남아 있다.
- REC-07: 추천 목표/설정/후보와 미연결 미리보기 계약 합의.
- 승인 기록과 HW-01 최종 연결 전에는 #6을 닫지 않는다.

## 프론트 질문과 추천 상태 연결 보완

FRONTEND_HANDOFF.md에 PR #38의 화면 mock·수동 snapshot·추천 상태 질문 답변을 기록했다. SupportEvidence.verdict는 REC-01의 supported/conditional/unsupported/unknown을 모두 보존한다. 실제 실행 검증은 별도의 PASSED/FAILED/NOT_TESTED이며 두 상태를 서로 대체하지 않는다.
