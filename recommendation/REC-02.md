# REC-02 추론 메모리 계산 v1

Refs #18. REC-01/07 계약이 있는 develop 9cbb6fc에서 독립적으로 작성했다.
REC-08/#69 import나 선택 알고리즘 구현에 의존하지 않는다.
`rec02_memory.estimate(EstimateRequest)`가 CPU llama.cpp, Apple MLX,
NVIDIA discrete CUDA 경로를 같은 `EstimateResult`와 JSON Schema로 반환한다.

## 식과 입력

- 가중치: 각 tensor row의 `ceil(elements / block_elements) * block_bytes`를
  row 수와 tensor 수만큼 합한다. metadata의 parameter_count와 tensor 전체 합을 대조한다.
  F32/F16/BF16 및 GGML Q4_0/Q8_0/Q4_K/Q6_K의 block metadata와 padding을 포함한다.
  Q4_K_M 같은 혼합 모델은 tensor별 내역이 필요하다. 파일 크기나 모델 이름의 B 숫자를
  parameter count 또는 resident memory로 대체하지 않는다.
- KV: `layers * kv_heads * context_tokens * parallel_sequences *
  (key_head_dim * key_dtype_bytes + value_head_dim * value_dtype_bytes)`.
  dense GQA의 전체 context 할당 모델이다. MHA는 KV head 수가 전체 head 수인 경우다.
  sliding/hybrid/MLA/paged/quantized cache를 이 식에 억지로 넣지 않고 정보 부족으로 처리한다.
- `parallel_sequences`는 독립 sequence 수다. llama.cpp의 prompt batch나 REC-07 batch_size를
  검토 없이 이 값으로 복사하지 않는다. `prompt_batch_tokens`는 profile의 workspace와 결합한다.
  `context_tokens`는 sequence마다 실제 할당되는 길이다. b12110 CLI의 `--ctx-size`는 전체
  sequence 합이므로 그대로 곱하지 않는다. adapter가 실제 sequence별 길이를 확인해야 한다.
  b12110에서 256 배수가 아닌 입력(예: 3000)은 effective length 확인 전 needs_information이다.
- runtime/workspace/repack/weight copy/안전 여유는 명시적인 `AllocationProfile`을 받는다.
  profile은 model revision/checksum과 OS/arch/backend/version/context/sequence/batch/cache dtype
  전체 설정에 정확히 묶는다. 다른 설정의 profile은 invalid_request다.
  전체 구성의 상한/범위를 검증한 추가 profile adapter는 후속 범위다.
  llama.cpp CPU/aarch64에서 Q8_0/Q4_K/Q6_K 텐서가 있으면 양의 `extra_weight_bytes`가
  필요하다. 0/null은 needs_information이다. 양수 검사는 누락 방지 최소 조건일 뿐 충분성
  증명이 아니다. profile 공급자는 CPU_REPACK·tied embedding 중복 등을 포함한 근거를 제공해야 한다.

