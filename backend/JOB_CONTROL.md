# 작업 생성·배정·상태 전이·취소·재시도·로그

Refs #9. BE-04의 작업 실행 경로입니다. 사용자가 동의한 CPU 추론 작업을 만들고, 사용자 PC의 agent가 작업을 배정받아 lease를 갱신하고 로그와 결과를 보고합니다. HTTP API와 PostgreSQL 테스트로 검증합니다.

| API | 동작 |
| --- | --- |
| `POST /api/v1/jobs` | 소유자가 동의한 계획·추천 후보·설정·데이터셋과 추론 입력(`input`)으로 queued 작업 생성 |
| `GET /api/v1/jobs`, `GET /api/v1/jobs/{job_id}` | 소유자가 작업 상태와 고정된 설정·데이터셋·입력을 조회 |
| `POST /api/v1/runners/{runner_id}/jobs/claim` | runner가 자기 호스트의 가장 오래된 실행 가능 작업 1개를 lease와 함께 배정받음. 없으면 모든 필드가 null |
| `POST /api/v1/jobs/{job_id}/lease` | 배정된 runner가 유효한 lease의 만료 시각을 연장 |
| `POST /api/v1/jobs/{job_id}/events` | 배정된 runner의 유효 lease와 증가하는 sequence로 시작·진행 상태를 기록 |
| `POST /api/v1/jobs/{job_id}/logs` | 배정된 runner가 유효 lease로 로그 1~100건을 log_id 기준 중복 없이 저장 |
| `GET /api/v1/jobs/{job_id}/logs` | 소유자가 로그를 sequence 순으로 조회 (`limit` 1~100, `after_sequence`) |
| `POST /api/v1/jobs/{job_id}/cancel` | 취소 요청을 기록. lease 이력이 없는 queued 작업은 같은 transaction에서 취소 완료 |
| `POST /api/v1/jobs/{job_id}/result` | 배정된 runner의 종료 보고에 따라 상태·결과·artifact 메타데이터·lease 해제와 중지 시각을 함께 저장 |
| `GET /api/v1/jobs/{job_id}/result` | 소유자가 완료 결과를 조회. 준비 중이면 409 |
| `POST /api/v1/jobs/{job_id}/retry` | 종료 확인이 있는 재시도 가능 작업을 현재 동의와 입력 조건으로 다시 검증해 같은 `input`의 새 queued 작업 생성 |
| `POST /api/v1/jobs/{job_id}/chat/messages` | 소유자가 대화 모드 작업에 사용자 메시지 추가 (201 `ChatMessage`) |
| `GET /api/v1/jobs/{job_id}/chat/messages` | 소유자가 대화를 오래된 순으로 조회 (`after`=message_id, 최대 200건) |
| `POST /api/v1/jobs/{job_id}/chat/next` | 배정된 runner가 유효 lease로 답할 메시지와 이전 대화를 받음. 없으면 204 |
| `POST /api/v1/jobs/{job_id}/chat/messages/{message_id}/reply` | 배정된 runner가 유효 lease로 답변(또는 실패)과 속도를 저장 (201 `ChatMessage`) |

`chat/next`를 제외한 모든 POST는 `Idempotency-Key`가 필요합니다. 같은 키와 본문의 재전송은 저장된 응답을 재생하고, 같은 키에 다른 본문은 409입니다. `chat/next`는 상태를 바꾸지 않는 조회(poll)라 키가 필요 없고 저장하지 않습니다.

## 작업 생성

`input`은 `{prompt: 1~4096자, max_tokens: 1~1024}`이며 `configuration.workload`가 `inference`일 때만 필수이고 그 외에는 null입니다. 선택 필드 `mode`("single" 기본 | "chat")와 `idle_timeout_seconds`(60~3600, 기본 600, 대화에만 의미)가 있습니다. 단일 실행 입력은 기존 runner 호환을 위해 두 필드 없이 `{prompt, max_tokens}`로 저장·응답하고, 대화 입력은 네 필드를 모두 가집니다. DB도 신규 작업에 같은 규칙과 형식을 강제하며 생성 후 변경할 수 없습니다. 서버 로그에는 prompt를 기록하지 않습니다.

검사 순서는 다음과 같습니다.

