# HW-05 모델 매트릭스: 데모 모델의 CPU·GPU 실측, 긴 문맥, 품질

> **각 수치는 표에 적힌 그 장비 1대에서만 측정한 값이다.** 다른 장비로 일반화할 때는 `tools/build_rec08_cpu_inputs.py` 규칙(같은 아키텍처·메모리 모델이면 신뢰도 medium, 다른 장비 값을 빌려 쓰거나 외삽하면 low)을 따른다. Refs #16.

> **SmolLM3-3B는 제품에서 뺐다**(카탈로그, MLX manifest, 측정 도구, 추천 입력). 이 문서의 SmolLM3 측정값과 원본 JSON은 기록으로만 남긴다. 생성기는 spec의 `excluded_models`(`smollm3-3b-q4_k_m`, `smollm3-mlx`)에 있는 측정을 건너뛴다. 그 밖에 카탈로그에 없는 측정 모델은 여전히 생성 오류다.

측정 도구: [`tools/measure_models.py`](../../../tools/measure_models.py). 런타임은 서버가 lease하는 `contracts/runtime-profiles.json`의 llama.cpp b12110 아티팩트와 같다(sha256 대조). 품질 평가 도구: [`tools/eval_quality.py`](../../../tools/eval_quality.py).

## 원본

| 파일 | 장비 | 런타임 프로필 | 반복 |
| --- | --- | --- | --- |
| `MODEL_MATRIX_M5.json` | Apple M5 Max, 128 GiB, macOS arm64 (2026-11-15 재측정, 스레드 6 = 상위 코어 계층) | `llama-cpp-b12110-cpu-macos-aarch64` | 3 |
| `MODEL_MATRIX_M5_METAL.json` | 같은 장비 (2026-11-15 재측정, 부하 낮음) | `llama-cpp-b12110-metal-macos-aarch64` (MTL0) | 3 |
| `MODEL_MATRIX_M5_METAL_DRAFT.json` | 같은 장비, draft Qwen3-0.6B Q8_0 (4토큰, `llama-server`) | 같은 Metal 프로필 | 3 |
| `MODEL_MATRIX_M5_MLX.json`, `MODEL_MATRIX_M5_MLX_DRAFT.json` | 같은 장비 (2026-11-15 재측정), draft는 Qwen3-0.6B MLX 3토큰 | `mlx-lm-0-32-2-macos-aarch64` | 3 |
| `MODEL_MATRIX_SPARK_CUDA_1..4.json` | DGX Spark GB10, 128 GiB 통합 메모리, Linux arm64 | `llama-cpp-b12110-cuda13-linux-aarch64` (CUDA0, cudart 13.4) | 1 |
| `MODEL_MATRIX_SPARK_CUDA_DRAFT.json` | 같은 장비, draft Qwen3-0.6B Q8_0 (4토큰, `llama-server`) | 같은 CUDA 프로필 | 1 |
| `MODEL_MATRIX_WSL2.json` | Ryzen 7 8745HS, WSL2 RAM 13.5 GiB, Linux x86_64 | CPU x64 프로필 (`cpu-smoke-b12110-linux-x64` 핀, 프로필과 sha256 동일) | 1 |
| `MODEL_MATRIX_M5_{CPU,METAL,METAL_DRAFT,MLX,MLX_DRAFT}_LONGCTX.json` | Apple M5 Max (2026-11-15), 문맥 16384·32768, SmolLM3 제외 Qwen3 5종 | 위 M5 행과 같은 프로필·draft | 3 |
| `QUALITY_M5.json` | Apple M5 Max (2026-11-15), Global-MMLU ko 200 + en 200 | GGUF: llama.cpp b12110 Metal `llama-server`, MLX: mlx-lm 0.32.2 | 1 (greedy) |
| `KV_BYTES_PER_TOKEN.json` | 측정 아님: 각 모델의 고정된 config.json에서 계산한 KV 바이트/토큰 | — | — |

Spark는 다운로드가 느려 모델 단위로 나눠 측정했다(파일 4개). WSL2는 RAM이 부족해 14B를 측정하지 않았다.

## 성공 판정

표본 하나가 근거로 인정되려면 다음을 모두 만족해야 한다.
- 종료 코드 0, 시간 초과 없음
- llama 로그의 `generate: n_ctx`가 요청 문맥과 같음
- 토큰을 생성함
- GPU라면 `offloaded N/N layers` (전체 오프로드)

이 조건을 만족하지 않는 표본에는 `failure` 코드가 남는다. 커밋한 조합은 **모두 성공**이다. WSL2 파일은 n_ctx 확인을 추가한 도구로 측정했지만, 런타임 profile_id 기록이 추가되기 전 버전이라 `pin_file`이 들어 있다.

## 결과

값은 `피크 RSS GiB [+ GPU 장치 버퍼 GiB] / 생성 tok/s`이다. GPU 장치 버퍼는 llama의 model·KV·compute 버퍼 중 파일 매핑(`*_Mapped`)과 호스트 staging(`*_Host`)을 뺀 값이다.

| 모델 | 문맥 | M5 CPU | WSL2 CPU (x86) | M5 Metal | Spark CUDA |
| --- | --- | --- | --- | --- | --- |
| Qwen3-0.6B Q8_0 | 2048 | 1.54 / 232.5 | 1.04 / 77.2 | 1.10 + 0.52 / **379.7** | 1.92 + 1.11 / **296.5** |
| | 8192 | 2.19 / 232.4 | 1.69 / 77.8 | 1.76 + 1.18 / 382.0 | 2.59 + 1.77 / 298.0 |
| Qwen3-1.7B Q4_K_M | 2048 | 2.35 / 118.6 | 2.11 / 48.7 | 1.55 + 0.53 / 275.5 | 2.39 + 1.55 / 176.4 |
| | 8192 | 2.99 / 115.4 | 2.77 / 48.2 | 2.21 + 1.19 / 277.5 | 3.06 + 2.21 / 176.6 |
| SmolLM3-3B Q4_K_M (제품에서 제외, 기록) | 2048 | 3.85 / 74.6 | 3.25 / 29.0 | 2.08 + 0.40 / 152.5 | 3.07 + 2.18 / 107.8 |
| | 8192 | 4.27 / 70.8 | 3.67 / 28.9 | 2.50 + 0.83 / 162.9 | 3.51 + 2.61 / 107.7 |
| Qwen3-4B Q4_K_M | 2048 | 5.07 / 54.4 | 4.32 / 22.0 | 2.75 + 0.59 / 135.0 | 3.89 + 2.91 / 83.4 |
| | 8192 | 5.91 / 54.3 | 5.17 / 22.1 | 3.59 + 1.44 / 136.5 | 4.75 + 3.76 / 83.6 |
| Qwen3-8B Q4_K_M | 2048 | 9.16 / 30.7 | 8.15 / 12.5 | 5.11 + 0.60 / 87.7 | 5.97 + 4.96 / 47.0 |
| | 8192 | 9.81 / 30.6 | 8.30 / 12.4 | 5.95 + 1.45 / 86.9 | 6.83 + 5.80 / 47.0 |
| Qwen3-14B Q4_K_M | 2048 | 16.48 / 17.4 | — | 8.85 + 0.64 / **53.0** | 9.73 + 8.61 / **26.3** |
| | 8192 | 17.13 / 18.2 | — | 9.78 + 1.59 / 52.6 | 10.68 + 9.56 / 26.4 |

