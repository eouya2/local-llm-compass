# LoRA / QLoRA 학습 실행·전후 비교

이 안내는 제품의 실행 절차다. `compass-ko-sample-v1`은 **학습 사실 암기 확인용** 자체 제작 예제이며 일반화 성능 벤치마크가 아니다.

## 지원 범위와 준비

1. PC를 연결하고 agent가 최신 하드웨어 진단을 업로드하도록 한다.
2. 목적을 LoRA 또는 QLoRA로 선택하고, 데이터셋 목록에서 `compass-ko-sample-v1`의 활성 revision을 선택한다.
3. 추천을 요청한다. 학습 요청의 `min_context_tokens`는 256처럼 학습 옵션에 맞는 최소값을 사용한다. 대화용 8192/16384 최소 문맥을 학습에 그대로 적용하지 않는다.
4. 후보의 모델 revision·런타임·메모리와 학습 설정을 확인한다. 후보가 없으면 이유를 읽는다. `training_not_measured`는 해당 조합의 학습 실측 부족, `training_runtime_unavailable`은 제품의 고정 학습 런타임·배정 계약 미연결이다. 프레임워크 자체가 CPU/CUDA 학습을 지원하지 않는다는 뜻이 아니다. `insufficient_resources`는 실측 학습 메모리가 진단에서 확인한 예산을 초과했다는 뜻이다.
5. 설치 계획을 생성하고 명시적으로 동의한 뒤 작업을 만든다. 모델/고정 런타임 다운로드와 실행은 agent가 수행한다. 수동 pip 설치는 필요 없다.

현재 제품 dispatch 경로는 Apple Silicon의 고정 `mlx-lm` 0.32.2 런타임이다. **LoRA는 양자화 8bit base**, QLoRA는 4bit base 위에 학습하는 설정이다. LoRA를 bf16 전체 가중치 학습이라고 표시하지 않는다. 추론 성공이나 추론 tok/s를 학습 가능 근거로 사용하지 않는다.

Spark에서는 별도로 네이티브 PyTorch/PEFT의 bf16 LoRA와 bitsandbytes NF4 QLoRA를 실행했고, 새 base에 저장 adapter를 재로딩해 greedy 응답 일치까지 확인했다([LoRA 기록](../docs/evidence/hw04/CUDA_TRAINING_SPARK_LORA.json), [QLoRA 기록](../docs/evidence/hw04/CUDA_TRAINING_SPARK_QLORA.json)). 이는 **제품의 CUDA 작업 배정 완료가 아니다**. 측정 image에는 배포 가능한 registry digest가 없고, 제품에는 safetensors·고정 CUDA 학습 runtime·plan/lease·취소/결과 dispatch 연결이 필요하다. 직접 재현 도구와 정확한 선행 조건은 [런타임 안내](../docs/RUNTIME_PROFILES.ko.md)를 따른다. CPU/CUDA 제품 경로의 제외 사유는 이 미연결과 자원 부족을 구분한다.

학습 설정은 실제 측정 옵션만 전달한다. `Configuration.training`은 `dataset_revision`, `lora_rank`, `num_layers`, `iters`, `max_seq_length`이며 배치 크기는 `Configuration.batch_size`다. 현재 경로는 명시적 rank 8, 8 layers, batch 2를 사용한다. 반복 수·시퀀스 길이도 선택된 실측 옵션을 따른다. UI에서 임의로 바꾼 설정을 조용히 무시하지 않고, 동의한 계획과 다르면 거부한다. 추론용 메모리 추정·생성 속도·추측 디코딩을 학습 후보에 재사용하지 않는다.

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
- 비용: `seconds`, `seconds_per_iter`, `peak_memory_bytes`(MLX 할당), `peak_rss_bytes`(프로세스 RSS)
- 비교: `validation_loss_before/after`, `keyword_hits_before/after`, `eval_items`
- 문항별 원문: `eval_results:[{prompt,expected_keywords,before,after}]`
- 어댑터 총 크기 `adapter_bytes`, 평가 범위 `evaluation_scope:"training_facts_memorization"`

키워드 적중률은 `keyword_hits / eval_items`로 읽는다. 이는 제한된 문자열 일치 지표여서 답변의 정확성·스타일 전체를 평가하지 않는다. 적중률이 오르지 않거나 loss가 커지는 결과도 그대로 표시하며 성공처럼 바꾸지 않는다. peak MLX 메모리와 RSS는 서로 다른 측정값이므로 합산하지 않는다. `artifacts`의 각 파일은 자체 SHA256과 자체 바이트 크기를 가진다. `adapter_config.json`과 `adapters.safetensors`의 해시는 서로 대체할 수 없다.

## API와 무결성 계약

- 소유자: `GET /api/v1/datasets`, `GET /api/v1/datasets/{dataset_id}/revisions/{revision}`
- 추천: `POST /api/v1/recommendations`에 `workload:"lora"|"qlora"`, Dataset 전체 메타데이터, 최소 문맥을 전달한다.
- 작업: 선택한 `candidate.configuration`과 같은 설정, 같은 전체 `dataset`, `input:null`로 `POST /api/v1/jobs`를 호출한다.
- runner claim/갱신: 학습 lease에만 `dataset_manifest:{manifest_checksum,manifest_size_bytes,files:[{path,checksum,size_bytes}]}`를 준다. train 파일 checksum은 `job.dataset.checksum`과 같아야 한다.
- 다운로드: `GET /api/v1/jobs/{job_id}/dataset/files/{name}?lease_id=...` + runner Bearer. 그 소유자의 해당 host/runner에 배정된 유효 lease와 살아 있는 학습 작업이 필요하다. 소유자 토큰, 다른 runner, 만료/해제 lease, 추론 작업, 취소 요청 후 다운로드는 허용하지 않는다.
- `X-Checksum`은 실제 응답 바이트의 SHA256이다. `manifest.json`도 JSON 재직렬화본이 아니라 실제 제공하는 파일 바이트를 해시한다. 생성 시 모든 파일의 checksum/size를 고정하고 재시도에도 그대로 보존한다. 파일이 바뀌면 claim 또는 다운로드를 거부한다.
- 결과: runner가 `POST /api/v1/jobs/{job_id}/result`로 `training_metrics`와 파일별 artifact 메타데이터를 업로드한다. 성공한 학습에는 비교 결과가 필수다. 추론 결과에는 이 필드를 허용하지 않는다. 소유자는 기존 결과 API에서 확인한다.

`DATASET_DIR`은 서버 운영자가 관리하는 로컬 데이터 디렉터리다. compose는 읽기 전용으로 마운트하며 서버 시작 시 manifest를 검증해 카탈로그에 등록한다. 업로드 API는 메타데이터 등록만 하므로 실제 파일이 없는 임의 데이터셋으로 학습을 시작할 수 없다. 데이터 내용 변경은 새 revision으로 등록해야 하며, 진행 중인 작업의 파일을 교체하지 않는다.

운영자 데이터 디렉터리는 dataset ID마다 한 manifest revision을 제공합니다. 새 revision을 provision하면 같은 ID의 이전 revision은 비활성화하되 메타데이터·작업 이력은 삭제하지 않습니다. 다른 dataset ID와 명시적으로 비활성화한 현재 revision은 건드리지 않습니다. 이전 snapshot을 새 파일로 바꿔치기하지 않으며, 파일이 없는 이전 revision의 재실행은 새 데이터셋 선택이 필요합니다.
