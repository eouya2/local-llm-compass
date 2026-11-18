# 추천 API와 서버 설치 계획

Refs #9, #52. 웹의 API 기준은 상대 경로 `/api/v1`이다. POST는 `Idempotency-Key`가 필요하다.

1. `POST /api/v1/recommendations`에 소유한 `host_id`와 최신 `report_id`, `workload`, `priority`, 사용자가 확인한 `min_context_tokens`를 보낸다. 입력이 부족하면 `needs_information`, 조건을 만족하는 후보가 없으면 `no_candidates`가 반환된다. `GET /api/v1/recommendations/{recommendation_id}`로 소유자의 저장된 결과를 읽는다.
2. `ready` 결과에서 후보를 골라 `POST /api/v1/installation-plans/generate`에 `host_id`·`recommendation_id`·`candidate_id`를 보낸다. 서버는 저장된 전체 `Lease.runtime`이 같은 workload로 최신 보고서에서 여전히 선택되는지 확인한다. llama.cpp는 GGUF, MLX는 MLX snapshot, PyTorch CUDA 학습은 별도로 고정한 원본 `safetensors-snapshot`을 사용한다. 계획 digest는 주 runtime archive·모든 `extra_artifacts`·accelerator 정책·모델 파일 목록·정확한 Configuration 전체를 포함한다.
3. `POST /api/v1/installation-plans/{plan_id}/consents`에 확인한 `plan_version`과 `plan_digest`를 보낸다. 새 계획 version은 이전 동의를 superseded로 바꾼다. 작업 생성·배정에서 같은 런타임과 모델이 사용되는지 확인한다. MLX 후보를 고르면 lease에 MLX 프로필과 파일 목록이 있는 MLX 모델이, GPU 후보를 고르면 GPU 프로필이, CPU 후보를 고르면 CPU 프로필이 실린다.

llama.cpp 추론을 CPU와 GPU(Apple Metal, NVIDIA CUDA)에서, Apple Silicon에서는 MLX(mlx-lm) 추론도 추천한다. 각 후보의 `runtime`(`profile_id`, `backend`=cpu|metal|cuda|vulkan|mlx, `device_id`="cpu" 또는 보고서 장치 id)으로 GPU와 CPU를 구별한다. 순서는 MLX, llama.cpp GPU, CPU다. MLX는 `backend`="mlx", `backend_version`=mlx-lm 버전, 모델 `format`="mlx"이며 llama.cpp는 GGUF다. Vulkan에는 REC-07 runner가 없다. 학습은 config-v1의 `training`과 배치 크기를 손실 없이 보존한다. 실측이 없는 플랫폼/런타임은 `training_not_measured`로 제외한다. 호스트 보고서는 관측 출처와 범위를 그대로 저장한다.

## 추천 엔진 연결

백엔드는 #69의 `rec08_selector.recommend_with_trace(request, catalog, platforms)`를 호출한다. 로컬 Python 환경에서 저장소 루트 기준 `python -m pip install ./recommendation`으로 선택기를 설치한다. 소스 트리 밖에서 실행할 때는 `REC08_PLATFORMS_PATH`에 REC-06 카탈로그 파일 경로를 지정하고 같은 디렉터리의 LICENSE 사본을 함께 제공한다. 선택기 모듈이 없거나 지정한 설정을 읽거나 검증할 수 없으면 503을 반환한다.

