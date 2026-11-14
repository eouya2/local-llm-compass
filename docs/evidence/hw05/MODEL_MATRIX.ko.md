# HW-05 모델 매트릭스: 데모 모델 6종의 CPU·GPU 실측

> **각 수치는 표에 적힌 그 장비 1대에서만 측정한 값이다.** 다른 장비로 일반화할 때는 `tools/build_rec08_cpu_inputs.py` 규칙(같은 아키텍처·메모리 모델이면 신뢰도 medium, 다른 장비 값을 빌려 쓰면 low)을 따른다. Refs #16.

측정 도구: [`tools/measure_models.py`](../../../tools/measure_models.py). 런타임은 서버가 lease하는 `contracts/runtime-profiles.json`의 llama.cpp b12110 아티팩트와 같다(sha256 대조).

## 원본

| 파일 | 장비 | 런타임 프로필 | 반복 |
| --- | --- | --- | --- |
| `MODEL_MATRIX_M5.json` | Apple M5 Max, 128 GiB, macOS arm64 | `llama-cpp-b12110-cpu-macos-aarch64` | 3 |
| `MODEL_MATRIX_M5_METAL.json` | 같은 장비 | `llama-cpp-b12110-metal-macos-aarch64` (MTL0) | 3 |
| `MODEL_MATRIX_SPARK_CUDA_1..4.json` | DGX Spark GB10, 128 GiB 통합 메모리, Linux arm64 | `llama-cpp-b12110-cuda13-linux-aarch64` (CUDA0, cudart 13.4) | 1 |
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
| Qwen3-0.6B Q8_0 | 2048 | 1.54 / 12.1* | 1.04 / 77.2 | 1.11 + 0.52 / **292.9** | 1.92 + 1.11 / **296.5** |
| | 8192 | 2.19 / 17.7* | 1.69 / 77.8 | 1.76 + 1.18 / 299.8 | 2.59 + 1.77 / 298.0 |
| Qwen3-1.7B Q4_K_M | 2048 | 2.35 / 3.5* | 2.11 / 48.7 | 1.55 + 0.53 / 201.5 | 2.39 + 1.55 / 176.4 |
| | 8192 | 2.99 / 6.5* | 2.77 / 48.2 | 2.21 + 1.19 / 216.9 | 3.06 + 2.21 / 176.6 |
| SmolLM3-3B Q4_K_M | 2048 | 3.85 / 13.5* | 3.25 / 29.0 | 2.08 + 0.40 / 110.6 | 3.07 + 2.18 / 107.8 |
| | 8192 | 4.27 / 8.1* | 3.67 / 28.9 | 2.50 + 0.83 / 118.1 | 3.51 + 2.61 / 107.7 |
| Qwen3-4B Q4_K_M | 2048 | 5.06 / 11.6* | 4.32 / 22.0 | 2.75 + 0.59 / 94.2 | 3.89 + 2.91 / 83.4 |
| | 8192 | 5.91 / 3.5* | 5.17 / 22.1 | 3.59 + 1.44 / 88.2 | 4.75 + 3.76 / 83.6 |
| Qwen3-8B Q4_K_M | 2048 | 9.16 / 5.8* | 8.15 / 12.5 | 5.11 + 0.60 / 58.0 | 5.97 + 4.96 / 47.0 |
| | 8192 | 9.81 / 3.2* | 8.30 / 12.4 | 5.96 + 1.45 / 60.2 | 6.83 + 5.80 / 47.0 |
| Qwen3-14B Q4_K_M | 2048 | 16.48 / 3.2* | — | 8.85 + 0.64 / **35.8** | 9.73 + 8.61 / **26.3** |
| | 8192 | 17.13 / 2.1* | — | 9.78 + 1.59 / 37.2 | 10.68 + 9.56 / 26.4 |

\* **M5 CPU의 tok/s는 신뢰할 수 없다.** 측정 시점에 다른 작업 때문에 1분 load average가 32–39였다(JSON의 `load_average_1m_before`). 2026-11-13 같은 장비의 부하가 낮은 측정에서는 0.6B 83 tok/s, 14B 12.7 tok/s였다(n_ctx 확인 전 도구). 메모리(피크 RSS)는 두 측정이 0.1% 이내로 같았다.

## 해석

- **GPU 오프로드는 같은 장비의 CPU보다 훨씬 빠르다.**
  - M5 Metal 14B 35.8 tok/s는 부하가 낮던 CPU 측정(12.7 tok/s)의 약 2.8배다.
  - Spark CUDA 0.6B 296 tok/s는 Spark CPU 측정(11-13, 88 tok/s)의 약 3.4배다.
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
