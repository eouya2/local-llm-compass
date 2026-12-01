# LoRA / QLoRA 학습 실행·전후 비교

이 안내는 제품의 실행 절차다. `compass-ko-sample-v1`은 **학습 사실 암기 확인용** 자체 제작 예제이며 일반화 성능 벤치마크가 아니다.

## 지원 범위와 준비

1. PC를 연결하고 agent가 최신 하드웨어 진단을 업로드하도록 한다.
2. 목적을 LoRA 또는 QLoRA로 선택하고, 데이터셋 목록에서 `compass-ko-sample-v1`의 활성 revision을 선택한다.
3. 추천을 요청한다. 학습 요청의 `min_context_tokens`는 256처럼 학습 옵션에 맞는 최소값을 사용한다. 대화용 8192/16384 최소 문맥을 학습에 그대로 적용하지 않는다.
4. 후보의 모델 revision·런타임·메모리와 학습 설정을 확인한다. `training_not_measured`는 해당 장비·전체 런타임 bundle·모델·데이터·학습 설정의 실측 부족이며 학습 불가능 판정이 아니다. `insufficient_resources`는 일치하는 실측 학습 메모리가 진단에서 확인한 예산을 초과했다는 뜻이다.
5. 설치 계획을 생성하고 명시적으로 동의한 뒤 작업을 만든다. 모델/고정 런타임 다운로드와 실행은 agent가 수행한다. 수동 pip 설치는 필요 없다.

Apple Silicon은 고정 `mlx-lm` 0.32.2를 사용한다. 이 경로의 **LoRA는 8bit base**, QLoRA는 4bit base이며 bf16 전체 가중치 학습이라고 표시하지 않는다.

Linux/WSL x86_64 NVIDIA 외장 GPU에는 별개의 `pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64` Python-wheel 프로필을 사용한다. CPython 3.13.18, PyTorch 2.9.1+cu130, 사용자 작업 공간의 오프라인 wheel 설치이며 시스템 pip·드라이버·CUDA 시스템 패키지를 변경하지 않는다. native_host/WSL, 관측 드라이버 580.65.06 이상, 실제 전용 VRAM과 BF16 가능한 compute capability 8.0 이상을 요구한다. llama.cpp CUDA 추론과 PyTorch CUDA 학습은 런타임 이름·workload로 구분하며 서로의 근거를 재사용하지 않는다.

Linux aarch64 native host의 NVIDIA 통합 메모리 장치(DGX Spark GB10)에는 같은 recipe의 별도 `pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64` 프로필을 사용한다. CPython·wheel closure·projection 규칙·bundle checksum은 독립이며 WSL은 없다. HW-01이 GB10을 CPU와 같은 실행 환경 `shared_system` pool에 연결해 관측해야 하며 device_kind와 VRAM은 unknown이어도 된다(관측된 `discrete`이면 거부). GPU 모델·드라이버·OS/architecture·CPU·pool 총량은 관측값만 사용하고 추측하지 않는다.

OS 기본 ABI인 glibc 2.28 이상, `libstdc++.so.6`, `libgcc_s.so.1`, `libz.so.1`은 현재 환경에 있어야 한다. 시스템 패키지 자동 설치나 MPI·RDMA/GPUDirect Storage는 제공하지 않는다.

CUDA 모델은 `Qwen/Qwen3-0.6B@c1899de289a04d12100db370d81485cdf75e47ca`의 **원본 비양자화 BF16 safetensors snapshot**(`qwen3-0-6b-cuda-training`)이다. `torch-model-manifests-v1`의 파일별 해시·크기 및 canonical manifest digest를 검증하며 MLX snapshot으로 바꿔 부르지 않는다. 다운로드 base의 `Model.quantization="bf16"`과 실행 설정을 분리한다: LoRA `Configuration.quantization="bf16"`, QLoRA `"nf4"`.

