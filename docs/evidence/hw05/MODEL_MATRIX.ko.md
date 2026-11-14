# HW-05 모델 매트릭스: 데모 모델 6종의 CPU·GPU 실측

> **각 수치는 표에 적힌 그 장비 1대에서만 측정한 값이다.** 다른 장비로 일반화할 때는 `tools/build_rec08_cpu_inputs.py` 규칙(같은 아키텍처·메모리 모델이면 신뢰도 medium, 다른 장비 값을 빌려 쓰면 low)을 따른다. Refs #16.

측정 도구: [`tools/measure_models.py`](../../../tools/measure_models.py). 런타임은 서버가 lease하는 `contracts/runtime-profiles.json`의 llama.cpp b12110 아티팩트와 같다(sha256 대조).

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
| SmolLM3-3B Q4_K_M | 2048 | 3.85 / 74.6 | 3.25 / 29.0 | 2.08 + 0.40 / 152.5 | 3.07 + 2.18 / 107.8 |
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
| SmolLM3-3B | 152.5 / 162.9 | — | **222.4 / 225.5** | — | **107.8 / 107.7** | — |
| Qwen3-4B | 135.0 / 136.5 | 107.5 / 107.5 (0.43) | **183.1 / 182.2** | 175.1 / 175.2 | **83.4 / 83.6** | 81.1 / 77.0 (0.43) |
| Qwen3-8B | 87.7 / 86.9 | 85.8 / 85.5 (0.43) | 106.9 / 106.9 | **131.0 / 131.3** | 47.0 / 47.0 | **65.4 / 69.9** (0.49) |
| Qwen3-14B | 53.0 / 52.6 | 48.7 / 48.5 (0.27) | 61.2 / 61.1 | **76.8 / 76.6** | 26.3 / 26.4 | **33.1 / 33.3** (0.26) |

- **Apple:** MLX가 모든 크기에서 llama.cpp Metal보다 15–46% 빠르다. draft는 8B·14B에서만 이득이고, 1.7B·4B에서는 오히려 느리다.
- **NVIDIA(Spark):** llama.cpp CUDA를 쓰고, draft는 8B(+39–49%)와 14B(+26%)에서만 쓴다.
- **추천 입력은 이 비교를 그대로 따른다.** 생성기가 같은 모델·문맥에서 draft 있음과 없음 중 빠른 구성만 option으로 남긴다.
- 이 표는 일반 문장 프롬프트 기준이다. draft 효과는 출력이 예측하기 쉬울수록 크다. M5 Metal 8B로 코드 프롬프트를 실행하면 87 → 136 tok/s(수락률 80%)였다(#80의 `docs/evidence/hw04/LLAMA_SPEC_M5_METAL_JOB.json`).
- vLLM 0.31(Spark에 설치된 것)은 이 도구가 아니라 별도 스크립트로 측정했다(128토큰 greedy, 3회 중앙값). 같은 스크립트로 잰 llama.cpp `llama-server`보다 빠르지 않았다: 0.6B는 vLLM FP8 182 vs llama.cpp 281 tok/s, 14B는 vLLM AWQ 26.2 vs 26.1 tok/s.

## 해석

- **GPU 오프로드는 같은 장비의 CPU보다 훨씬 빠르다.**
  - M5 Metal 14B 53.0 tok/s는 같은 장비 CPU(17.4 tok/s)의 약 3.0배, MLX+draft 76.8 tok/s는 약 4.4배다.
  - Spark CUDA 0.6B 296 tok/s는 Spark CPU 측정(11-13, 88 tok/s)의 약 3.4배다. 이 Spark CPU 값은 당시 도구 기본값인 물리 코어 전부(20개, Cortex-X925와 A725 혼합)로 잰 것이라, M5처럼 스레드를 줄이면 더 빨라질 수 있다(미측정).
- **arm64 CPU는 가중치를 `CPU_REPACK`으로 한 번 더 복사**해서 피크 RSS가 파일 크기의 약 2배다.
  - x86_64(WSL2)는 같은 모델에서 RSS가 11–15% 작았다.
  - Metal은 파일을 그대로 매핑하므로 14B 기준 8.85 GiB로 CPU의 절반 수준이다.
- **Spark CUDA는 가중치를 GPU 버퍼(CUDA0)로 복사**한다. 통합 메모리 장비이므로 추천 입력은 RSS와 장치 버퍼를 더한 값을 쓴다. 매핑된 파일 페이지는 회수될 수 있어 실제 필요량은 이보다 작을 수 있지만, 보수적인 쪽을 택했다.

## 추천 입력으로의 변환

`config/README.ko.md` 참고. 모델·문맥마다 다음 값을 메모리 필요량으로 쓴다.

| 메모리 모델 | 필요량 |
| --- | --- |
| system (CPU) | 피크 RSS |
| unified (Metal, Spark CUDA) | 피크 RSS + GPU 장치 버퍼 |
| discrete (NVIDIA VRAM) | CUDA 장치 버퍼 + 512 MiB |

이 값에 1.2를 곱하고 0.5 GiB 단위로 올린 것이 option의 `memory_bytes`다. NVIDIA 외장 GPU는 아직 실측이 없어 Spark CUDA 버퍼를 빌려 쓰며 신뢰도는 `low`다(RTX 4080 SUPER 실측 요청: #62).

## 재현

```bash
python3 tools/measure_models.py --label <장비 라벨> [--backend cpu|metal|cuda|vulkan] \
  --contexts 2048,8192 --repeats 3 --cache <모델 캐시> --output <결과.json>
```
측정이 끝난 뒤 모델 캐시와 임시 디렉터리는 모두 지웠다.