1. 호스트·추천 후보·계획·동의가 모두 호출자 소유인지 확인합니다. 하나라도 아니면 replay 전에 404입니다. 호스트 확인은 BE-05 호스트 잠금도 잡습니다.
2. 요청이 동의한 계획의 호스트·추천·후보·설정과 정확히 같은지, 추천이 `ready`인지, 데이터셋이 추천 snapshot과 같은지 확인합니다.
3. `llama.cpp`/`mlx` 추론 또는 실측된 `mlx` LoRA/QLoRA 작업을 받습니다. 학습은 8bit base LoRA / 4bit base QLoRA, 명시적 rank 8·layers 8·batch 2이며 동의 설정과 같은 반복 수·시퀀스 길이를 사용합니다. 미측정 runtime은 `TRAINING_NOT_MEASURED`로 거부합니다.
4. 재시도와 같은 `require_current_inputs`로 유효한 동의·계획, 활성 카탈로그 revision, 활성 데이터셋, 추천이 참조한 최신·10분 이내 관측을 확인합니다.
5. 모델 revision이 비공개 제한 없는(`gated=false`) 모델이고 설정 backend가 실행하는 형식인지 확인합니다(`llama.cpp`는 GGUF, `mlx`는 고정 MLX manifest의 canonical digest가 카탈로그 checksum과 같은 MLX snapshot). 런타임은 후보가 정합니다: 서버 생성 계획이면 계획에 묶인 `runtime`, 구조화 artifact가 없는 agent 계획이면 추천 snapshot에 저장한 후보의 런타임입니다. 그 런타임이 최신 report에서 여전히 선택되고(`select_runtimes`) 설정 backend를 실행하는지(MLX 프로필은 `mlx`, llama.cpp 프로필은 `llama.cpp`) 확인합니다.
6. 학습은 다운로드 가능한 dataset revision의 모든 파일 checksum·size와 원본 manifest 바이트를 검증해 `jobs.dataset_manifest`에 고정합니다. 재시도에도 같은 snapshot을 보존합니다. claim 시 파일이 달라졌으면 실행하지 않습니다. 학습 lease의 `dataset_manifest`와 runner 전용 `GET /jobs/{job_id}/dataset/files/{name}?lease_id=...` 계약 및 구조화된 결과 `training_metrics`는 [TRAINING.ko.md](TRAINING.ko.md)를 참고합니다.

409 응답의 `details[].code`로 원인을 구분합니다.

| code | 의미 |
| --- | --- |
| `JOB_REFERENCE_MISMATCH` | 요청이 동의한 계획/추천 후보/설정과 다르거나 추천이 ready가 아님 |
| `JOB_DATASET_MISMATCH` | 데이터셋이 추천 snapshot과 다름 |
| `JOB_WORKLOAD_NOT_DISPATCHABLE` | llama.cpp·MLX 추론이 아닌 작업 |
| `MODEL_NOT_DISPATCHABLE` | 모델 revision이 gated이거나, 설정 backend의 형식(llama.cpp: GGUF, mlx: 고정 manifest가 묶는 MLX snapshot)이 아님 |
| `RUNTIME_PROFILE_UNAVAILABLE` | 최신 report의 플랫폼에 맞는 프로필이 없거나, 구조화 artifact가 없는 계획에서 후보의 런타임이 더 이상 적용되지 않음 |
| `LOG_ID_REUSED`, `LOG_SEQUENCE_REUSED` | 같은 log_id의 다른 내용, 또는 다른 log_id가 이미 쓴 sequence |

동의·카탈로그·보고서 시간 조건 위반은 기존 재시도와 같은 409 메시지를 사용합니다.

## 런타임 프로필

`vendor/runtime-profiles/`는 `contracts/runtime-profiles.json`(runtime-profiles-v2)과 schema를 바이트 그대로 고정한 복사본입니다. 서버 시작 시 schema 검사, 플랫폼마다 CPU 프로필 정확히 하나, GPU·MLX 프로필은 (os, architecture, backend, min_driver_version)마다 하나, backend와 `accelerator` 일치 검사를 통과하지 못하면 import가 실패합니다. MLX 프로필(`runtime.kind`="python-wheels", `name`="mlx-lm", `backend`="mlx")의 `artifact`는 standalone CPython archive이고 `extra_artifacts`는 mlx-lm 의존성 closure 전체의 wheel(`role`="python_wheel", `format`="wheel")입니다.

`vendor/mlx-model-manifests/`는 `contracts/mlx-model-manifests.json`(mlx-model-manifests-v1)을 바이트 그대로 고정한 복사본입니다(`model_manifests.py`). 카탈로그의 `format`="mlx" revision은 이 표에 같은 (model_id, revision)이 있고, `{repo, revision, files:[{path, checksum, size_bytes}]}`의 canonical JSON(키 정렬, 공백 없음) SHA-256이 카탈로그 checksum과 같고, 파일 크기 합이 `size_bytes`, `source`가 `https://huggingface.co/<repo>/tree/<revision>`일 때만 추천·계획·배정됩니다.