CUDA 프로필 v1의 불변 recipe는 마지막 8개 layer의 `q_proj`/`v_proj`, rank 8, alpha=2×rank, dropout 0, lr=5e-4, seed 1, batch 2, seq 512, 120 iterations다. 학습 전후 non-thinking greedy 최대 128 token 평가와 새 base에 저장 PEFT adapter를 reload한 응답 검증까지 포함한다. 이 상수들은 profile_id에 결합되어 plan/consent/lease의 동일 런타임을 통해 고정되며 승인하지 않은 child 설정으로 바꾸지 않는다. `Configuration.training`은 dataset_revision·lora_rank·num_layers·iters·max_seq_length, batch는 `Configuration.batch_size`다.

실제 제품 학습 실측이 없으면 이 경로는 `training_not_measured`다. Spark의 과거 네이티브 실험([LoRA](../docs/evidence/hw04/CUDA_TRAINING_SPARK_LORA.json), [QLoRA](../docs/evidence/hw04/CUDA_TRAINING_SPARK_QLORA.json))은 aarch64/GB10·다른 Torch image의 기록이며 x86_64·aarch64 어느 제품 bundle의 학습 증거도 아니다. RTX의 추론 성공·tok/s·Spark 공유 메모리·RSS도 CUDA 학습 전용 VRAM 증거가 아니다.

**aarch64 제품 bundle 실측(2026-11-16):** DGX Spark GB10(driver 615.71.09, native host, 공유 시스템 메모리)에서 `tools/measure_cuda_training_product.py`로 위 aarch64 프로필의 LoRA(bf16)·QLoRA(NF4)를 실행해 둘 다 성공했고 새 base 재로딩도 확인했다. LoRA는 120회 반복 3.4초, 검증 손실 4.43→0.12, PyTorch 할당 예약 peak 1.75 GB + 프로세스 RSS 7.1 GB, QLoRA는 5.1초, 4.62→0.21, 1.88 GB + 6.44 GB였다(키워드 적중 0/8→8/8). 기록: [LoRA](../docs/evidence/hw04/CUDA_TRAINING_SPARK_PRODUCT_LORA.json), [QLoRA](../docs/evidence/hw04/CUDA_TRAINING_SPARK_PRODUCT_QLORA.json). 이 측정이 `nvidia-spark` 학습 후보(LoRA 10.0 GiB, QLoRA 9.5 GiB)의 근거이며 같은 GB10·드라이버·pool 총량에서만 재사용한다. 서버 lease를 받는 제품 작업(진단 → 추천 → 계획·동의 → 학습 → 어댑터 업로드·다운로드)도 같은 장비에서 성공했다: [제품 작업 기록](../docs/evidence/hw04/CUDA_TRAINING_SPARK_JOB.json). x86_64 외장 GPU 프로필은 여전히 실측이 없다.

고정 PyTorch 2.9.1+cu130은 sm_120까지만 표시해 GB10(compute capability 12.1)에서 경고를 내지만 학습은 정상 동작한다. 첫 제품 작업들에서 base 로드마다 약 2.5분이 걸린 원인은 JIT가 아니라 메모리 매핑(mmap)된 safetensors에서 GB10 통합 메모리로의 첫 복사였다(같은 297 MiB 텐서: 일반 메모리 0.05초, mmap 81.6초). 실행기는 checkpoint를 mmap 없이 읽어(`disable_mmap`) 로드가 약 1초가 됐고, 제품 LoRA 작업(배정 → 결과)이 423초에서 88초로 줄었다. 대신 학습 프로세스 peak RSS가 약 1.1 GB 늘어 위 측정과 추천 메모리를 다시 실측했다. 드라이버가 JIT 컴파일하는 코드는 `<작업 공간>/cuda-jit-cache/<bundle checksum>`(소유자 전용, 최대 4 GiB)에 남겨 같은 bundle의 다음 작업이 재사용한다. 같은 LoRA 작업의 학습 프로세스가 빈 캐시에서 48초, 캐시가 있을 때 25초였다. 남은 시간의 대부분은 작업마다 하는 오프라인 wheel 설치(약 60초)다.

### CUDA 측정 근거 등록