블록 크기의 근거는 [llama.cpp 고정 소스](https://github.com/ggml-org/llama.cpp/blob/cd959bae99ff4bed22bef2604f45241c09bbb8c8/ggml/src/ggml-common.h)이다.
KV tensor 차원의 설명은 [Transformers cache 문서](https://huggingface.co/docs/transformers/cache_explanation)를 참고한다.
MLX의 양자화 저장 형식은 GGML block 형식과 같다고 가정하지 않는다. 현재 MLX 가중치는
F16/BF16/F32만 계산하며 MLX groupwise quantization은 metadata/profile 연결 전 needs_information이다.

## 메모리 pool

| 경로 | 배치 |
|---|---|
| CPU llama.cpp | 같은 execution_environment RAM pool에 모든 항목을 합산 |
| Apple MLX unified | 확인된 shared_system pool 하나에 CPU/GPU 항목을 합산 |
| NVIDIA discrete CUDA | device dedicated VRAM에 모델/KV/runtime, 별도 host RAM에 host copy/runtime |

CUDA는 전층 GPU resident 경로이며 부분 offload/다중 GPU는 현재 범위가 아니다.
NVML의 device pool kind=unknown을 dedicated VRAM으로 바꾸지 않는다.
NVIDIA라는 이유만으로 Spark/Jetson unified memory를 discrete로 추정하지 않는다.
이들의 GPU 경로는 별도 topology 계산이 필요하고 CPU 경로는 동일 CPU 계약으로 계산할 수 있다.
중복 pool ID는 오류이며 unified RAM+VRAM을 두 번 더하지 않는다.
CPU는 cpu/unified topology 모두 허용한다. unified이면 shared_system 단일 pool을 사용하며
GPU 한도를 CPU 예산에 적용하지 않는다. HW wire kind는 `dedicated_vram`을 그대로 사용한다.
필요한 pool scope가 physical_host/unknown이면 실행 환경의 가용량으로 승격하지 않고
needs_information을 반환한다.

## 고정 GGUF 회귀

`fixtures/rec02/gguf-model-metadata.json`은 HW-05의 6개 고정 revision GGUF 헤더에서
tensor별 형식·차원과 KV 구조를 추출했다. 부분 취득 근거는 gguf-header-provenance.json에
기록한다. 전체 파일 checksum을 이 조사에서 재계산한 것은 아니다.
실제 estimate()가 반환하는 weights/KV를 고정 정수와 대조하고 12개 context 조합의 KV를
M5 로그와 비교한다. 전체 RSS의 독립 오차 검증과는 구분한다. component 격리 테스트의
임시 profile 값은 제품 정책으로 사용하지 않는다.

pool마다 `budget = available_bytes - reserved_bytes`를 구하고 GPU 대상 pool에는
`min(budget, addressable_memory_limit_bytes)`를 적용한다. 요구량을 pool별로 비교한다.
host RAM이 많아도 부족한 VRAM을 보충하지 않는다. 여유 bytes는 음수까지 보존한다.
0은 실제 0이고 null은 unknown이다. 예약 정책 revision과 값이 없으면 계산을 보류한다.
profile의 안전 여유와 OS 예약량은 별도 입력이며 의도하지 않은 이중 여유분은 정책 합의 때 점검한다.

## 지원/실행 경계

Cell의 task=inference, 모델 revision/license, runner, backend/version/precision, OS 및
accelerator를 요청과 대조한 뒤 REC-01의 유효·충돌 없는 근거를 사용한다.
지원 unknown/conditional 또는 필요한 관측/metadata 누락은 needs_information이다.
라이선스 누락/미확인·placeholder는 실제 추천을 허용하지 않는다.
메모리 fits는 실측 PASSED가 아니다. execution_validation은 항상 NOT_TESTED다.
이 모듈은 서버 권한 검사나 raw HW 보고서 parser가 아니며, 호출 adapter가 소유권,
관측 상태/시간/scope 및 runtime→device→pool 연결을 검증한 입력만 전달해야 한다.

결과의 components에는 각 계산식과 bytes, pools에는 원래 available/reserved/limit,
예산·요구량·여유·fits를 담는다. provenance에는 고정 모델/설정, profile/예약 정책 revision,
HW report/runtime/device와 근거 평가일·참조를 보존한다. 모든 가정은 assumptions에 노출한다.

## fixture와 오차 검증

fixtures/rec02의 CPU/MLX/CUDA 입력은 작은 합성 회계 예제다. 실제 장비 측정이 아니다.
`MODEL_MATRIX_M5.source.json`은 팀 HW-05/#68 head 77552e7의 원본 자료를 LF 줄바꿈으로 보존한다.
`.gitattributes`의 `text eol=lf`로 Windows/Linux checkout byte를 고정하며,
SHA-256은 저장된 LF 파일 전체를 그대로 해시한다. 테스트에서 JSON 재직렬화나 줄바꿈 정규화로 차이를 숨기지 않는다.
`m5-reference-errors.json`은 원본 파일 SHA-256과 모델 revision/checksum/context별 12개 RSS를 묶고,
기존 HW 제안 `ceil(RSS * 1.2, 0.5 GiB)`와의 signed error(ppm)를 고정한다.

**이 파생치는 같은 RSS에서 만들었으므로 새 분석 계산기의 독립 정확도 검증이 아니다.**
테스트는 원본 byte/metadata 연결과 오류 단위·부호·범위의 회귀를 확인한다.
실제 모델 tensor/config metadata와 runtime overhead profile을 연결해 사전에 계산한 예측을
별도 실행 RSS와 비교하는 독립 실측 오차 검증은 아직 남아 있다.
M5 수치를 Linux/Windows/CUDA/MLX의 측정값으로 전달하지 않는다.

## 실행

recommendation 폴더에서 `python -m pip install -e ".[test]"` 후 `python -m pytest tests -q`.
공개 입력/출력 schema는 schemas/rec02-request.json과 rec02-result.json이다.
기존 REC-07 schema와 Python 계약은 변경하지 않았다.

## 다음 연결

BE-03 모델 revision의 tensor/architecture metadata, REC-06 runner 조건,
HW-02의 scope/연결/unknown을 실제 adapter로 검증해야 한다.
REC-08에는 같은 target pool 기준 추정과 provenance를 전달하고 host RAM 보조 조건도 함께 검사해야 한다.
여러 pool의 합계 estimated_total_bytes를 VRAM 단일 예산과 비교하면 안 된다.
정책 확정, 실제 adapter와 독립 실측 회귀 전 #18은 열어 둔다.