`select_runtimes(report)`는 관측(`observed`) 값만 씁니다. os·architecture가 정확히 일치하는 프로필 중 GPU·MLX 프로필은 `gpu_inventory.devices`에서 vendor가 `accelerator.vendors`에 있고, `system.execution_context`가 `execution_contexts`에 있으며(관측되지 않은 context는 macOS의 Apple GPU에만 native_host로 봅니다), `min_driver_version`이 있으면 관측된 `driver_version`이 점으로 구분한 정수 비교로 그 이상인 첫 장치에 적용됩니다. backend마다 적용되는 가장 높은 `min_driver_version` 하나만 남겨 CUDA 13을 CUDA 12보다 먼저 고릅니다. 결과는 MLX, Metal, CUDA, Vulkan, 마지막에 CPU 순서의 `{runtime, device_id}` 목록입니다(Apple Silicon: MLX → llama.cpp Metal → CPU). GPU 모델명으로 추정하지 않습니다.

## 배정(claim)과 lease

- runner 토큰의 runner_id가 경로와 다르면 403, 사용자 토큰은 403입니다.
- 잠금 순서는 runner 행(쓰기) → 호스트 → 작업입니다. 같은 호스트의 claim은 서로, 그리고 보고서·계획·동의 변경과 직렬화되며 한 작업이 두 runner에 배정되지 않습니다. 같은 runner의 동시 claim도 runner 행 쓰기 잠금으로 직렬화해 lock 승격 교착을 피합니다.
- 대상은 runner 호스트의 `queued`, 취소 요청 없음, 입력 있는 추론, 설정 backend와 형식이 맞는 활성·비gated 모델(`llama.cpp`+GGUF 또는 `mlx`+MLX), 유효 동의·계획이며 lease 이력이 전혀 없는 작업 중 가장 오래된 것입니다. lease 이력이 있는 작업은 실행됐을 수 있으므로 다시 배정하지 않습니다.
- 대상이 있는데 최신 report에 맞는 프로필이 없으면 409 `RUNTIME_PROFILE_UNAVAILABLE`, 계획에 묶인 런타임이 최신 report에서 더 이상 선택되지 않으면 409 `JOB_REFERENCE_MISMATCH`이고 lease를 만들지 않습니다. claim 시점에는 report의 10분 신선도를 다시 요구하지 않습니다(작업 생성 시 확인).
- 응답 `Lease`는 `job`, `lease_id`, `expires_at`, `runtime`, `model`이 모두 있거나 모두 null입니다. `runtime`은 후보가 고른 프로필에서 그대로 복사한 값(`profile_id`, `name`, `version`, `backend`=cpu|metal|cuda|vulkan, `source`, `checksum`, `download_bytes`, `installed_bytes`, `format`, `entrypoint`, `source_revision`, `license`=SPDX id, `accelerator`=CPU는 null·GPU는 backend/vendors/execution_contexts/min_driver_version/device, `extra_artifacts`=같은 런타임 디렉터리에 함께 풀 CUDA 런타임 등 추가 archive 목록)이며 lease 행에 snapshot으로 저장합니다. GPU 후보를 고른 작업은 GPU 프로필을, CPU 후보는 CPU 프로필을 받습니다. `model`은 `job.configuration`이 가리키는 카탈로그 revision입니다.
- MLX 후보를 고른 작업의 `runtime`은 MLX 프로필 복사본(`name`="mlx-lm", `version`=mlx-lm 버전, `backend`="mlx", `accelerator.device`="gpu", `extra_artifacts`=wheel 목록, 최대 64개)이고, `model`은 `format`="mlx", `checksum`=canonical manifest digest에 `files`(`path`, `source`=`https://huggingface.co/<repo>/resolve/<revision>/<path>`, `checksum`, `size_bytes`; 고정 manifest에서 그대로 복사, 최대 64개)를 더합니다. GGUF 모델의 `model`에는 `files` 키가 없습니다.
- speculative 후보로 만든 서버 계획의 작업은 `Lease.speculative`=`{"draft_model": 초안의 lease model, "num_draft_tokens": 1~8}`를 받습니다. 초안은 대상과 같은 형식입니다: MLX 대상이면 MLX lease model(9개 키, `files` 포함), llama.cpp(cpu/metal/cuda/vulkan) 대상이면 GGUF lease model(8개 키, `files` 없음). 값은 동의한 계획의 초안 변경을 그대로 복사하며, 작업 생성·claim 때 초안이 여전히 활성이고 짝 규칙(MLX: 고정 manifest의 tokenizer 파일 일치, GGUF: `vendor/speculative-pairs`에 초안 checksum과 대상 checksum이 함께 있음)을 통과하는지 다시 확인합니다(아니면 409 `JOB_REFERENCE_MISMATCH`). 초안이 없으면 `speculative` 키가 없고, 갱신은 claim과 같은 값을 반환합니다.
- lease TTL은 `RUNNER_LIFECYCLE_POLICY.offline_after_seconds`입니다. runner가 이 시간 동안 갱신하지 못하면 offline으로 보는 기준과 같게 해, 별도 설정 없이 "응답 없는 runner의 작업은 만료"라는 하나의 기준을 씁니다. agent는 `expires_at`보다 충분히 앞서 갱신해야 합니다.
- 갱신은 같은 lease_id와 늘어난 `expires_at`, claim 때와 같은 `runtime`/`model`을 반환합니다. 소유자 취소·동의 철회로 `cancel_requested=true`가 된 뒤에도 갱신은 성공하며, agent는 응답의 `job.cancel_requested`를 보고 실행을 멈춘 뒤 `cancelled` 결과를 보고합니다. 새 배정(claim)과 작업 생성은 여전히 취소 요청이 없고 동의·계획이 만료 전이어야 합니다.
- 동의 만료는 진입(작업 생성·claim)에서만 검사합니다. 유효한 동의로 claim된 lease는 계획 TTL(30분)이 지나도 갱신·진행 보고가 가능합니다(느린 링크에서 수 GB 모델 다운로드). 동의가 active가 아니게 되면(철회는 취소 요청을 함께 남김) 취소 요청 없는 갱신은 거부되고, runner 폐기는 lease를 해제합니다(migration `0006_lease_outlives_consent`의 `guard_lease`).
- 만료·해제된 lease의 갱신·로그·이벤트는 409, 다른 runner는 403입니다.