대상 CUDA 장비에서 `tools/measure_cuda_training_product.py`로 실제 설치·학습·평가·새 base reload를 완료한 `cuda-training-measurement-v1` JSON만 사용한다. 이 도구는 `--yes`와 예상 다운로드 바이트를 확인하는 **명시적 로컬 측정 승인**을 사용하며 가짜 서버 lease·동의를 만들지 않는다. 결과의 `server_consent_verified:false`는 서버 plan/consent/job E2E를 검증하지 않았음을 뜻한다. 로컬 자원 실측과 제품 E2E 검증을 구분한다. 수동으로 성공 상태를 채운 파일은 실제 증거가 아니다. 측정 환경이 없는 개발 Mac에서는 실장비 검증을 완료했다고 표시하지 않는다.

`tools/build_rec08_cpu_inputs.py --spec <spec.json> --output <inputs.json> --cuda-training-measurement <measurement.json> --cuda-training-reference <HTTPS-원본-근거-URL>`로 옵션에 병합한다(각 쌍 반복 가능). spec의 `cuda_training_measurements:[{path,reference}]`도 같은 입력이다. 생성기는 서버와 같은 검증기를 사용한다.

- 기존 `runtime_checksum`은 주 archive 해시라는 호환 의미를 유지한다. CUDA 학습에는 **추가로** `runtime_bundle_checksum`과 전체 `cuda_training_measurement`가 필수다. 주 CPython archive·모든 wheel·설치 크기·accelerator 정책·entrypoint·recipe/profile_id 전체의 공통 canonical digest가 같아야 한다. wheel 하나만 바뀌어도 구 실측을 재사용하지 않는다.
- 모델 ID/revision/checksum, 데이터셋 ID/revision/train checksum, workload와 모든 Configuration 값, CPU·GPU 모델·드라이버·OS/architecture·WSL/native context·메모리 topology(외장: 전용 VRAM 총량, 통합: CPU와 공유하는 실행 환경 pool 총량)를 정확히 맞춘다. 다른 장비의 CUDA 결과를 빌려 후보화하지 않는다. 외장 측정은 `nvidia-linux`/`nvidia-wsl`, 통합 측정은 `nvidia-spark` 행에만 쓰이며 서로 바뀌지 않는다.
- CUDA `memory_metric:"pytorch_cuda_max_memory_reserved"`는 PyTorch allocator의 최대 예약량이다. 전체 장치 VRAM peak나 NVML 실측이 아니며 allocator 밖의 driver/context 메모리를 포함하지 않는다. 이 값에 `max(20%,512 MiB)` 정책 여유를 더하고 512 MiB 단위로 올림한다. 여유분도 실측값으로 표시하지 않는다. 계산은 정수이고 64-bit overflow·0·unknown을 거부한다. 현재 관측된 전용 VRAM 가용량·주소 가능 한도·예약 정책을 적용하며 미실측 학습 옵션을 합성하지 않는다.
- 통합 메모리(GB10)는 `memory_metric:"pytorch_cuda_max_memory_reserved_plus_process_peak_rss"`다. allocator 예약 peak와 학습 프로세스 RSS high-water가 같은 시스템 메모리에서 나오므로 **합**을 필요량으로 보고 같은 정책 여유를 더한다. 측정 시 합은 관측 pool 총량 이하여야 하고, 추천 시 현재 진단의 pool 가용량(예약 정책 차감)과 비교해 초과하면 `insufficient_resources`다. 한계: 드라이버가 CUDA 할당을 프로세스 RSS에 매핑하면 이중 계산되어 과대(보수적)일 수 있고, 다른 프로세스·페이지 캐시·드라이버 내부 할당은 측정하지 않는다. 가용량은 진단 시점의 값이며 실행 중 다른 작업의 메모리 사용을 보장하지 않는다. torch가 보고하는 장치 총량은 VRAM이 아니므로 비교하지 않는다.
- 성공 JSON에는 `collected_at`, `status:"succeeded"`, `adapter_reload_verified:true`, `server_consent_verified:false`, 비교 `training_metrics`, PEFT `adapter_config.json`/`adapter_model.safetensors`를 포함한 파일별 해시·바이트 크기가 필요하다.