`REC08_CPU_INPUTS`는 서버 운영자가 제공하는 근거 JSON 파일 경로다(`recommendation_adapter.Inputs`). `schema_version`은 `rec08-cpu-inputs-v1`이며, `reserved_bytes`와 `options`를 받는다. 각 option은 모델 ID·revision·checksum, 런타임 checksum, REC-06 플랫폼 ID, 선택 `backend`(`cpu` 기본, `metal`, `cuda`, `vulkan`), 선택 `cpu_model`, 문맥·배치·최대 문맥, 메모리 예상값·근거, 지원 근거와 유효기간을 고정한다. GPU option의 `memory_bytes`는 장치 메모리 요구량이고 `runtime_checksum`은 해당 GPU 프로필의 artifact checksum이다. 조건이 있는 플랫폼은 해당 조건의 근거를 `platform_conditions`에 제공한다. 순위 정책은 `quality_rank`와 `speed_rank`로 제공할 수 있다. 선택 `speed`(`tokens_per_second`, `comparison_group`, `reference`)는 그 플랫폼 장비군에서 실측한 생성 속도다. speed 우선순위에서 한 대상의 적격 후보가 모두 같은 `comparison_group`의 `speed`를 가지면 REC-08이 tok/s 내림차순으로 정렬하고(`ranking_policy: measured_speed`), 하나라도 없거나 비교군이 다르면 그 대상 전체에 `speed_rank`를 쓴다. 선택 `quality`(`score` 0~1, `comparison_group`, `reference`)는 그 option의 모델 파일(GGUF 양자화 또는 MLX snapshot)을 고정·버전 관리된 평가 세트로 측정한 정답률이며, 같은 파일이면 모든 플랫폼에서 같다. quality 우선순위에서 한 대상의 적격 후보가 모두 같은 `comparison_group`의 `quality`를 가지면 score 내림차순으로 정렬하고(`ranking_policy: measured_quality`), 아니면 그 대상 전체에 `quality_rank`를 쓴다. 두 측정 모두 후보 ID에 들어가지 않으며, 후보 reasons에 실측 정렬인지 정책 순위인지 한국어로 표시한다. 예약량 `reserved_bytes`는 CPU와 GPU 대상 모두에 같은 값으로 적용한다.

MLX option은 `backend`="mlx", `platform_id`="apple-metal"(REC-06 행 `apple-metal-inference`, runner `mlx-native`)이고 `runtime_checksum`은 MLX 프로필 artifact(standalone CPython) checksum, `memory_bytes`는 통합 메모리 요구량이다. 모델 checksum은 고정 MLX manifest의 canonical digest다.

학습 option의 `training`은 `{dataset_revision,workload,lora_rank,num_layers,iters,max_seq_length,seconds_per_iter,reference}`이며 실제 측정한 데이터 revision·플랫폼·CPU 모델·모델 checksum·런타임 checksum과 일치할 때만 사용한다. `context_tokens`는 `max_seq_length`와 같고 batch는 학습 배치다(추론용 512 규칙과 구별). 요청의 dataset revision이 다르면 실측을 전용하지 않는다. 학습에는 inference estimator나 speculative 옵션을 쓰지 않으며 생성 tok/s를 학습 처리량으로 표시하지 않는다. speed 우선순위는 측정한 seconds_per_iter가 작은 순서의 학습 정책 순위를 사용하고, quality는 학습 품질을 측정했다고 주장하지 않는 기존 정책 순위다. 공개 응답 `exclusions:[{reason,backend,detail}]`는 미측정과 실측 메모리 예산 초과(`insufficient_resources`)를 구분한다. 자세한 실행·평가 한계는 [TRAINING.ko.md](TRAINING.ko.md)를 참고한다.

CUDA 학습은 고정 `pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64`(외장 GPU, `nvidia-linux`/`nvidia-wsl`) 또는 `pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64`(GB10 통합 메모리, `nvidia-spark`, 예약 peak+프로세스 RSS 합으로 admission) 프로필이며, `runtime_checksum`(기존 주 archive SHA256)의 의미를 바꾸지 않고 **추가로** `runtime_bundle_checksum`과 실제 `cuda_training_measurement`를 요구한다. 공통 bundle digest는 CPython·58개 wheel·설치 크기·entrypoint·accelerator 정책·불변 recipe/profile_id를 묶는다. 모델 ID/revision/manifest digest, 데이터셋 ID/revision/checksum, workload·전체 학습 설정과 CPU·GPU·driver·WSL/native context·실제 전용 VRAM 총량이 모두 같아야 한다. 추론 성공이나 Spark RSS/공유 메모리로 후보를 만들지 않는다. BF16 base를 다운로드하되 실행 정밀도는 LoRA `bf16`, QLoRA `nf4`로 분리한다. VRAM 요구량은 실제 CUDA peak에 최소 20% 또는 512 MiB 여유를 더해 512 MiB 단위로 정수 올림한다. 장비 측정이 없으면 `training_not_measured`, 일치하는 측정이 예산을 넘으면 `insufficient_resources`이며 실장비 검증 완료를 뜻하지 않는다.