## 로그

- `LogEntry.sequence`는 작업별 로그 전용 카운터(1부터)이며 이벤트·결과 sequence와 별개입니다.
- 같은 log_id·같은 내용은 중복 재전송으로 보고 건너뜁니다. 다른 내용이면 409 `LOG_ID_REUSED`, 다른 log_id가 쓴 sequence면 409 `LOG_SEQUENCE_REUSED`이며 batch 전체가 롤백됩니다.
- message는 1~4096자(DB check 포함), level은 info/warning/error, `recorded_at`은 runner가 보낸 RFC 3339 시각입니다. 서버는 `lc_runner_`/`lc_enroll_` 자격 증명 형태를 `[REDACTED]`로 바꿔 저장합니다. 그 외 내용(출력 미리보기)은 runner가 경로·토큰을 넣지 않아야 합니다.
- 각 로그는 업로드한 lease_id를 함께 저장합니다. 조회는 소유자만 가능하고 runner는 403, 다른 사용자는 404입니다.

## 취소·결과·재시도

취소 요청에는 `cancel_requested=true`가 표시됩니다. 과거에 해제된 lease도 실행 이력으로 취급합니다. 서버가 배정된 runner의 유효한 종료 보고를 받으면 `stopped_at`과 결과를 저장합니다. 이미 끝난 작업의 취소 요청은 현재 결과를 반환합니다. 상태와 결과를 한 transaction에서 저장하므로 실패한 artifact 저장과 같은 오류는 상태·결과·lease 변경 전체를 롤백합니다. 메시지 원문을 진행 이벤트에 저장하지 않습니다.

재시도는 요청에서 현재 `consent_id`만 받습니다. 원본의 호스트·추천·후보·모델 revision·설정·데이터셋·입력을 그대로 참조합니다. 현재 유효한 동의와 계획, 활성 카탈로그 revision, 해당 추천이 참조한 최신 관측을 확인합니다. 입력이 없는 이전 추론 작업은 재시도할 수 없습니다(409). 재시도 이력 중 실행 중인 작업이나 중지 미확인 작업이 있으면 409입니다.

## 대화(chat) 세션

대화 모드(`input.mode="chat"`) 작업은 runner가 모델을 띄운 채로 여러 메시지에 답합니다. claim·lease 갱신·취소·결과 규칙은 단일 실행과 같습니다. runner는 대화 중에도 기존처럼 `POST /jobs/{id}/lease`로 lease를 갱신하며, 소유자의 대화 종료는 기존 `POST /jobs/{id}/cancel`입니다(runner가 `cancelled` 결과로 중지를 확인). idle 종료는 runner가 `idle_timeout_seconds` 동안 새 메시지가 없을 때 정상 결과로 보고합니다.