**M5 CPU는 스레드 수가 결정적이었다.** 처음 커밋한 측정은 물리 코어 18개 전부를 썼고 0.6B 12 tok/s, 14B 3.2 tok/s였다. 2026-11-15에 같은 장비에서 스레드만 바꿔 재 보니 18스레드는 0.6B 49 / 8B 18 tok/s, 상위 계층 6코어(`hw.perflevel0`)는 230 / 33 tok/s, 12스레드는 212 / 44 tok/s였다. 코어 종류가 섞인 칩에서 스레드를 모든 코어에 깔면 동기화 대기로 느려진다. 그래서 측정 도구와 agent 작업 모두 기본값을 "가장 빠른 코어 계층의 물리 코어 수"(macOS `hw.perflevel0`, 그 외 SMT를 뺀 물리 코어)로 바꾸고 M5 CPU를 다시 측정했다(load 4.5–7.6). 메모리 값은 이전과 같다.

M5 Metal은 처음 커밋한 측정이 고부하(load 21–38) 상태여서 tok/s가 25–51% 낮게 나왔다. 2026-11-15에 load 2.7–5.0에서 다시 측정한 값으로 바꿨다. 메모리 값은 두 측정이 같았다.

## 엔진 선택: 같은 장비에서 엔진별 생성 속도

단위는 tok/s, 문맥 2048 / 8192이다. 같은 프롬프트(`prompt_sha256` 동일)로 128토큰을 greedy 생성했다. 굵은 값이 그 장비에서 가장 빠른 구성이다. draft 열의 괄호는 draft 토큰 수락률이다.

| 모델 | M5 Metal | M5 Metal + draft | M5 MLX | M5 MLX + draft | Spark CUDA | Spark CUDA + draft |
| --- | --- | --- | --- | --- | --- | --- |
| Qwen3-0.6B | 379.7 / 382.0 | — | **457.7 / 469.0** | — | **296.5 / 298.0** | — |
| Qwen3-1.7B | 275.5 / 277.5 | 161.8 / 157.1 (0.61) | **329.0 / 354.8** | 234.6 / 234.7 | **176.4 / 176.6** | 113.6 / 113.9 (0.49) |
| SmolLM3-3B (제품에서 제외, 기록) | 152.5 / 162.9 | — | **222.4 / 225.5** | — | **107.8 / 107.7** | — |
| Qwen3-4B | 135.0 / 136.5 | 107.5 / 107.5 (0.43) | **183.1 / 182.2** | 175.1 / 175.2 | **83.4 / 83.6** | 81.1 / 77.0 (0.43) |
| Qwen3-8B | 87.7 / 86.9 | 85.8 / 85.5 (0.43) | 106.9 / 106.9 | **131.0 / 131.3** | 47.0 / 47.0 | **65.4 / 69.9** (0.49) |
| Qwen3-14B | 53.0 / 52.6 | 48.7 / 48.5 (0.27) | 61.2 / 61.1 | **76.8 / 76.6** | 26.3 / 26.4 | **33.1 / 33.3** (0.26) |