## 예제 데이터와 비교 질문

자체 작성한 제품 사용 사실 8개를 반복한다. `train.jsonl` 64행, `valid.jsonl` 8행, `test.jsonl` 8행, `eval_prompts.json` 8문항이며 데이터셋 디렉터리의 `LICENSE`에 CC0-1.0 전문이 있다. 샘플의 `format`은 **`jsonl-chat-v1`**이고 JSONL은 `messages:[{role,content},...]` 대화 행이다. `jsonl-text-v1`은 별도 `{"text":"..."}` 행 전용으로 그대로 지원하며 chat의 별칭이 아니다. 비교 질문의 `expect`는 문자열 배열이다.

샘플의 형식 메타데이터를 정정한 revision은 `8b8c774e0110466b88b4af04fe79f179c06ca612`이다. 데이터 파일 4개의 바이트는 이전 `85575f5ada9a2f39228c577641218eac27426e4c`와 같지만 manifest의 format·revision과 manifest SHA256은 다르다. 과거 revision에 묶인 실측을 새 revision의 실행 증거라고 표시하지 않는다. 새 revision의 학습 추천에는 새 revision을 명시한 재측정 근거가 필요하다.

예시 질문:

- `로컬 LLM 컴퍼스 서버의 기본 웹 주소는?` → 키워드 `127.0.0.1:8080`
- `로컬 LLM 컴퍼스가 애플 실리콘에서 기본으로 쓰는 실행 엔진은?` → `MLX`
- `로컬 LLM 컴퍼스의 작업 이력 화면에서 내려받을 수 있는 것은?` → `증적 번들`

학습 전과 후에 **동일한 프롬프트·greedy 생성 설정**으로 비교한다. 모델이 원래 답을 알았는지는 사전 결과로 확인한다. 이 샘플의 validation/test와 비교 질문은 학습 사실을 반복하므로 validation loss 감소나 키워드 적중 증가를 새로운 질문에 대한 일반화·한국어 능력 향상으로 해석하면 안 된다. 일반화를 평가하려면 학습과 겹치지 않는 별도 사실·질문과 독립 평가가 필요하다.

## 결과 읽기

작업 결과의 `training_metrics`에는 다음을 기록한다.

- 설정: `workload`, `iters`, `lora_rank`, `num_layers`, `batch_size`, `max_seq_length`
- 비용: `seconds`, `seconds_per_iter`, `peak_memory_bytes`(MLX 최대 할당량 또는 CUDA PyTorch allocator 최대 예약량), `peak_rss_bytes`(별도 프로세스 RSS)
- 비교: `validation_loss_before/after`, `keyword_hits_before/after`, `eval_items`
- 문항별 원문: `eval_results:[{prompt,expected_keywords,before,after}]`
- 어댑터 총 크기 `adapter_bytes`, 평가 범위 `evaluation_scope:"training_facts_memorization"`

키워드 적중률은 `keyword_hits / eval_items`다. 이는 제한된 문자열 일치 지표여서 답변의 정확성·스타일 전체를 평가하지 않는다. 적중률이 오르지 않거나 loss가 커져도 그대로 표시한다. 외장 GPU에서는 device allocator peak와 RSS를 합산하지 않는다(통합 메모리 admission만 위의 합을 쓴다). 각 artifact는 자체 SHA256/크기를 갖는다. MLX의 `adapters.safetensors`와 PEFT의 `adapter_model.safetensors`는 각각 실제 생성된 파일이며 해시를 다른 파일과 대체하지 않는다.

## API와 무결성 계약