RTX4080SUPER WSL2 제출 자료는 **추론** 원본 12/12 성공이다. 퇴역 SmolLM3를 제외하면 제품에는 5모델×2문맥 10개 실측 문맥이 남는다. `cuda_inference_device`로 정확한 CPU·GPU·driver·context·전용 VRAM 총량을 고정한다. 수치는 CUDA0 model/KV/compute buffer+정책 여유이지 full-device peak가 아니며 CPU_Mapped·host RSS를 VRAM으로 합치지 않는다. Spark의 draft 개선을 이 plain llama-completion 측정에 자동 부착하지 않고, 미측정 문맥 외삽은 추정으로 표시한다.

speculative decoding은 근거가 있을 때만 붙는다. option의 선택 `speculative`(`draft_model_id`, `num_draft_tokens` 1~8)는 HW-05에서 그 플랫폼·런타임에서 더 빨랐던 설정에만 생성하며, 그 option의 `memory_bytes`는 초안 모델을 함께 올린 측정값이다(서버가 더하지 않는다). 같은 모델·설정에 speculative 있는 option과 없는 option을 함께 두지 않는다(같은 후보 ID). 서버는 대상 런타임이 MLX 또는 llama.cpp(cpu/metal/cuda/vulkan)이고, `draft_model_id`의 활성 카탈로그 revision이 대상과 같은 형식으로 정확히 하나이며, 대상과 다른 모델일 때만 허용한다. 같은 계열 규칙은 형식마다 다르다: MLX는 두 고정 manifest의 tokenizer 파일(`tokenizer.json`, `vocab.json`, `merges.txt`, `tokenizer.model`) checksum이 모두 같아야 하고, GGUF는 카탈로그와 무관한 HW 계약 `contracts/speculative-pairs.json`(`vendor/speculative-pairs`)이 초안 checksum을 대상 checksum과 짝지어야 한다(근거 URL `tokenizer_evidence`). 아니면 후보는 그대로 두고 speculation만 빼며 `engine_decision.rec08.targets[].speculative_dropped`에 이유(`speculative_unsupported_runtime`, `draft_model_unavailable`, `draft_is_target`, `draft_tokenizer_mismatch`, GGUF `draft_not_paired`)를 남긴다. 허용된 것은 `targets[].speculative`(후보 ID → 초안 ID·revision·토큰 수)와 후보의 `speculative`(`draft_model_id`, `num_draft_tokens`)로 보인다. 계획은 초안을 세 번째 변경(`kind`="model", `speculative`=lease에 실릴 값)으로 담아 동의와 digest가 초안 다운로드까지 포함한다.

서버는 `runtime_profiles.select_runtimes(report, workload)`가 고른 런타임마다 REC-08 Target을 만든다. 추론은 MLX·llama.cpp GPU·CPU 순서이고, 학습은 고정 MLX/PyTorch 학습 family만 사용한다. 같은 CUDA 장치라도 llama.cpp 추론과 PyTorch 학습은 `(runtime.name, backend)`로 구분하며 서로 덮어쓰지 않는다. 대상마다 정확한 형식의 모델만 후보가 된다(MLX: `mlx`, llama.cpp: `gguf`, PyTorch: `safetensors-snapshot`). 두 snapshot 형식은 각자의 고정 manifest canonical digest·크기·source가 맞지 않으면 추천·계획·배정에서 제외한다.

- CPU 대상: CPU가 참조하는 실행 환경 RAM pool(`system_ram` 또는 Apple·GB10의 `shared_system`)의 관측 가용량.
- GPU 대상: `device_id`=GPU 장치 id, `memory_pool_id`=그 GPU의 pool(`dedicated_vram`, 또는 실행 환경의 `shared_system`), `runtime_backend`, `gpu_vendor`(관측값), `device_kind`(관측값이 없으면 Apple+`shared_system`은 `soc`, `dedicated_vram`은 `discrete`; 모델명으로 추정하지 않음). 관측된 GPU 모델이 정확히 `NVIDIA GB10`이고 linux/aarch64일 때만 `verified_platform="dgx-spark"`를 붙인다. 예산은 pool 가용량에서 예약량을 뺀 값이며, 장치의 `addressable_memory_limit_bytes`가 관측되면 그 값과의 최솟값이다.
- MLX 대상: GPU 대상과 같은 장치·pool·예산을 쓰고, MLX는 Apple GPU에서 Metal로 실행되므로 REC-08 Target의 `runtime_backend`는 `metal`(REC-06 `apple-metal`), Option은 `runner`="mlx-native", `backend`="mlx", `accelerator`="metal"이다.
- GPU pool이 없거나 하나로 정해지지 않음(`gpu_memory_pool_unresolved`), 가용량 미관측(`gpu_available_bytes_unknown`), REC-06 플랫폼 불일치(`no_platform_profile`), 해당 backend의 근거 option 없음(`no_option_evidence`), REC-07 runner 없음(`no_rec07_runner`)이면 그 GPU 대상은 건너뛰고 이유를 기록한다. CPU 추천은 그대로 진행한다.