- **Apple:** MLX가 모든 크기에서 llama.cpp Metal보다 15–46% 빠르다. draft는 8B·14B에서만 이득이고, 1.7B·4B에서는 오히려 느리다.
- **NVIDIA(Spark):** llama.cpp CUDA를 쓰고, draft는 8B(+39–49%)와 14B(+26%)에서만 쓴다.
- **추천 입력은 이 비교를 그대로 따른다.** 생성기가 같은 모델·문맥에서 draft 있음과 없음 중 빠른 구성만 option으로 남긴다.
- 이 표는 일반 문장 프롬프트 기준이다. draft 효과는 출력이 예측하기 쉬울수록 크다. M5 Metal 8B로 코드 프롬프트를 실행하면 87 → 136 tok/s(수락률 80%)였다(#80의 `docs/evidence/hw04/LLAMA_SPEC_M5_METAL_JOB.json`).
- vLLM 0.31(Spark에 설치된 것)은 이 도구가 아니라 별도 스크립트로 측정했다(128토큰 greedy, 3회 중앙값). 같은 스크립트로 잰 llama.cpp `llama-server`보다 빠르지 않았다: 0.6B는 vLLM FP8 182 vs llama.cpp 281 tok/s, 14B는 vLLM AWQ 26.2 vs 26.1 tok/s.

## 자동 튜닝 v2: 용도별 질문과 초안 토큰 수 (M5 Max·DGX Spark, 2026-11-27)

원본: `TUNING_V2_M5.json`. 터미널 앱 자동 튜닝을 제품 경로(진단 → 추천 → 계획 → 동의 → 대화 작업)로 실행했다. 설정마다 대화 세션 하나에서 준비 질문 1개(측정 안 함)와 용도별 질문 3개에 128토큰씩 답하게 했고, 세 답변 속도의 중앙값을 쓴다. 샘플링은 모델 카드 설정(temperature 0.7, top_p 0.8, top_k 20, seed 1)이라 실행마다 같은 토큰이 생성되고 시간만 달라진다. Qwen3-8B, 문맥 4,096, 초안 Qwen3-0.6B. 아래는 마지막(간섭 없는) 실행이며, 같은 설정을 2–3번 잰 중앙값의 최대/최소 차이는 0.1–5.3%였다(가장 큰 값은 llama.cpp 대화 1토큰 89.4/88.6/84.9).

| 설정 | 대화 질문 tok/s | 코딩 질문 tok/s |
| --- | --- | --- |
| MLX · 초안 없음 (추천 기본) | 94.9 | 95.6 |
| MLX · 초안 3토큰 | 108.7 (수락률 43%) | **140.0** (62%) |
| MLX · 초안 1토큰 (이론이 고른 추가 측정) | **119.0** (65%) | — |
| llama.cpp Metal · 초안 없음 | 93.2 | 93.4 |
| llama.cpp Metal · 초안 4토큰 | 88.7 (43%) | 110.0 (57%) |
| llama.cpp Metal · 이론이 고른 추가 측정 | 84.9 (1토큰, 67%) | 97.3 (2토큰, 70%) |

- **같은 모델·PC라도 용도마다 가장 빠른 설정이 다르다.** MLX는 대화 질문에서 초안 1토큰(추천 기본보다 +25%, 기본 3토큰보다 +9%), 코딩 질문에서 3토큰(+46%)이 가장 빠르다. llama.cpp Metal은 대화 질문에서는 초안 없이(4토큰 −5%), 코딩 질문에서는 4토큰(+18%)이 빠르다.
- **수락률은 α가 아니다.** 괄호 안 수락률은 수락된 초안 토큰 / 제안한 초안 토큰이다. 검증 단계마다 정한 개수를 모두 제안하고 첫 거절에서 멈추므로(단계당 제안 수 실측: 3토큰 3.01–3.02, 4토큰 3.79–3.81, 1토큰 0.97–1.01) 이 비율은 (S(α, γ) − 1)/γ이며, 토큰당 수락 확률 α는 이를 역산해야 한다(Leviathan 외 2023, https://arxiv.org/abs/2211.17192). 위 엔진 선택 표의 괄호 값도 같은 비율이다. 역산하면 llama.cpp 대화 질문은 4토큰(43%)에서 α≈0.69, 1토큰(67%)에서 α≈0.67로 거의 같다.
- **정리 3.8의 예측은 MLX에서는 맞고 llama.cpp Metal에서는 낙관적이었다.** 측정한 속도 변화로 초안 비용 c를 역산해 예측한 MLX 대화 1토큰은 +23%(실측 +25%)였다. llama.cpp Metal은 대화 1토큰 +15%(실측 −9%), 코딩 2토큰 +27%(실측 +4%)로 초안 토큰을 줄일 때의 이득을 크게 봤다. 두 측정으로 단계당 고정 비용과 초안 토큰당 비용을 다시 맞추면 llama.cpp Metal은 단계마다 목표 모델 실행 0.5–0.8회분의 고정 비용이 있고 MLX는 0에 가깝다. 정리 3.8은 이 고정 비용을 넣지 않는다. 다시 맞춘 식이 llama.cpp 코딩에 제안한 5토큰은 측정하지 않았다.
- **단일 응답 측정과의 차이:** 이전 자동 튜닝(`MAC_FEATURES_M5.json`, MLX + 초안 142.7 vs 99.2, +44%)은 greedy 단일 실행(`mlx_runner.py`의 `--temp 0`)이다. 대화 세션의 샘플링에서는 같은 초안이 대화 질문에서 +12–14%였다. 튜닝을 실제 대화와 같은 설정으로 재는 이유다.
- **DGX Spark(llama.cpp CUDA, `TUNING_V2_SPARK.json`):** 같은 흐름을 Spark의 에이전트로 실행했다. 초안 4토큰이 대화 질문에서 +33%(44.5 → 59.2 tok/s), 코딩 질문에서 +64%(45.0 → 73.9 tok/s)로, M5의 llama.cpp Metal과 달리 두 용도 모두 초안이 이득이다. 이론이 고른 대화 2토큰은 예측 +42%, 실측 +28%였고, 다시 맞춘 단계당 고정 비용은 약 0.33이다. 같은 GGUF 파일과 seed라 대화 4토큰의 수락 수도 M5 Metal과 거의 같았다(319/741 vs 318/740).

## 해석

- **GPU 오프로드는 같은 장비의 CPU보다 훨씬 빠르다.**
  - M5 Metal 14B 53.0 tok/s는 같은 장비 CPU(17.4 tok/s)의 약 3.0배, MLX+draft 76.8 tok/s는 약 4.4배다.
  - Spark CUDA 0.6B 296 tok/s는 Spark CPU 측정(11-13, 88 tok/s)의 약 3.4배다. 이 Spark CPU 값은 당시 도구 기본값인 물리 코어 전부(20개, Cortex-X925와 A725 혼합)로 잰 것이라, M5처럼 스레드를 줄이면 더 빨라질 수 있다(미측정).
- **arm64 CPU는 가중치를 `CPU_REPACK`으로 한 번 더 복사**해서 피크 RSS가 파일 크기의 약 2배다.
  - x86_64(WSL2)는 같은 모델에서 RSS가 11–15% 작았다.
  - Metal은 파일을 그대로 매핑하므로 14B 기준 8.85 GiB로 CPU의 절반 수준이다.
- **Spark CUDA는 가중치를 GPU 버퍼(CUDA0)로 복사**한다. 통합 메모리 장비이므로 추천 입력은 RSS와 장치 버퍼를 더한 값을 쓴다. 매핑된 파일 페이지는 회수될 수 있어 실제 필요량은 이보다 작을 수 있지만, 보수적인 쪽을 택했다.

## 품질: 모델 파일별 실측 정답률 (C1, M5, 2026-11-15)

REC-08의 `quality` 우선순위는 이제 파일 크기 순위(`quality_rank`)가 아니라 **이 모델 파일 자체의 정답률**로 정렬할 수 있다. 생성기는 평가한 모델 파일의 모든 option(모든 플랫폼·문맥)에 같은 `quality: {score, comparison_group, reference}`를 붙인다.

- **평가셋:** [Global-MMLU](https://huggingface.co/datasets/CohereLabs/Global-MMLU/tree/0e619dbeb34206cd48705a1a0ea7fb21cae09993)(CohereLabs, [논문](https://arxiv.org/abs/2412.03304)) test split의 한국어·영어. 데이터셋 카드상 라이선스는 Apache-2.0("any purpose")이고 gated가 아니다. 리비전 `0e619dbe…`에 고정했고 parquet 두 파일의 sha256을 확인한다.
- **표본:** seed 20261115로 영어 test의 sample_id(정렬) 14042개 중 200개를 뽑고, **같은 id를 한국어와 영어로 모두** 묻는다(총 400문항). id 목록은 `QUALITY_M5.json`의 `eval.sample.sample_ids`에 있다. comparison_group은 `global-mmlu@0e619dbeb342:test:ko200+en200:seed20261115:v1`이다.
- **질문 방식:** 사용자 메시지 1개(과목, 질문, A–D 선택지, "문자만 답하라")를 모델 자체의 chat template로 렌더링한다(thinking 끔). assistant 차례는 `Answer:` / `정답:`로 시작하게 하고, greedy로 최대 16토큰을 생성한다. 답은 응답에서 처음 나온 독립된 A–D 문자다.
  - 처음에는 접두어 없이 돌렸는데, 먼저 돈 GGUF 4개에서 문항의 9–38%(35–153개)가 16토큰 안에 설명만 하고 답을 내지 않았다. 이 방식은 지식이 아니라 형식 준수를 재게 되어 폐기했다.
  - 접두어를 붙이자 무응답은 0이 되었다.
- **런타임:** GGUF는 llama.cpp b12110 Metal `llama-server`(`/apply-template` + `/completion`, 프로필 아카이브 sha256 확인)에서, MLX는 mlx-lm 0.32.2(mlx 0.32.4)에서 돌렸다. 모델 파일은 카탈로그 checksum과 대조했다(GGUF: 파일 sha256, MLX: manifest 파일별 sha256 + 정규 digest).
  - 10개 파일 모두 렌더링된 프롬프트 400개의 digest(`rendered_prompts_sha256`)가 같다. 즉 두 런타임이 바이트 단위로 같은 질문을 받았다.
  - 각 실행 직전 1분 load는 3.9–5.8이었다.

| 모델 파일 | 형식 | 정답률 (95% Wilson) | 한국어 | 영어 | 무응답 |
| --- | --- | --- | --- | --- | --- |
| `qwen3-0-6b` | gguf Q8_0 | **0.417** (0.370–0.466) | 0.370 | 0.465 | 0 |
| `qwen3-1-7b` | gguf Q4_K_M | **0.527** (0.478–0.576) | 0.500 | 0.555 | 0 |
| `qwen3-4b` | gguf Q4_K_M | **0.625** (0.577–0.671) | 0.575 | 0.675 | 0 |
| `qwen3-8b` | gguf Q4_K_M | **0.630** (0.582–0.676) | 0.565 | 0.695 | 0 |
| `qwen3-14b` | gguf Q4_K_M | **0.685** (0.638–0.729) | 0.645 | 0.725 | 0 |
| `qwen3-0-6b-mlx` | mlx 8bit | **0.405** (0.358–0.454) | 0.355 | 0.455 | 0 |
| `qwen3-1-7b-mlx` | mlx 4bit | **0.490** (0.441–0.539) | 0.460 | 0.520 | 0 |
| `qwen3-4b-mlx` | mlx 4bit | **0.613** (0.564–0.659) | 0.545 | 0.680 | 0 |
| `qwen3-8b-mlx` | mlx 4bit | **0.620** (0.572–0.666) | 0.550 | 0.690 | 0 |
| `qwen3-14b-mlx` | mlx 4bit | **0.693** (0.646–0.736) | 0.655 | 0.730 | 0 |

- 정답률은 크기 순으로 오르지만 **4B와 8B는 구간이 겹친다**(GGUF 0.625 vs 0.630, MLX 0.613 vs 0.620). 400문항에서 95% 구간의 반폭은 약 ±0.05라서 이 정도 차이는 구분하지 못한다. 8B–14B도 구간이 겹친다. 0.6B–1.7B는 GGUF에서만, 1.7B–4B는 두 형식 모두에서 구간이 겹치지 않는다.
- **같은 모델의 GGUF와 MLX 빌드는 다른 파일이므로 따로 잰다.** 1.7B는 GGUF Q4_K_M 0.5275 vs MLX 4bit 0.490으로 가장 크게 다르다(구간은 겹침). 나머지 크기는 차이가 0.013 이내다.
- 모든 모델에서 한국어가 영어보다 5.5–14%p 낮다. 한국어 품질은 선택 사항이므로 언어 필터는 두지 않는다.
- 범위: MMLU식 지식 객관식 1종이다. 대화 품질, 추론(thinking 켬), 긴 문맥 품질은 재지 않았다. greedy 1회라 표본 오차만 구간에 반영했다.

## 긴 문맥: 16384, 32768 (M5, 2026-11-15)

C2: 기존 2048·8192에 더해 16384·32768 option을 만든다. `max_context_tokens`는 모든 option에서 32768이다(Qwen3 기본 문맥, [모델 카드](https://huggingface.co/Qwen/Qwen3-8B/blob/b968826d9c46dd6066d109eabc6255188de91218/README.md#processing-long-texts); 그 이상은 YaRN이 필요하며 쓰지 않는다).

M5에서는 CPU, Metal(+draft), MLX(+draft)를 문맥 16384·32768로 실측했다. 도구는 최신판(`origin/feature/15-llama-speculative`의 `tools/measure_models.py`, 이 브랜치에 같은 파일로 병합)이며 모델별 3회다. 값은 `필요량 GiB / 생성 tok/s`이고, 필요량은 생성기 규칙(아래 "추천 입력으로의 변환")으로 계산한 값이다. 8192 행은 비교용 기존 측정이다.

| 모델 | 문맥 | M5 CPU | M5 Metal | M5 Metal + draft | M5 MLX | M5 MLX + draft |
| --- | --- | --- | --- | --- | --- | --- |
| Qwen3-0.6B | 8192 | 2.19 / 232.4 | 2.94 / 382.0 | — | 1.80 / 469.0 | — |
|  | 16384 | 3.07 / 200.1 | 4.70 / 362.4 | — | 2.68 / 444.3 | — |
|  | 32768 | 4.82 / 213.1 | 8.22 / 371.0 | — | 4.43 / 447.2 | — |
| Qwen3-1.7B | 8192 | 2.99 / 115.4 | 3.40 / 277.5 | 5.77 / 157.1 | 2.11 / 354.8 | 3.70 / 234.7 |
|  | 16384 | 3.87 / 107.8 | 5.16 / 265.4 | 9.35 / 163.9 | 2.99 / 345.9 | 5.46 / 222.0 |
|  | 32768 | 5.62 / 105.7 | 8.67 / 265.8 | 16.51 / 166.8 | 4.74 / 342.3 | 8.95 / 221.0 |
| Qwen3-4B | 8192 | 5.91 / 54.3 | 5.04 / 136.5 | 7.43 / 107.5 | 3.59 / 182.2 | 5.16 / 175.2 |
|  | 16384 | 7.03 / 57.2 | 7.29 / 144.4 | 11.51 / 108.5 | 4.71 / 171.9 | 7.16 / 165.2 |
|  | 32768 | 9.28 / 53.6 | 11.81 / 147.2 | 19.67 / 108.1 | 6.96 / 167.0 | 11.16 / 165.6 |
| Qwen3-8B | 8192 | 9.81 / 30.6 | 7.41 / 86.9 | 9.81 / 85.5 | 5.75 / 106.9 | 7.35 / 131.3 |
|  | 16384 | 10.94 / 31.5 | 9.67 / 88.5 | 13.87 / 86.0 | 6.88 / 99.5 | 9.35 / 122.7 |
|  | 32768 | 13.19 / 32.8 | 14.18 / 88.1 | 22.03 / 83.9 | 9.13 / 104.5 | 13.35 / 124.2 |
| Qwen3-14B | 8192 | 17.13 / 18.2 | 11.37 / 52.6 | 13.80 / 48.5 | 9.33 / 61.1 | 10.92 / 76.6 |
|  | 16384 | 18.38 / 17.6 | 13.88 / 52.9 | 18.10 / 46.3 | 10.58 / 55.9 | 13.04 / 73.5 |
|  | 32768 | 20.88 / 19.9 | 18.90 / 51.1 | 26.75 / 38.9 | 13.08 / 57.2 | 17.29 / 73.1 |

- **부하 게이트:** 측정 묶음마다 시작 전 1분 load < 6을 확인했다. 표본 하나라도 load ≥ 6에서 시작한 조합(CPU 1.7B–14B 8개, MLX 14B 32768)은 표본마다 load < 6을 다시 확인하며 단일 표본 실행 3번으로 재측정해 교체했고, 각 파일 `parameters.notes`에 적었다. 커밋한 모든 표본의 시작 load는 2.9–5.96이다. CPU 묶음의 높은 load는 대부분 측정 자체의 6스레드 때문이었다.
- **tok/s의 한계:** 프롬프트는 약 180토큰 고정이라 이 tok/s는 "큰 KV를 예약했지만 거의 비어 있는" 상태의 속도다. 문맥을 실제로 채운 상태의 생성 속도는 더 낮다(미측정).
- **MLX:** mlx-lm은 KV를 처리한 토큰만큼만 키우므로 실측 피크가 문맥과 무관하다(0.6B 0.90 GB, 14B 8.56 GB). 생성기는 MLX 필요량에 문맥 전체의 KV(KV 바이트/토큰 × 문맥)를 더한다.
- **Metal + draft**는 긴 문맥에서도 draft 없는 Metal보다 느리고(14B 32768: 38.9 vs 51.1), **MLX + draft**는 8B·14B에서 계속 빠르다(14B 32768: 73.1 vs 57.2). 생성기는 문맥마다 빠른 구성을 고른다.

### KV 바이트/토큰과 외삽

측정이 없는 플랫폼(Spark CUDA, NVIDIA VRAM, Linux/WSL CPU)의 16384·32768 option은 그 플랫폼 계열이 측정한 가장 큰 문맥(대개 8192)의 필요량에 늘어난 토큰의 KV를 더해 외삽하고 `memory_confidence: low`로 낸다. `speed`는 외삽의 출발점인 같은 계열 측정값을 그대로 쓴다(같은 프롬프트·토큰 수이고 문맥 크기는 메모리 할당만 바꾼다). 다른 계열 값을 빌린 option에는 `speed`가 없다. KV 바이트/토큰은 각 모델의 고정된 MLX 스냅샷 config.json(`contracts/mlx-model-manifests.json`의 sha256)에서 `2 × num_hidden_layers × num_key_value_heads × head_dim × 2바이트`로 계산했고(`KV_BYTES_PER_TOKEN.json`), draft 모델의 KV도 더한다.

| 모델 | 레이어 | KV 헤드 | head_dim | KV 바이트/토큰 |
| --- | --- | --- | --- | --- |
| Qwen3-0.6B | 28 | 8 | 128 | 114688 |
| Qwen3-1.7B | 28 | 8 | 128 | 114688 |
| Qwen3-4B | 36 | 8 | 128 | 147456 |
| Qwen3-8B | 36 | 8 | 128 | 147456 |
| Qwen3-14B | 40 | 8 | 128 | 163840 |
| (SmolLM3-3B, 제외) | 36 | 4 | 128 | 73728 |

이 값은 이전 spec의 `mlx_kv_bytes_per_token` 표를 그대로 재현하고(SmolLM3 포함), M5 Metal 측정에서 llama.cpp가 보고한 KV 버퍼(`kv_buffer_mib` ÷ 문맥)와도 모든 모델·문맥에서 같다. GGUF와 MLX 빌드의 어텐션 형태가 같으므로 spec의 표는 `kv_bytes_per_token` 하나로 합쳤다(카탈로그 id 10개, 이전 이름 `mlx_kv_bytes_per_token`은 없앴다).

**KV는 필요량이 세는 방식대로 센다.** llama.cpp를 통합 메모리에서 돌리면(Apple Metal, Spark CUDA) 장치 KV 버퍼가 프로세스 RSS에도 잡힌다. 그래서 필요량(RSS + 장치 버퍼)은 토큰당 KV의 2배씩 늘어난다. 실측 기울기도 M5 Metal 모든 모델(2048→8192→16384→32768)에서 2.01–2.05배, Spark CUDA(2048→8192)에서 2.02–2.03배였다. CPU(RSS)와 외장 VRAM(장치 버퍼만)은 1.0배, MLX는 생성기가 KV를 한 번 더하므로 1배다. 계약 C2의 식(KV × 늘어난 토큰)을 그대로 쓰면 Metal 32768에서 필요량을 20–33% 적게 잡았다(0.6B: 예측 5.57 vs 실측 8.22 GiB). 그래서 외삽은 통합 메모리 llama.cpp에서 KV를 2배, 나머지에서 1배로 더한다(리드 승인).

**검증:** M5의 8192 측정만으로 16384·32768을 예측해 같은 장비의 실측과 비교했다(`python3 tools/build_rec08_cpu_inputs.py --spec … --check-extrapolation`, 결과 `LONGCTX_EXTRAPOLATION_CHECK_M5.json`).

| 백엔드 | 모델 | draft | 문맥 | 예측 GiB | 실측 GiB | 오차 | memory_bytes 예측 / 실측 GiB |
| --- | --- | --- | --- | --- | --- | --- | --- |
| mlx | qwen3-0-6b-mlx |  | 16384 | 2.68 | 2.68 | -0.1% | 3.5 / 3.5 |
| mlx | qwen3-0-6b-mlx |  | 32768 | 4.43 | 4.43 | +0.0% | 5.5 / 5.5 |
| mlx | qwen3-1-7b-mlx |  | 16384 | 2.99 | 2.99 | -0.0% | 4.0 / 4.0 |
| mlx | qwen3-1-7b-mlx |  | 32768 | 4.74 | 4.74 | -0.0% | 6.0 / 6.0 |
| mlx | qwen3-1-7b-mlx | 예 | 16384 | 5.45 | 5.46 | -0.1% | 7.0 / 7.0 |
| mlx | qwen3-1-7b-mlx | 예 | 32768 | 8.95 | 8.95 | -0.0% | 11.0 / 11.0 |
| mlx | qwen3-14b-mlx |  | 16384 | 10.58 | 10.58 | -0.0% | 13.0 / 13.0 |
| mlx | qwen3-14b-mlx |  | 32768 | 13.08 | 13.08 | -0.0% | 16.0 / 16.0 |
| mlx | qwen3-14b-mlx | 예 | 16384 | 13.04 | 13.04 | +0.0% | 16.0 / 16.0 |
| mlx | qwen3-14b-mlx | 예 | 32768 | 17.29 | 17.29 | +0.0% | 21.0 / 21.0 |
| mlx | qwen3-4b-mlx |  | 16384 | 4.71 | 4.71 | +0.0% | 6.0 / 6.0 |
| mlx | qwen3-4b-mlx |  | 32768 | 6.96 | 6.96 | +0.0% | 8.5 / 8.5 |
| mlx | qwen3-4b-mlx | 예 | 16384 | 7.16 | 7.16 | +0.0% | 9.0 / 9.0 |
| mlx | qwen3-4b-mlx | 예 | 32768 | 11.16 | 11.16 | -0.0% | 13.5 / 13.5 |
| mlx | qwen3-8b-mlx |  | 16384 | 6.88 | 6.88 | -0.0% | 8.5 / 8.5 |
| mlx | qwen3-8b-mlx |  | 32768 | 9.13 | 9.13 | +0.0% | 11.0 / 11.0 |
| mlx | qwen3-8b-mlx | 예 | 16384 | 9.35 | 9.35 | -0.0% | 11.5 / 11.5 |
| mlx | qwen3-8b-mlx | 예 | 32768 | 13.35 | 13.35 | -0.0% | 16.5 / 16.5 |
| metal | qwen3-0-6b |  | 16384 | 4.69 | 4.70 | -0.2% | 6.0 / 6.0 |
| metal | qwen3-0-6b |  | 32768 | 8.19 | 8.22 | -0.3% | 10.0 / 10.0 |
| metal | qwen3-1-7b |  | 16384 | 5.15 | 5.16 | -0.2% | 6.5 / 6.5 |
| metal | qwen3-1-7b |  | 32768 | 8.65 | 8.67 | -0.3% | 10.5 / 10.5 |
| metal | qwen3-1-7b | 예 | 16384 | 9.27 | 9.35 | -0.9% | 11.5 / 11.5 |
| metal | qwen3-1-7b | 예 | 32768 | 16.27 | 16.51 | -1.4% | 20.0 / 20.0 |
| metal | qwen3-14b |  | 16384 | 13.87 | 13.88 | -0.1% | 17.0 / 17.0 |
| metal | qwen3-14b |  | 32768 | 18.87 | 18.90 | -0.1% | 23.0 / 23.0 |
| metal | qwen3-14b | 예 | 16384 | 18.05 | 18.10 | -0.3% | 22.0 / 22.0 |
| metal | qwen3-14b | 예 | 32768 | 26.55 | 26.75 | -0.8% | 32.0 / 32.5 |
| metal | qwen3-4b |  | 16384 | 7.29 | 7.29 | -0.1% | 9.0 / 9.0 |
| metal | qwen3-4b |  | 32768 | 11.79 | 11.81 | -0.2% | 14.5 / 14.5 |
| metal | qwen3-4b | 예 | 16384 | 11.43 | 11.51 | -0.7% | 14.0 / 14.0 |
| metal | qwen3-4b | 예 | 32768 | 19.43 | 19.67 | -1.2% | 23.5 / 24.0 |
| metal | qwen3-8b |  | 16384 | 9.66 | 9.67 | -0.1% | 12.0 / 12.0 |
| metal | qwen3-8b |  | 32768 | 14.16 | 14.18 | -0.2% | 17.0 / 17.5 |
| metal | qwen3-8b | 예 | 16384 | 13.81 | 13.87 | -0.5% | 17.0 / 17.0 |
| metal | qwen3-8b | 예 | 32768 | 21.81 | 22.03 | -1.0% | 26.5 / 26.5 |
| cpu | qwen3-0-6b |  | 16384 | 3.07 | 3.07 | -0.0% | 4.0 / 4.0 |
| cpu | qwen3-0-6b |  | 32768 | 4.82 | 4.82 | -0.0% | 6.0 / 6.0 |
| cpu | qwen3-1-7b |  | 16384 | 3.87 | 3.87 | +0.0% | 5.0 / 5.0 |
| cpu | qwen3-1-7b |  | 32768 | 5.62 | 5.62 | -0.0% | 7.0 / 7.0 |
| cpu | qwen3-14b |  | 16384 | 18.38 | 18.38 | -0.0% | 22.5 / 22.5 |
| cpu | qwen3-14b |  | 32768 | 20.88 | 20.88 | -0.0% | 25.5 / 25.5 |
| cpu | qwen3-4b |  | 16384 | 7.03 | 7.03 | -0.0% | 8.5 / 8.5 |
| cpu | qwen3-4b |  | 32768 | 9.28 | 9.28 | -0.0% | 11.5 / 11.5 |
| cpu | qwen3-8b |  | 16384 | 10.94 | 10.94 | -0.0% | 13.5 / 13.5 |
| cpu | qwen3-8b |  | 32768 | 13.19 | 13.19 | -0.0% | 16.0 / 16.0 |

- CPU 오차는 ±0.04% 이내, Metal은 −0.05 ~ −1.44%다(draft 조합의 오차가 가장 크다: draft 모델의 compute 버퍼도 조금 커진다). 1.2배 여유와 0.5 GiB 올림 뒤 `memory_bytes`는 46개 중 43개가 같고 3개(Metal + draft 4B·14B 32768, Metal 8B 32768)는 0.5 GiB 작다. 외삽 option이 `low`인 이유다.
- MLX 행은 일치가 **구성상 당연하다.** MLX 필요량 자체가 "실측 피크 + KV × 문맥"이라 같은 식으로 예측하면 같아진다. MLX의 실제 긴 문맥 메모리를 검증한 것은 아니다.
- 외장 VRAM(NVIDIA x86)과 Spark CUDA의 긴 문맥은 측정이 없어 이 검증 밖이다. Spark의 2048→8192 기울기가 Metal과 같은 2배이므로 같은 규칙을 쓴다.

## 측정하지 않은 모델의 추정식 (C8, 2026-11-15)

Hugging Face에서 가져온 모델처럼 우리가 실행해 보지 않은 카탈로그 모델은 이 실측에서 맞춘 **추정식**으로 메모리·속도·품질을 정한다. 추정값은 실측값과 같은 단위·같은 비교군에 들어가 함께 순위가 매겨지고, API 후보의 `evidence`와 reasons에 "추정"으로 표시된다. 한 모델에 실측 option이 있으면 그 플랫폼·런타임에서는 항상 실측을 쓴다.

- 입력: 위 매트릭스의 draft 없는 측정(option과 같은 장비 계열, 없으면 option이 빌려 쓰는 계열), `QUALITY_M5.json`, `KV_BYTES_PER_TOKEN.json`, 측정 파일의 구조 증적 [`MODEL_ARCHITECTURE.json`](MODEL_ARCHITECTURE.json)(파라미터 수 = 파일에 저장된 텐서의 양자화 전 원소 수, 비트/가중치 = 파일 바이트 × 8 / 파라미터 수; 캐시된 고정 파일의 sha256으로 확인).
- 검증: **leave-one-model-out.** 모델 하나를 빼고 나머지로 식을 맞춘 뒤 뺀 모델을 예측해 실측과 비교한다(품질은 같은 기반 모델의 GGUF·MLX 파일을 함께 뺀다). 형식마다 평균 절대 오차가 가장 작은 식을 골랐다. 모든 행: [`ESTIMATOR_VALIDATION.json`](ESTIMATOR_VALIDATION.json), 생성: `tools/build_rec08_cpu_inputs.py --check-estimators`.
- 측정 모델이 3개 미만인 플랫폼·런타임은 추정식이 없다. 같은 장비 계열의 속도 실측이 없는 플랫폼(NVIDIA 외장 GPU)은 속도 추정도 없다(실측 option도 속도가 없다).

### 메모리

필요량 = weights_factor × 파일 바이트 + overhead_bytes + kv_factor × KV 바이트/토큰 × 문맥. kv_factor는 실측 필요량이 KV를 세는 횟수(unified llama.cpp 2, 그 밖 1)이고, KV 바이트/토큰은 모델 구조(2 × 레이어 × KV 헤드 × head_dim × 2바이트)에서 계산한다. option의 `memory_bytes`는 실측과 같게 × 1.2 후 0.5 GiB 올림, `memory_confidence: low`.

| 플랫폼/런타임 | 선택한 식 | weights_factor | overhead | kv_factor | 모델(점) | LOO 평균 \|오차\| | 최대 \|오차\| | 다른 식 평균 | memory_bytes ≥ 실측 필요량 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `apple-metal/mlx` | unit_weights | 1.0 | 334 MiB | 1 | 5 (20) | 0.19% | 0.62% | affine 0.23%, proportional 7.58% | 20/20 |
| `apple-metal/metal` | affine | 1.00565 | 461 MiB | 2 | 5 (20) | 0.25% | 1.58% | unit_weights 0.45%, proportional 6.83% | 20/20 |
| `nvidia-spark/cuda` | affine | 1.96416 | 1314 MiB | 2 | 5 (10) | 3.94% | 8.76% | unit_weights 42.96%, proportional 15.14% | 10/10 |
| `nvidia-linux/cuda`, `nvidia-wsl/cuda` | affine | 0.96304 | 747 MiB | 1 | 5 (10) | 3.02% | 6.21% | unit_weights 3.26%, proportional 16.81% | 10/10 |
| `cpu-apple/cpu`, `cpu-linux-aarch64/cpu` | proportional | 1.90001 | 0 MiB | 1 | 5 (20) | 3.42% | 7.62% | affine 4.41%, unit_weights 53.36% | 20/20 |
| `cpu-linux/cpu`, `cpu-wsl/cpu` | proportional | 1.6201 | 0 MiB | 1 | 4 (8) | 11.15% | 39.13% | affine 17.32%, unit_weights 50.42% | 8/8 |

모델별 예측 오차(예측 − 실측) / 실측, 문맥별:

| 플랫폼/런타임 | 모델 | 2048 | 8192 | 16384 | 32768 |
| --- | --- | --- | --- | --- | --- |
| `apple-metal/mlx` | qwen3-0-6b-mlx | +0.14% | +0.32% | +0.09% | +0.15% |
| `apple-metal/mlx` | qwen3-1-7b-mlx | +0.37% | +0.28% | +0.19% | +0.10% |
| `apple-metal/mlx` | qwen3-4b-mlx | -0.62% | -0.47% | -0.36% | -0.24% |
| `apple-metal/mlx` | qwen3-8b-mlx | +0.10% | +0.08% | +0.07% | +0.06% |
| `apple-metal/mlx` | qwen3-14b-mlx | +0.04% | +0.04% | +0.03% | -0.01% |
| `apple-metal/metal` | qwen3-0-6b | +1.58% | +0.63% | +0.20% | -0.08% |
| `apple-metal/metal` | qwen3-1-7b | +0.45% | +0.08% | -0.10% | -0.26% |
| `apple-metal/metal` | qwen3-4b | +0.29% | +0.06% | -0.06% | -0.19% |
| `apple-metal/metal` | qwen3-8b | +0.10% | -0.01% | -0.08% | -0.19% |
| `apple-metal/metal` | qwen3-14b | +0.34% | +0.22% | +0.13% | +0.00% |
| `nvidia-spark/cuda` | qwen3-0-6b | +8.76% | +5.68% |  |  |
| `nvidia-spark/cuda` | qwen3-1-7b | +4.60% | +3.11% |  |  |
| `nvidia-spark/cuda` | qwen3-4b | -7.51% | -6.21% |  |  |
| `nvidia-spark/cuda` | qwen3-8b | +1.33% | +1.01% |  |  |
| `nvidia-spark/cuda` | qwen3-14b | +0.68% | +0.53% |  |  |
| `nvidia-linux/cuda`, `nvidia-wsl/cuda` | qwen3-0-6b | +6.18% | +4.12% |  |  |
| `nvidia-linux/cuda`, `nvidia-wsl/cuda` | qwen3-1-7b | +3.34% | +2.31% |  |  |
| `nvidia-linux/cuda`, `nvidia-wsl/cuda` | qwen3-4b | -6.21% | -5.11% |  |  |
| `nvidia-linux/cuda`, `nvidia-wsl/cuda` | qwen3-8b | +1.55% | +1.25% |  |  |
| `nvidia-linux/cuda`, `nvidia-wsl/cuda` | qwen3-14b | -0.01% | -0.07% |  |  |
| `cpu-apple/cpu`, `cpu-linux-aarch64/cpu` | qwen3-0-6b | +6.83% | +4.82% | +3.43% | +2.17% |
| `cpu-apple/cpu`, `cpu-linux-aarch64/cpu` | qwen3-1-7b | +6.14% | +5.11% | +3.96% | +2.70% |
| `cpu-apple/cpu`, `cpu-linux-aarch64/cpu` | qwen3-4b | -7.62% | -6.52% | -5.48% | -4.16% |
| `cpu-apple/cpu`, `cpu-linux-aarch64/cpu` | qwen3-8b | +0.72% | +2.60% | +2.33% | +1.92% |
| `cpu-apple/cpu`, `cpu-linux-aarch64/cpu` | qwen3-14b | -1.73% | +0.04% | +0.03% | +0.03% |
| `cpu-linux/cpu`, `cpu-wsl/cpu` | qwen3-0-6b | +39.13% | +23.96% |  |  |
| `cpu-linux/cpu`, `cpu-wsl/cpu` | qwen3-1-7b | +2.03% | +1.53% |  |  |
| `cpu-linux/cpu`, `cpu-wsl/cpu` | qwen3-4b | -7.74% | -6.49% |  |  |
| `cpu-linux/cpu`, `cpu-wsl/cpu` | qwen3-8b | -1.24% | +7.10% |  |  |

### 속도

추정 tok/s는 그 플랫폼 실측 `speed`와 **같은 비교군**(장비·backend·프롬프트·토큰 수)에 `estimated: true`로 들어간다. 점은 모델마다 draft 없는 측정 문맥들의 중앙값이다. 생성 속도는 토큰마다 가중치 전체를 읽으므로 파일 바이트에 반비례에 가깝다.

| 플랫폼/런타임 | 선택한 식 | 상수 | 모델 | LOO 평균 \|오차\| | 최대 \|오차\| | 다른 식 평균 |
| --- | --- | --- | --- | --- | --- | --- |
| `apple-metal/mlx` | latency | seconds_per_token=0.00100105, seconds_per_byte=1.958e-12 | 5 | 4.66% | 8.55% | bandwidth 22.45%, power 7.93% |
| `apple-metal/metal` | power | log_coefficient=22.5135, exponent=-0.809373 | 5 | 4.61% | 11.00% | latency 10.86%, bandwidth 20.81% |
| `nvidia-spark/cuda` | bandwidth | bytes_per_second=229179000000.0 | 5 | 5.38% | 12.61% | latency 8.15%, power 6.83% |
| `cpu-apple/cpu`, `cpu-linux-aarch64/cpu` | bandwidth | bytes_per_second=151645000000.0 | 5 | 9.82% | 14.89% | latency 10.71%, power 13.70% |
| `cpu-linux/cpu`, `cpu-wsl/cpu` | bandwidth | bytes_per_second=60305400000.0 | 4 | 6.25% | 13.29% | latency 13.57%, power 9.90% |

| 플랫폼/런타임 | 모델 | 실측 tok/s | 빼고 맞춘 식의 예측 | 오차 |
| --- | --- | --- | --- | --- |
| `apple-metal/mlx` | qwen3-0-6b-mlx | 447.2 | 435.7 | -2.56% |
| `apple-metal/mlx` | qwen3-1-7b-mlx | 342.3 | 341.2 | -0.33% |
| `apple-metal/mlx` | qwen3-4b-mlx | 171.9 | 186.6 | +8.55% |
| `apple-metal/mlx` | qwen3-8b-mlx | 104.5 | 98.0 | -6.29% |
| `apple-metal/mlx` | qwen3-14b-mlx | 57.2 | 60.4 | +5.59% |
| `apple-metal/metal` | qwen3-0-6b | 371.0 | 371.3 | +0.08% |
| `apple-metal/metal` | qwen3-1-7b | 265.8 | 249.2 | -6.24% |
| `apple-metal/metal` | qwen3-4b | 136.5 | 151.5 | +11.00% |
| `apple-metal/metal` | qwen3-8b | 87.7 | 82.7 | -5.70% |
| `apple-metal/metal` | qwen3-14b | 52.6 | 52.5 | -0.05% |
| `nvidia-spark/cuda` | qwen3-0-6b | 296.5 | 281.9 | -4.93% |
| `nvidia-spark/cuda` | qwen3-1-7b | 176.4 | 179.3 | +1.65% |
| `nvidia-spark/cuda` | qwen3-4b | 83.4 | 93.9 | +12.61% |
| `nvidia-spark/cuda` | qwen3-8b | 47.0 | 45.2 | -3.67% |
| `nvidia-spark/cuda` | qwen3-14b | 26.3 | 25.2 | -4.04% |
| `cpu-apple/cpu`, `cpu-linux-aarch64/cpu` | qwen3-0-6b | 213.1 | 182.3 | -14.44% |
| `cpu-apple/cpu`, `cpu-linux-aarch64/cpu` | qwen3-1-7b | 107.8 | 120.8 | +12.08% |
| `cpu-apple/cpu`, `cpu-linux-aarch64/cpu` | qwen3-4b | 54.3 | 62.3 | +14.89% |
| `cpu-apple/cpu`, `cpu-linux-aarch64/cpu` | qwen3-8b | 30.7 | 30.0 | -2.35% |
| `cpu-apple/cpu`, `cpu-linux-aarch64/cpu` | qwen3-14b | 17.6 | 16.7 | -5.35% |
| `cpu-linux/cpu`, `cpu-wsl/cpu` | qwen3-0-6b | 77.2 | 74.2 | -3.88% |
| `cpu-linux/cpu`, `cpu-wsl/cpu` | qwen3-1-7b | 48.2 | 46.6 | -3.17% |
| `cpu-linux/cpu`, `cpu-wsl/cpu` | qwen3-4b | 22.0 | 24.9 | +13.29% |
| `cpu-linux/cpu`, `cpu-wsl/cpu` | qwen3-8b | 12.4 | 11.8 | -4.67% |

### 품질

정답률 추정 = -1.3778 + 0.0885365 × ln(파라미터 수), [0, 1]로 자름. 실측과 같은 비교군(`global-mmlu@0e619dbeb342:test:ko200+en200:seed20261115:v1`)에 `estimated: true`로 들어간다. 비트/가중치 항을 더한 식은 LOO 평균 오차 0.0503로 더 나빠 쓰지 않는다(4비트대·8비트 파일이 모델 크기와 겹쳐 비트 효과를 분리할 수 없다).

| 파일 | 기반 모델 | 파라미터 | 비트/가중치 | 실측 정답률 | 기반 모델을 빼고 맞춘 식의 예측 | 오차 |
| --- | --- | --- | --- | --- | --- | --- |
| qwen3-0-6b-mlx | Qwen/Qwen3-0.6B | 0.60B | 8.7157 | 0.4050 | 0.4330 | +0.0280 |
| qwen3-0-6b | Qwen/Qwen3-0.6B | 0.75B | 8.5654 | 0.4175 | 0.4516 | +0.0341 |
| qwen3-1-7b-mlx | Qwen/Qwen3-1.7B | 1.72B | 4.5753 | 0.4900 | 0.5066 | +0.0166 |
| qwen3-1-7b | Qwen/Qwen3-1.7B | 2.03B | 5.0496 | 0.5275 | 0.5212 | -0.0063 |
| qwen3-4b | Qwen/Qwen3-4B | 4.02B | 4.9667 | 0.6250 | 0.5704 | -0.0546 |
| qwen3-4b-mlx | Qwen/Qwen3-4B | 4.02B | 4.5325 | 0.6125 | 0.5704 | -0.0421 |
| qwen3-8b | Qwen/Qwen3-8B | 8.19B | 4.9107 | 0.6300 | 0.6514 | +0.0214 |
| qwen3-8b-mlx | Qwen/Qwen3-8B | 8.19B | 4.5161 | 0.6200 | 0.6514 | +0.0314 |
| qwen3-14b | Qwen/Qwen3-14B | 14.77B | 4.8763 | 0.6850 | 0.7029 | +0.0179 |
| qwen3-14b-mlx | Qwen/Qwen3-14B | 14.77B | 4.509 | 0.6925 | 0.7029 | +0.0104 |

LOO 평균 절대 오차 0.0263, 최대 0.0546(정답률 포인트). 400문항 실측의 95% Wilson 구간 반폭(약 ±0.045~0.049)과 같은 크기다.

### 해석과 한계

- 메모리: Apple Metal·MLX는 파일 크기 + 고정 오버헤드로 1.6% 안에서 맞는다. CPU는 llama.cpp가 가중치를 CPU용 배치로 다시 담아 필요량이 파일의 약 1.6~1.9배이고(비례식), WSL2 x86 0.6B(Q8_0)는 그 재배치가 적어 +39% 과대 추정된다. 과대 추정은 후보를 덜 내는 쪽의 오차다. 모든 키에서 LOO 예측의 `memory_bytes`가 실측 필요량 이상이었다.
- 속도: LOO 평균 오차 4.6~9.8%, 최대 14.9%. 같은 비교군의 실측 option과 섞어 정렬하므로 비슷한 크기의 실측 모델과 순위가 바뀔 수 있는 크기의 오차다. reasons에 추정 사용을 남긴다.
- 품질: 기준 데이터가 **Qwen3 dense 5개 크기뿐**이다. 다른 계열(Llama, Gemma, Mistral 등)의 정답률을 Qwen3의 크기 추세로 대신하는 것은 이 증적으로 검증되지 않았고, 측정 범위(0.6~14.8B) 밖은 외삽이다. 그래서 값은 항상 "추정"으로 표시한다. MoE는 활성 파라미터와 전체 파라미터가 달라 추정하지 않는다(발견 단계 `moe_not_estimated`).
- 추정식은 option 생성과 같은 증적·같은 생성기에서 나오므로 증적이 바뀌면 함께 다시 맞춰진다(`config/rec08-cpu-inputs.demo.json`의 `estimators`).
- MLX 메모리의 문맥 의존 부분은 구성상 맞는다(MLX 필요량 자체가 실측 피크 + KV × 문맥, 위 "KV 바이트/토큰과 외삽"). 여기서 검증되는 것은 모델 간 부분(파일 크기 → 피크)이다. NVIDIA 외장 GPU 행은 Spark CUDA 측정을 외장 VRAM 방식으로 센 값이라 실제 외장 GPU로 검증된 것이 아니다(실측 option과 같은 한계, #62).

## 추천 입력으로의 변환

`config/README.ko.md` 참고. 모델·문맥마다 다음 값을 메모리 필요량으로 쓴다.

| 메모리 모델 | 필요량 |
| --- | --- |
| system (CPU) | 피크 RSS |
| unified (Metal, Spark CUDA) | 피크 RSS + GPU 장치 버퍼 |
| discrete (NVIDIA VRAM) | CUDA 장치 버퍼 + 512 MiB |

MLX(unified)는 max(피크 RSS, MLX 피크) + KV 바이트/토큰 × 문맥이다. 측정하지 않은 문맥은 위 "KV 바이트/토큰과 외삽"대로 외삽한다(`low`, 같은 계열 측정이 출발점이면 그 `speed`를 유지). 이 값에 1.2를 곱하고 0.5 GiB 단위로 올린 것이 option의 `memory_bytes`다. NVIDIA 외장 GPU는 아직 실측이 없어 Spark CUDA 버퍼를 빌려 쓰며 신뢰도는 `low`다(RTX 4080 SUPER 실측 요청: #62).

## 재현

```bash
python3 tools/measure_models.py --label <장비 라벨> [--backend cpu|metal|cuda|vulkan] \
  --contexts 2048,8192 --repeats 3 --cache <모델 캐시> --output <결과.json>
# 긴 문맥: --contexts 16384,32768 (MLX는 --backend mlx, draft는 --draft qwen3-0.6b-q8_0 --num-draft-tokens 4|3)
python3 tools/build_rec08_cpu_inputs.py --spec docs/evidence/hw05/rec08-targets.json \
  --check-extrapolation <검증 결과.json>
# 품질: pyarrow가 있는 Python으로 표본을 만들고, 모델 파일마다 실행한다
python3 tools/eval_quality.py prepare --data <Global-MMLU 리비전 0e619dbe의 en/, ko/ test parquet> --output items.json
python3 tools/eval_quality.py run --label <장비 라벨> --items items.json --catalog backend/examples/demo-models.json \
  --model-id qwen3-8b --model-path <GGUF> --profiles contracts/runtime-profiles.json --llama-archive <llama.cpp 아카이브> \
  --output docs/evidence/hw05/QUALITY_M5.json
python3 tools/eval_quality.py run ... --model-id qwen3-8b-mlx --model-path <MLX 스냅샷 디렉터리> \
  --manifests contracts/mlx-model-manifests.json --mlx-python <mlx-lm이 설치된 Python>
```
측정이 끝난 뒤 모델 캐시와 임시 디렉터리는 모두 지웠다.