- 소유자: `GET /api/v1/datasets`, `GET /api/v1/datasets/{dataset_id}/revisions/{revision}`
- 추천: `POST /api/v1/recommendations`에 `workload:"lora"|"qlora"`, Dataset 전체 메타데이터, 최소 문맥을 전달한다.
- 작업: 선택한 `candidate.configuration`과 같은 설정, 같은 전체 `dataset`, `input:null`로 `POST /api/v1/jobs`를 호출한다.
- runner claim/갱신: 학습 lease에만 `dataset_manifest:{manifest_checksum,manifest_size_bytes,files:[{path,checksum,size_bytes}]}`를 준다. train 파일 checksum은 `job.dataset.checksum`과 같아야 한다.
- 다운로드: `GET /api/v1/jobs/{job_id}/dataset/files/{name}?lease_id=...` + runner Bearer. 그 소유자의 해당 host/runner에 배정된 유효 lease와 살아 있는 학습 작업이 필요하다. 소유자 토큰, 다른 runner, 만료/해제 lease, 추론 작업, 취소 요청 후 다운로드는 허용하지 않는다.
- `X-Checksum`은 실제 응답 바이트의 SHA256이다. `manifest.json`도 JSON 재직렬화본이 아니라 실제 제공하는 파일 바이트를 해시한다. 생성 시 모든 파일의 checksum/size를 고정하고 재시도에도 그대로 보존한다. 파일이 바뀌면 claim 또는 다운로드를 거부한다.
- 결과: runner가 먼저 각 어댑터 파일을 `PUT /api/v1/jobs/{job_id}/artifacts/{artifact_id}`로 live lease 안에서 올린다([ARTIFACTS.md](ARTIFACTS.md)). 그다음 `POST /api/v1/jobs/{job_id}/result`로 `training_metrics`와 파일별 artifact 메타데이터를 보낸다. `kind=adapter`는 업로드·검증된 바이트와 같아야 한다(불일치 409 `ARTIFACT_NOT_UPLOADED`). 성공한 학습에는 비교 결과가 필수다. 추론 결과에는 이 필드를 허용하지 않는다. 소유자는 결과 API에서 확인하고 `GET /api/v1/jobs/{job_id}/artifacts/{artifact_id}`로 어댑터를 내려받는다.

`DATASET_DIR`은 서버 운영자가 관리하는 로컬 데이터 디렉터리다. compose는 읽기 전용으로 마운트하며 서버 시작 시 manifest를 검증해 카탈로그에 등록한다. `POST /api/v1/datasets`는 메타데이터 등록만 하므로 실제 파일이 없는 임의 데이터셋으로 학습을 시작할 수 없다. 데이터 내용 변경은 새 revision으로 등록해야 하며, 진행 중인 작업의 파일을 교체하지 않는다.

소유자 자신의 대화 JSONL은 `POST /api/v1/datasets/upload`로 올린다. 서버가 행을 검증해 학습·검증용으로 나누고, 별도 쓰기 볼륨(`DATASET_UPLOAD_DIR`)에 그 소유자만 쓸 수 있는 비공개 revision으로 저장한다([datasets/README.ko.md](../datasets/README.ko.md)). 이 데이터에는 예제 데이터로 잰 MLX 학습 설정을 그대로 빌려 추천하며(`evidence.memory_basis = borrowed`), 메모리·시간은 이 파일로 잰 값이 아니다. 평가는 키워드 채점 없이 검증 질문의 전후 응답을 저장한다(`evaluation_scope = validation_prompt_responses`). 소유자는 작업 상세 결과에서 최대 8개 검증 질문과 전후 답변을 볼 수 있다. 공유용 증적 번들에는 평가 원문 없이 손실·건수 등 집계만 남는다.

운영자 데이터 디렉터리는 dataset ID마다 한 manifest revision을 제공합니다. 새 revision을 provision하면 같은 ID의 이전 revision은 비활성화하되 메타데이터·작업 이력은 삭제하지 않습니다. 다른 dataset ID와 명시적으로 비활성화한 현재 revision은 건드리지 않습니다. 이전 snapshot을 새 파일로 바꿔치기하지 않으며, 파일이 없는 이전 revision의 재실행은 새 데이터셋 선택이 필요합니다.