- `ChatMessage` = `{message_id, job_id, role: user|assistant, content, status: pending|answered|failed, reply_to, max_tokens, performance, created_at}`. 작업의 `prompt`는 작업 생성(재시도 포함)과 같은 transaction에서 1번 사용자 메시지(`pending`, `max_tokens`=입력값)가 됩니다(DB trigger `chat_session_start`).
- 소유자 메시지: `content` 1~8000자(공백이 아닌 문자 1개 이상, NUL 불가), `max_tokens` 1~1024(생략하면 작업 `input.max_tokens`를 저장). 대화 모드가 아니거나, 종료(terminal) 작업이거나, 이미 취소를 요청한 작업이면 409 `CHAT_NOT_AVAILABLE`. 타인 작업 404, runner 403.
- 조회: 오래된 순서(저장 순서), `after`가 가리키는 메시지 다음부터 최대 200건. 이 작업에 없는 `after`는 404, 단일 실행 작업은 빈 목록입니다.
- `chat/next`: `/events`와 같은 인증(runner 자격 증명, 작업에 배정된 같은 runner의 유효 lease; 다른 runner 403, 해제·만료 lease 409). 대화 모드가 아니면 409 `CHAT_NOT_AVAILABLE`. 가장 오래된 `pending` 사용자 메시지 `{message_id, content, max_tokens}`와 그보다 앞선 `answered` 메시지들(`{role, content}`, 오래된 순; 실패한 턴은 제외)을 반환합니다. 대기 메시지가 없거나 취소가 요청된 작업이면 204입니다.
- `reply`: 같은 인증. `content` 0~32000자(NUL 불가), `status` answered|failed, `performance` null 또는 `{generation_tokens_per_second, prompt_tokens_per_second|null, generated_tokens}`. 사용자 메시지의 상태를 같은 값으로 바꾸고 `reply_to`가 그 메시지인 assistant 메시지를 만듭니다. 사용자 메시지가 아니거나 없으면 404, 이미 답한 메시지는 409 `CHAT_MESSAGE_NOT_PENDING`. 취소 요청 뒤에도 lease가 유효하면 진행 중이던 답을 저장할 수 있습니다.
- 메시지 원문은 소유자 데이터입니다. `chat_messages`에만 저장하고 로그·이벤트·감사 기록에는 넣지 않습니다. 작업 행과 FK `ON DELETE CASCADE`로 묶여 작업과 함께 삭제되며, DB trigger가 원문·역할 변경과 `pending`→`answered|failed` 외의 상태 변경을 거부합니다(migration `0007_chat_messages`).

## 서버 만료 확인

`python -m job_control expire-leases`는 만료된 미해제 lease를 한 번에 최대 25건 처리합니다. 작업 상태와 결과를 `timed_out`으로 저장하고 lease를 해제하며, 중지 시각은 비워 둡니다. 운영에서 실행할 주기는 INF와 연결해야 합니다.

## 검증과 남은 경계

- PostgreSQL 테스트: `python -m pytest tests/test_job_control_database.py tests/test_job_dispatch_database.py tests/test_chat_database.py tests/test_host_performance_database.py -q` (일회용 `_test` DB의 `DATABASE_URL` 필요). 프로필 고정·선택 단위 테스트는 `tests/test_runtime_profiles.py`입니다.
- 추천 생성 API는 [추천·설치 계획 인계](RECOMMENDATIONS.md)의 조건을 따른다. 모델과 런타임은 agent가 취득하고 실행한다.
- HW-04의 로컬 `timed_out`, `output_limit`, 서버 취소 없이 끝난 `stopped`는 유효한 lease에서 `failed`로 보내는 안을 검토한다. 제안 코드는 각각 `RUNNER_TIMEOUT`, `OUTPUT_LIMIT`, `RUNNER_STOPPED`다. `cancelled`는 서버 취소 요청 후 중지 확인에 사용한다.
- `execution_validation`은 HW-01과 같은 `PASSED` / `FAILED` / `NOT_TESTED` 값을 사용한다. 요청한 설정과 실제 설정이 다르면 `FAILED`, 검증하지 않은 실행은 `NOT_TESTED`로 보고하는 방향을 HW와 확인한다.
- 만료·폐기 뒤 실제 중지 확인에는 별도 인증과 해당 실행에 묶인 중지 증거가 필요하다. 현재 결과 API는 유효한 lease만 받으며, 중지 확인 전 재시도는 409다.