대상별 결과를 합칠 때 ready 대상이 하나라도 있으면 GPU 대상의 순위 다음에 CPU 대상의 순위를 이어 `selected`/`alternatives`를 만든다. ready가 없으면 needs_information 누락 필드를 합치고, 그것도 없으면 no_candidates다. 예약량 정책·플랫폼 관측이 없으면 대상과 무관하게 `needs_information`이다. 서버는 `engine_decision.rec08.targets[]`에 대상마다 런타임·장치·pool·상태(selected/needs_information/skipped)·이유·선택기 요청·근거 스냅샷·trace를 보존하고, 후보별 전체 `Lease.runtime`은 `runtimes`에 저장한다. 테스트에서는 실제 선택기와 PostgreSQL을 사용하고, 진단 보고서·정책·모델 지원 근거와 Agent 이벤트는 테스트 데이터로 제공한다.

데모 환경의 운영값과 모델별 지원 근거는 REC·HW 확인이 필요하다. API 컨테이너에 선택기와 REC-06 계약을 함께 설치하는 작업은 인프라에서 맡는다.

서버 생성 계획의 digest는 구조화한 모델·런타임 메타데이터를 포함한다. 기존 agent 계획의 digest 계산은 호환된다. 기존 agent 계획 생성 API는 agent 전용이며, 구조화 artifact가 없는 그 계획의 작업은 추천 snapshot의 후보 런타임으로 배정한다. 후보별 런타임이 저장되지 않은 이전 추천은 계획 생성·작업 배정에서 409이고, 이전 형식의 ready 응답 조회도 409다. 새 추천을 요청한다.

## 수동 입력 미리보기 (`snapshot_id`)

`POST /api/v1/hardware-snapshots`로 만든 사용자 보고 사양(`hardware_snapshots.py`)을 `snapshot_id`로 보내면 실행할 수 없는 미리보기 추천을 받는다.

- os·architecture·ram_total_bytes 중 하나라도 null(미확인)이면 엔진과 실시간 검색을 호출하지 않고 `needs_information`과 정확한 필드명을 돌려준다. 미확인을 0이나 기본값으로 채우지 않는다.
- 모두 있으면 값을 HW-01 `status: "reported"` 사실로 만든 `report_kind: "user_report"` 보고서를 만든다. 런타임 선택과 REC-08은 관측값만 읽으므로 이 미리보기에서만 `reported`를 가상 호스트의 값으로 읽어 같은 선택기를 실행한다. 추천 snapshot의 `preview_report`는 `reported` 그대로 저장한다.
- 가정: 가용 메모리 = 입력한 총 RAM(실제보다 낙관적일 수 있음), macOS/aarch64 = Apple GPU·통합 메모리. 다른 GPU는 VRAM 입력이 없어 평가하지 않고 CPU 대상만 계산한다. CPU 모델이 없으므로 특정 CPU에 묶인 실측 option은 제외된다. Windows 고유 런타임 프로필은 없어 `no_candidates`이며 WSL은 Linux로 입력한다. 각 가정은 응답 `notices`에 적는다.
- 추천 행은 host_id/report_id가 NULL이다. 계획 생성은 404, `installation_plans` 트리거는 `plan snapshot mismatch`, job 생성은 계획·동의 불일치로 거부된다. 실행하려면 에이전트를 연결해 진단한 뒤 그 보고서로 다시 추천받는다.
- 검사: `backend/tests/test_hardware_snapshots_database.py`(실제 PostgreSQL·REC-08 선택기, 테스트 전용 근거). Compose 스택에서 web 입구로 확인한 응답(입력값은 사용자 보고 테스트 값이며 장비 관측이 아님): `docs/evidence/snapshot/MANUAL_PREVIEW_COMPOSE.json`.

## 측정하지 않은 모델의 추정 (C8, `evidence`)

`REC08_CPU_INPUTS`의 선택 `estimators`(`estimate-v1`, `tools/build_rec08_cpu_inputs.py`가 같은 HW-05 증적에서 맞춤; 식과 leave-one-out 검증은 `docs/evidence/hw05/MODEL_MATRIX.ko.md`)가 있으면, 대상 런타임 형식의 활성 카탈로그 모델 중 C6 `architecture`(`parameters`, `layers`, `kv_heads`, `head_dim`, `context_length`, `bits_per_weight`)가 있고 그 플랫폼·`backend`의 REC08 option이 하나도 없는 모델에 option을 만든다(`recommendation_adapter.synthesize`). 실측 option이 있는 모델은 그 플랫폼·런타임에서 항상 실측만 쓴다. 이 런타임의 실측 option이 없는 플랫폼에는 만들지 않는다.

- 문맥: 2048/8192/16384/32768 중 모델 기본 문맥(최대 32768) 이하. `max_context_tokens`도 같은 상한.
- 메모리: `memory["<platform_id>/<backend>"]` 식(파일 크기 → 필요량 + KV 바이트/토큰 × 문맥, KV = 2 × layers × kv_heads × head_dim × 2) × 1.2를 0.5 GiB로 올린 값, `memory_confidence: low`.
- 속도: 그 플랫폼 장비 계열의 속도 실측이 있으면(`speed["<platform_id>/<backend>"]`) 실측과 **같은 비교군**의 tok/s, `estimated: true`. 실측 option에도 속도가 없는 플랫폼(NVIDIA 외장 GPU)은 없다.
- 품질: 파라미터 수의 로그 추세로 계산한 정답률(실측과 같은 평가 비교군), `estimated: true`. Qwen3 실측으로 맞춘 추세라 다른 계열에는 검증되지 않은 추정이다.
- 근거: `platform_conditions`·유효기간은 그 플랫폼·런타임의 실측 option을 그대로 쓰고 모델의 Hugging Face URL(없으면 `source`)을 더한다. speculative는 붙이지 않는다. 대상에 추정 option이 섞이면 `quality_rank`/`speed_rank`를 그 대상의 모든 모델에 대해 생성기와 같은 규칙(파일 크기 내림/오름)으로 다시 매긴다.

실측값과 추정값은 같은 단위·비교군이면 함께 정렬된다. 추천 응답의 모든 후보에는 `evidence: {memory: "measured"|"estimated", memory_basis: "measured"|"extrapolated"|"borrowed"|"fitted"|null, speed: "measured"|"estimated"|null, quality: …}`가 있고(값이 없으면 null, 추정 도입 전에 저장된 추천은 `evidence` 자체가 null, 출처 구분 전에 저장된 추천은 `memory_basis`가 null), reasons는 추정값을 쓴 경우 그 사실을 밝힌다. 대상별 근거 출처는 `engine_decision.rec08.targets[].evidence`에 보존한다.

**메모리 출처(`memory_basis`).** inputs의 각 option은 생성기가 정한 `memory_basis`와 `source_context_tokens`(예산을 잡은 실측 실행의 문맥)를 가진다. `measured`는 그 장비 계열이 그 문맥에서 직접 잰 값이고, `extrapolated`는 같은 계열의 더 짧은 문맥 실측에 KV 증가분을 더한 값(예: nvidia-spark·qwen3-0-6b·16384 = 8192 실측 + KV), `borrowed`는 다른 장비 계열의 실측(예: RTX가 재지 않은 모델의 Spark 버퍼)이며, 어댑터가 만든 C8 option은 `fitted`다. `measured`만 `evidence.memory="measured"`이고 나머지는 `estimated`이며, 선택기 reasons에 외삽·차용 사유가 한국어로 붙는다(웹 배지 `메모리 외삽 추정`/`메모리 타 장비 실측 차용 추정`). 어댑터는 `extrapolated`에 더 작은 `source_context_tokens`, `borrowed`에 속도 없음, 학습 option에 `measured`를 요구한다. 속도는 외삽 option에서도 같은 프롬프트·생성 토큰 수로 같은 모델을 잰 `source_context_tokens` 실행의 실측이므로 `measured`로 남는다.

**계산기 정책.** 후보마다 REC-02/03/04 계산 결과(`trace.calculators`)를 선택기 `Option.calculator`(`status`, 계산기가 fits/does_not_fit로 평가했을 때만 대상 pool의 `required_bytes`)로 넘긴다. `rec08_selector.calculator_policy`: (1) `measured` 예산은 계산기 값으로 바꾸거나 제외하지 않는다. (2) 비실측 예산은 평가된 필요량이 선택 예산(가용량−예약량, GPU는 주소 가능 한도와의 최솟값)을 넘으면 `calculator_exceeds_budget`으로 제외한다(경계 포함: 같으면 통과). (3) 평가된 값이 option 예산과 ±25%(`CALCULATOR_TOLERANCE`)를 넘게 다르면 어느 출처든 reasons에 밝힌다. (4) needs_information·unsupported·invalid_request·not_applicable은 숫자를 만들지 않으며, 비실측 후보에는 교차검증하지 못했다는 사유만 붙인다. 후보 ID는 계산 결과에 의존하지 않고, 같은 입력은 같은 결과다. 현재 카탈로그 레코드에는 tensor layout·allocation profile이 없어 실제 계산기는 needs_information이므로 이 규칙은 아직 선택을 바꾸지 않는다(정책은 테스트에서 평가된 결과로 검증). 정확도 재현은 [`recommendation/README.md`](../recommendation/README.md#추천-정확도-평가-rec-05)를 참고한다.

`recommendation_adapter.estimate_record(record, report, context_length)`는 가져오기 전 미리보기(C7·C10)용 순수 함수다. 보고서의 런타임 중 레코드 형식을 실행하고 추정식·실측 option이 있는 첫 런타임(GPU 먼저)에서 `{context_length, memory_bytes, generation_tokens_per_second|null, quality_score|null, platform_id, backend}`를 돌려주고, 적용할 수 없으면 None이다. 같은 입력이면 추천이 만드는 추정 option과 같은 값이다.

## 이 PC 실측 속도 (`observed_performance`)

추천 응답(`POST /api/v1/recommendations`, `GET /api/v1/recommendations/{id}`)의 모든 후보에는 `observed_performance`가 있다. 값은 null 또는 `{generation_tokens_per_second, prompt_tokens_per_second|null, job_id, measured_at}`이며, 응답할 때 저장된 작업 로그에서 계산한다(`host_performance.py`). 추천 snapshot·plan digest·순위에는 들어가지 않는다(snapshot에 저장하는 응답에서는 제거한다). 같은 키의 POST 재전송은 처음 응답을 그대로 재생한다.

- 대상: 추천의 호스트에서 같은 소유자의 작업 중 결과가 `succeeded`이거나, 대화 모드 작업이 `cancelled`(소유자의 대화 종료)로 끝났고 `Performance:` 로그가 있는 것. 단일 실행의 cancelled·failed·timed_out은 제외한다. 수동 입력(snapshot) 추천은 호스트가 없어 항상 null이다.
- 일치 조건: 정규화한 전체 Configuration과 실제 log lease의 runtime profile/backend, 동의한 draft ID·revision·token 수가 후보 snapshot과 같아야 한다. `Performance:` 줄의 backend와 speculative 표기도 동의한 실행과 일치해야 한다. 다른 batch·quantization·backend version·profile 또는 draft 여부의 측정은 붙이지 않는다. 생성 속도가 양의 유한 숫자가 아니면 제외하고 입력 처리 속도가 unknown이면 null이다.

draft를 사용할 수 없어 제외한 option은 그 draft 실행에서 잰 속도를 넘기지 않는다. 유지한 메모리 상한은 다른 실행 설정에서 차용한 보수적 추정(borrowed/estimated)으로 표시하고 `speculative_dropped`에 이유를 남긴다. 기존 타 장비 차용과 이 경우를 소비자가 구분할 때는 해당 trace도 확인한다. 이 표시 변경은 REC 역할의 독립 검토 대상이다.
- 가장 최근 결과(`job_results.created_at`, 같은 작업은 마지막 `Performance:` 줄)를 쓰며, `measured_at`은 그 결과의 서버 저장 시각(UTC)이다.

## 목적별 실시간 추천 (C11)

`RecommendationCreate`의 `purpose`는 `chat_ko`(기본), `chat`, `coding`, `reasoning`, `docs`이고 `live_search`는 기본 true다. 위의 기본 엔진 순서는 비교 가능한 실측이 없을 때의 선호다. 같은 HW-05 장비·프롬프트·생성 토큰 수의 tok/s가 있으면 speed 우선순위는 실제 속도를 엔진 사이에서도 비교하며, quality는 같은 모델·문맥의 엔진 중 실측이 빠른 것을 먼저 둔다. MLX가 항상 더 빠르다는 가정은 하지 않는다.

검색은 형식별 `trendingScore`와 다운로드 전역 상위 80개씩을 한 번씩 조회한 다음 허용 게시자만 엄격히 필터링한다(Apple의 MLX+GGUF는 총 4회 목록 요청). Apple은 실행 가능한 MLX를 먼저, 이후 GGUF를 찾는다. 목적 쿼리는 대화/문서 `instruct`, 코딩 `coder`, 추론 `reasoning`이다. 형식마다 최대 6개 저장소를 확인하는 제한 표본이며 모든 허용 게시자의 완전 탐색이 아니다.

메타데이터는 요청 안에서 공유한다. 느린 datasets-server SQL/filter 대신 공식 archived leaderboard의 고정 revision Parquet(현재 약 1.1MB, 상한 4MiB)을 한 번 받아 LFS SHA256 검증 후 로컬 DuckDB로 조회한다(1 thread, 메모리 64MB, 매개변수화한 로컬 파일 조회만 허용, 확장 자동 설치·로드 비활성). 수치 없는 모델은 큰 토크나이저/GGUF 파일을 읽기 전에 제외한다. 수치가 확인된 새 레코드는 동일한 라이선스·아키텍처·파일 해시 검증 후 자동 등록하므로 바로 설치 계획을 만들 수 있다. 기존 수동 검색/가져오기 API는 유지한다.

모든 후보는 `source: curated|live`, `metrics[]`, `purpose_score`를 포함한다. metric은 `{benchmark,value(0..1),source,url,comparison_group}`이다. `source`는 정확한 파일의 자체 실측 `measured`, 같은 평가 하네스의 HF Open LLM Leaderboard v2 행 `leaderboard`, 모델 카드의 자기보고 표 `model_card`를 구별한다. 자체 실측의 `global_mmlu_ko_en`은 한국어만의 정확도가 아니라 ko200+en200 혼합 정확도다. 출처나 평가 조건이 다른 수치를 하나의 평균에 섞지 않는다. leaderboard는 base repo가 정확히 일치하는 Original·unflagged·unmerged 행에서 bf16을 우선하고 없으면 fp16을 사용하며, 같은 정밀도의 최신 제출일에 행이 둘 이상이면 모호하므로 제외한다. Raw 정확도(0..1)와 보정 점수(0..100)는 별도 비교군이고 정밀도가 달라도 비교군이 다르다. 보관된 과거 평가이므로 최신 revision/양자화 파일의 재측정으로 해석하면 안 된다.

카드 파서는 알려진 벤치마크의 숫자와 해당 모델 이름이 정확히 대응하는 행/열만 읽는다. 이미지·산문·코드·추정 컬럼·중복 셀·스케일 불명확한 0..1 숫자는 읽지 않는다. HumanEval+와 HumanEval, GPQA Diamond와 GPQA 등 변형을 합치지 않는다. 표마다 별도 비교군이므로 서로 다른 카드/표의 실험 설정을 같다고 가정하지 않는다. base_model은 허용 게시자의 단일 repo ID만 허용하며 링크나 remote code를 실행하지 않는다.

목적 점수는 해당 비교군에서 확인한 벤치마크만으로 가중 평균한다. 가중치는 다음과 같으며 누락된 항목은 분모에서도 제외한다. `purpose_score.benchmarks`는 실제 범위다. 없는 수치를 0점이나 목적 적합도로 만들어 채우지 않는다.

| 목적 | 벤치마크: 가중치 |
| --- | --- |
| chat | IFEval:3, MMLU-PRO:2, BBH:2 |
| chat_ko | chat 항목 + KMMLU:3, 자체 Global-MMLU ko+en:3 |
| coding | HumanEval:3, MBPP:2, LiveCodeBench:3, BBH:1 |
| reasoning | MATH Lvl 5:3, GPQA:3, GSM8K:2, MATH:2 |
| docs | IFEval:3, MUSR:2, MMLU-PRO:2 |

quality 정렬은 출처·설정·실제 벤치마크 범위가 모두 같은 비교군 중 가장 많은 모델을 포함한 군을 우선한다(동률: 자체 실측, leaderboard, 카드 순). 다른 군은 그 점수와 직접 비교하지 않고 기존 REC-08 품질 근거/추정 순서를 유지한다. 관련 벤치마크가 없으면 `purpose_score:null`일 수 있다. 성능 수치 자체가 없으면 `no_performance_figures`로 제외한다. 다른 목적의 자체 실측만 있더라도 수치 보유 모델로는 남지만, 그 수치를 코딩/추론 점수로 바꾸지는 않는다.

응답의 `exclusions`는 `{model_id|null,repo|null,reason,backend|null,detail|null}`이고, `notices`는 사용자에게 보여 줄 안내다. `live_search`는 `{status:completed|disabled|unavailable,formats,fetched_at|null,message|null}`로 검색 범위와 장애를 드러낸다. HF 장애/요청 기한 초과 때 부분 등록 없이 자체 실측 모델만 사용한다. 토큰은 선택 `HF_TOKEN`이며 가입/발급/서버 재시작 절차는 [`config/README.ko.md`](../config/README.ko.md)에 있다. 비교를 위한 사용자 PC 추론은 하지 않는다.

### 수집과 DB 잠금의 경계

추론 추천은 짧은 사전 트랜잭션에서 기존 멱등 응답을 확인하고 소유한 최신 보고서·활성 카탈로그를 캡처한 뒤 트랜잭션을 닫는다. HF 검색·모델 카드·archive·파일 헤더 수집은 DB connection이나 host/user 잠금을 보유하지 않은 상태에서 실행한다. 25초 수집 기한과 출처/체크섬 검증은 그대로다. 따라서 수집 중에도 runner의 진단 polling과 heartbeat를 처리할 수 있다.

수집 후 짧은 최종 트랜잭션에서 활성 사용자·호스트 소유권·최신 보고서의 동일성과 신선도·카탈로그 동일성·멱등 키를 다시 확인한 다음, 발견 모델 등록과 추천 snapshot/응답 저장을 한 번에 commit한다. 보고서 또는 카탈로그가 바뀌면 409이며 새 모델·추천·멱등 응답을 부분 저장하지 않는다. 실패를 피하려고 보고서 검증이나 잠금 timeout을 완화하지 않는다.

완료된 동일 키의 재요청은 HF를 재조회하지 않고 저장된 응답을 재생한다. 수집 중 겹친 요청은 최종 쓰기에서 기존 멱등성 경로로 직렬화하므로 동일 키로 중복 import/snapshot을 commit하지 않는다. 학습 추천은 원격 수집이 없는 기존 실측 전용 경로를 유지한다. 동시성 회귀검사 경로는 `backend/tests/test_recommendations_api_database.py`의 Event 기반 runner poll/heartbeat 및 보고서·카탈로그 변경 검사다.

## 대화 문맥과 샘플링 (C12)

대화 목적은 먼저 최소 16,384 토큰을 요구하고 실제 메모리 예산에 맞지 않으면 최소 8,192를 재평가한다. 이마저 불가능하면 사용자가 명시한 최솟값(미지정이면 2,048)까지 낮출 수 있지만 `notices`에 짧은 대화만 가능하고 긴 대화는 지원되지 않음을 명시한다. 명시한 최솟값보다 낮추지 않는다. 자원 부족을 숨기거나 작은 모델을 일괄 거절하지 않는다. 문맥은 메모리·모델 native limit·근거 옵션을 통과한 실제 후보 값이다.

`JobInput.max_tokens` 기본값은 1,024이며 대화에서는 처음 입력과 후속 메시지 모두 문맥의 1/4 이하로 제한한다. `generation_defaults`는 모델의 공식 generation_config 또는 허용 base repo에서 읽은 데이터다. Qwen3 비생각 모드는 카드의 0.7/0.8/20/0을 쓴다. 잘못되거나 미지원인 선택 설정은 생략하며 top_k=0, 양수 repetition_penalty(1 미만 포함)는 보존한다. 공식 설정이 없으면 `generation_defaults:null`과 이유에서 런타임 기본 프리셋임을 표시한다. 이를 모델별 '최적' 설정이나 품질 검증으로 표현하지 않는다.
