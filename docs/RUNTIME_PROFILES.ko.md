# 런타임 프로필 고정 표 (`runtime-profiles-v2`)

서버가 설치 계획의 `changes`와 작업 lease의 `runtime`을 만들 때 쓰는 HW 소유 고정 표입니다(D4/D5). 서버는 런타임 URL·해시·크기를 직접 정하지 않고 이 표에서 그대로 가져옵니다. GPU가 있으면 GPU 프로필을, 없거나 쓸 수 없으면 CPU 프로필을 씁니다.

- 데이터: [`contracts/runtime-profiles.json`](../contracts/runtime-profiles.json)
- 스키마: [`contracts/runtime-profiles.schema.json`](../contracts/runtime-profiles.schema.json) (JSON Schema Draft 2020-12)
- 검사: [`agent/tests/test_runtime_profiles.py`](../agent/tests/test_runtime_profiles.py) (`agent-test.yml`에서 실행)
- agent 패키지 사본: `agent/src/compass_agent/plan_contracts/runtime-profiles.json`(바이트 동일, 테스트로 확인)

## 대상

[llama.cpp b12110](https://github.com/ggml-org/llama.cpp/releases/tag/b12110)(commit `cd959bae99ff4bed22bef2604f45241c09bbb8c8`) 공식 prebuilt만 담습니다. 라이선스는 MIT입니다([LICENSE](https://github.com/ggml-org/llama.cpp/blob/b12110/LICENSE)). CUDA 프로필의 추가 압축 파일(cudart·cuBLAS 라이브러리)은 같은 release의 `cudart-llama-…` asset이며 NVIDIA CUDA 재배포 라이브러리입니다.

| 프로필 id | os / arch | backend | GPU vendor | 실행 환경 | 최소 driver | asset (+추가) |
| --- | --- | --- | --- | --- | --- | --- |
| `llama-cpp-b12110-cpu-macos-aarch64` | macos / aarch64 | cpu | — | — | — | `llama-b12110-bin-macos-arm64.tar.gz` |
| `llama-cpp-b12110-cpu-linux-x86-64` | linux / x86_64 | cpu | — | — | — | `llama-b12110-bin-ubuntu-x64.tar.gz` |
| `llama-cpp-b12110-cpu-linux-aarch64` | linux / aarch64 | cpu | — | — | — | `llama-b12110-bin-ubuntu-arm64.tar.gz` |
| `llama-cpp-b12110-metal-macos-aarch64` | macos / aarch64 | metal | apple | native_host | — | CPU와 같은 macOS arm64 asset(Metal 포함) |
| `llama-cpp-b12110-cuda13-linux-aarch64` | linux / aarch64 | cuda | nvidia | native_host | 580.65.06 | `…-ubuntu-cuda-13.4-arm64` + `cudart-…-cuda-13.4-arm64` |
| `llama-cpp-b12110-cuda13-linux-x86-64` | linux / x86_64 | cuda | nvidia | native_host, wsl | 580.65.06 | `…-ubuntu-cuda-13.4-x64` + `cudart-…-cuda-13.4-x64` |
| `llama-cpp-b12110-cuda12-linux-x86-64` | linux / x86_64 | cuda | nvidia | native_host, wsl | 570.26 | `…-ubuntu-cuda-12.8-x64` + `cudart-…-cuda-12.8-x64` |
| `llama-cpp-b12110-vulkan-linux-x86-64` | linux / x86_64 | vulkan | amd, intel | native_host | — | `llama-b12110-bin-ubuntu-vulkan-x64.tar.gz` |
| `llama-cpp-b12110-vulkan-linux-aarch64` | linux / aarch64 | vulkan | amd, intel | native_host | — | `llama-b12110-bin-ubuntu-vulkan-arm64.tar.gz` |

네이티브 Windows는 범위 밖이라 프로필이 없습니다. Windows 사용자는 WSL2에서 agent를 실행하며, HW-01에서 `system.os = linux`, `execution_context = wsl`이므로 Linux x86_64 CPU 프로필과 CUDA x86_64 프로필(WSL 허용)에 해당합니다. Vulkan 프로필은 WSL을 허용하지 않습니다.

### 압축 파일 측정값 (2026-11-14, agent 자체 검사·추출 규칙으로 실측)

모든 asset을 내려받아 SHA-256과 크기를 GitHub release digest와 대조한 뒤, agent의 `inspect_file_artifact`(경로 안전성·같은 디렉터리 symlink만 허용·entrypoint 바이너리 헤더 확인)와 runner의 `_extract`로 실제 압축 해제했습니다. `installed_bytes`는 일반 파일 payload 합계이며 추출 결과 바이트 합과 일치했습니다. 모든 llama 압축 파일의 entrypoint는 `llama-b12110/llama-completion`입니다.

| asset | download_bytes | installed_bytes | 파일 / symlink |
| --- | --- | --- | --- |
| `llama-b12110-bin-macos-arm64.tar.gz` | 16650691 | 42092502 | 43 / 18 |
| `llama-b12110-bin-ubuntu-cuda-13.4-arm64.tar.gz` | 163315223 | 211769510 | 46 / 10 |
| `cudart-llama-b12110-bin-ubuntu-cuda-13.4-arm64.tar.gz` | 552521396 | 718801936 | 3 / 0 |
| `llama-b12110-bin-ubuntu-cuda-13.4-x64.tar.gz` | 168275993 | 232568406 | 52 / 10 |
| `cudart-llama-b12110-bin-ubuntu-cuda-13.4-x64.tar.gz` | 440232657 | 603362352 | 3 / 0 |
| `llama-b12110-bin-ubuntu-cuda-12.8-x64.tar.gz` | 187314621 | 246070310 | 52 / 10 |
| `cudart-llama-b12110-bin-ubuntu-cuda-12.8-x64.tar.gz` | 594371477 | 868893264 | 3 / 0 |
| `llama-b12110-bin-ubuntu-vulkan-x64.tar.gz` | 35858360 | 99395798 | 52 / 10 |
| `llama-b12110-bin-ubuntu-vulkan-arm64.tar.gz` | 29168359 | 76864558 | 46 / 10 |

**cudart 압축 파일 구조.** `llama-b12110/`가 아니라 자기 최상위 디렉터리(`cudart-llama-b12110-bin-ubuntu-cuda-<ver>-<arch>/`)에 `libcudart.so.<major>`, `libcublas.so.<major>`, `libcublasLt.so.<major>` 세 파일만 있고 symlink·라이선스 파일은 없습니다. `libggml-cuda.so`는 RUNPATH `$ORIGIN`으로 `libcudart.so.13`·`libcublas.so.13`·`libcuda.so.1`(드라이버)을 찾으므로, 같은 runtime 디렉터리에 함께 풀어도 라이브러리가 바이너리 "옆"에 오지 않습니다. 그래서 agent는 두 압축 파일을 같은 `runtime/`에 풀고(서로 덮어쓰면 `archive_path_collision`) Linux GPU 실행에서 entrypoint 디렉터리와 추가 압축 파일의 라이브러리 디렉터리를 이 작업 전용 `LD_LIBRARY_PATH`로 지정합니다. 드라이버(`libcuda.so.1`, WSL은 `/usr/lib/wsl/lib`)는 시스템 loader 설정에서 찾습니다.

## 선택 규칙

1. **CPU**: HW-01 `system.os.value`와 `system.architecture.value`가 프로필 `platform`과 정확히 같은 CPU 프로필(`accelerator: null`) 하나. (os, architecture)마다 정확히 하나입니다.
2. **GPU**(서버 `select_runtimes`, 계약 C2): 같은 플랫폼의 GPU 프로필 중 다음을 모두 만족하는 것을 CPU보다 앞에 둡니다.
   - 어떤 `gpu_inventory.devices[*]`의 관측 `vendor`가 `accelerator.vendors`에 있음
   - 관측 `system.execution_context`가 `accelerator.execution_contexts`에 있음(unknown은 macOS/Apple에서만 native_host로 취급)
   - `min_driver_version`이 있으면 그 장치의 관측 `driver_version`이 점으로 나눈 정수 비교로 이상
   - x86_64 CUDA는 해당하는 것 중 가장 높은 것(13 > 12)만
   - GPU 메모리 예산은 장치의 `memory_pool_ids` pool(`dedicated_vram` 또는 `shared_system`)의 available bytes. pool이 없으면 GPU 후보 없음(추측 금지)
- 값이 `null`(unknown), `other`, `windows`, `x86`, `armv7l`이거나 표에 없는 조합이면 프로필이 없습니다. 비슷한 플랫폼으로 대체하거나 기본 프로필을 고르지 않습니다.

## 필드

| 필드 | 의미 |
| --- | --- |
| `id` | 안정적인 프로필 id. BE id 패턴의 부분집합(`^[a-z0-9][a-z0-9-]{0,127}$`) |
| `platform.os`, `platform.architecture` | 선택 키(HW-01 값) |
| `runtime.kind/name/version/backend` | `package` / `llama.cpp` / `b12110` / `cpu`·`metal`·`cuda`·`vulkan` |
| `runtime.source_revision` | release tag가 가리키는 upstream commit |
| `accelerator` | CPU는 `null`. GPU는 `backend`(runtime.backend와 같음), `vendors`, `execution_contexts`, `min_driver_version`(없으면 `null`), llama.cpp `--device` 이름 `device`(`MTL0`/`CUDA0`/`Vulkan0`) |
| `artifact.source/checksum/download_bytes/installed_bytes/format` | GitHub release asset HTTPS URL, `sha256:<hex>`, 압축 파일 크기, 압축 해제 payload 합계, `tar.gz` |
| `extra_artifacts[]` | 같은 runtime 디렉터리에 함께 푸는 추가 압축 파일. 현재 CUDA의 `role: cuda_runtime` 하나. 필드는 `artifact`와 같음 |
| `entrypoint` | 압축 해제 루트 기준 `llama-completion` 상대 경로 |
| `privilege` | `user`(관리자 권한 없음, 격리 작업 공간에만 설치) |
| `description` | 동의 화면에 보일 변경 설명 |
| `license.spdx_id`, `license.url` | `MIT`, tag 고정 LICENSE URL |
| `verified[]` | 저장소에 있는 실제 실행 증적만 인용(`developer_cpu_smoke` / `developer_gpu_smoke`). 빈 배열은 미검증 |

## lease `runtime` (D5 v2)

서버는 선택한 프로필에서 다음 객체를 만들어 lease에 그대로 싣습니다. agent는 자기 패키지 표에서 같은 `profile_id`의 프로필로 이 객체를 다시 만들어 **정확히** 같은지 비교합니다(다르면 `RUNTIME_PROFILE_MISMATCH`).

```text
profile_id, name, version, backend, source, checksum, download_bytes, installed_bytes, format,
entrypoint, source_revision, license(=license.spdx_id), accelerator(=프로필 그대로, CPU는 null),
extra_artifacts(=프로필 그대로, CPU는 [])
```

## 계획 `changes` 항목 매핑

| `PlanChange` | 프로필 |
| --- | --- |
| `kind` | `runtime.kind` (`python-wheels`는 `package`로 투영) |
| `name` | `runtime.name` |
| `version` | `runtime.version` |
| `download_bytes` | `artifact.download_bytes` + `extra_artifacts[*].download_bytes` |
| `privilege` | `privilege` |
| `description` | `description` |

## MLX 프로필 (`mlx-lm-0-32-2-macos-aarch64`)

- `runtime.kind = python-wheels`, `name = mlx-lm`, `version = 0.32.2`, `backend = mlx`, `source_revision` = ml-explore/mlx-lm 태그 v0.32.2 커밋(`93e6d4a6…`). `accelerator = {backend: mlx, vendors: [apple], execution_contexts: [native_host], min_driver_version: null, device: gpu}`.
- `artifact`: python-build-standalone CPython 3.13.18 aarch64 `install_only` 압축 파일(25,598,083 B, 압축 해제 66,324,323 B 실측), `entrypoint = python/bin/python3.13`.
- `extra_artifacts`: `mlx-lm==0.32.2`, `mlx==0.32.4`, `mlx-metal==0.32.4`의 의존성 전체(38개 wheel, sdist 없음)를 CPython 3.13·macOS 26 arm64 기준으로 `uv pip compile`로 고정하고 PyPI JSON의 URL·sha256·크기를 기록했습니다(`installed_bytes = download_bytes`). 모든 파일을 내려받아 sha256·크기를 확인했습니다. mlx/mlx-metal wheel이 `macosx_26_0_arm64`이므로 agent는 macOS 26 미만이면 다운로드 전에 `GPU_UNAVAILABLE`로 거절합니다.
- agent 실행: CPython 압축 파일 검사·추출 → wheel 검사(메타데이터, 태그, RECORD 해시, 의존성 closure 완전성) → `pip install --isolated --no-index --no-deps --require-hashes`(네트워크 없음) → `python -I -m mlx_lm generate`(chat template, `enable_thinking: false`, `--temp 0`, seed, `--max-kv-size` = context, 프롬프트는 stdin). 설치 실패는 `RUNTIME_INSTALL_FAILED`입니다.
- 모델은 lease `model.files`의 파일 목록으로 받으며, 카탈로그 checksum은 정렬된 파일 목록의 canonical JSON sha256입니다(스키마 설명 참고). 큐레이션 모델은 `contracts/mlx-model-manifests.json`의 목록, 서버가 Hugging Face에서 발견해 추가한 모델은 서버가 같은 규칙으로 만든 목록이며, agent는 어느 쪽이든 표를 대조하지 않고 목록에서 digest를 다시 계산해 checksum과 비교합니다. 각 파일 source는 `https://huggingface.co/<repo>/resolve/<revision>/<path>`, 크기 합 = `size_bytes`, `config.json`과 최상위 `*.safetensors`가 없으면 다운로드 전에 `MODEL_NOT_ALLOWED`입니다.
- lease의 선택 필드 `speculative = {draft_model: <MLX lease model>, num_draft_tokens: 1..8}`(없음/null = 미사용)는 draft 모델을 대상 모델과 같은 규칙으로 검증·캐시하고 `--draft-model`/`--num-draft-tokens`로 넘깁니다. tokenizer 파일 checksum이 대상과 다르면 `DRAFT_TOKENIZER_MISMATCH`입니다. `Performance:` 줄 끝에는 `speculative=none|draft:<model_id>/<N>`이 붙습니다.

## llama.cpp 추측 디코딩 (speculative decoding, GGUF draft)

- lease의 선택 필드 `speculative = {draft_model: <GGUF lease model, lease.model과 같은 8개 키>, num_draft_tokens: 1..8}`. draft 형식은 대상과 같아야 합니다(MLX 대상 ↔ MLX draft, llama.cpp 대상 ↔ GGUF draft, 다르면 `DRAFT_MODEL_NOT_ALLOWED`). 형식이 틀린 블록은 `SPECULATIVE_CONFIG_INVALID`입니다.
- agent는 runner 요청에 `speculative = {draft: <artifact id draft-model>, num_draft_tokens}`를 넣고, adapter를 `llama-server-cpu-b12110`/`llama-server-gpu-b12110`, entrypoint를 같은 압축 파일의 `llama-b12110/llama-server`(프로필 entrypoint `llama-completion`의 형제)로 바꿉니다. llama.cpp 프로필 9개가 쓰는 고정 압축 파일 8개 모두에 `llama-server`가 있음을 sha256과 함께 확인했습니다(`docs/evidence/hw04/LLAMA_SPEC_M5_METAL_JOB.json`).
- draft GGUF는 대상과 같은 캐시 규칙(같은 고정값이면 같은 캐시 항목)으로 받고, 둘 다 staging에서 다시 해시한 뒤 실행 전에 GGUF tokenizer 메타데이터(`tokenizer.ggml.model`, `tokenizer.ggml.tokens`, `tokenizer.ggml.merges`)의 digest를 비교합니다. 다르면 실행 없이 `DRAFT_TOKENIZER_MISMATCH`입니다.
- 실행: `llama-server --model <target> --model-draft <draft> --spec-type draft-simple --spec-draft-n-max N --ctx-size <context> --parallel 1`, CPU는 `--device none --gpu-layers 0 --no-op-offload --spec-draft-device none --spec-draft-ngl 0`, GPU는 `--device <device> --gpu-layers 999 --spec-draft-device <device> --spec-draft-ngl 999`, `--host 127.0.0.1 --port 0`(포트는 서버가 고르고 로그의 `listening on`에서 읽음), 작업 디렉터리 안 0600 `--api-key-file`, `--no-webui --no-slots --jinja --reasoning-format none --cache-ram 0 --fit off --offline`. `/health`가 200이 되면 요청 하나를 보냅니다: chat template 모델은 `/v1/chat/completions`(user 한 턴, `temperature 0`, seed, `max_tokens`; template이 `enable_thinking`을 읽으면 `chat_template_kwargs: {"enable_thinking": false}`, `/no_think`만 지원하면 system 메시지), template이 없으면 `/completion`(원문 프롬프트). 답은 `output.txt`, 성능은 응답 `timings`(`prompt_n`/`prompt_per_second`, `predicted_n`/`predicted_per_second`, `draft_n`/`draft_n_accepted`)입니다. 이후 SIGTERM을 보내며 서버는 0으로 종료해야 합니다(최대 30초 뒤 SIGKILL).
- 성공 조건: 종료 코드 0, 로그의 `n_ctx_slot`이 요청 context와 같음, 답과 timings 존재(없으면 `RUNNER_OUTPUT_INVALID`), GPU는 대상과 draft 모두 같은 device에서 `offloaded N/N`(아니면 `GPU_UNAVAILABLE`/`GPU_OFFLOAD_INCOMPLETE`). 추측 디코딩이 없는 작업은 기존 `llama-completion` 경로 그대로입니다.
- 업로드 로그: `GPU offload: device MTL0, 37/37 layers; draft device MTL0, 29/29 layers`, `Performance: … speculative=draft:<model_id>/<N>`(load_ms는 `unknown`), `Draft acceptance: <accepted>/<drafted> drafted tokens accepted (<pct>%)`.
- 측정 도구: `tools/measure_models.py --backend <cpu|metal|cuda|vulkan> --draft <GGUF model id> --num-draft-tokens N`은 샘플마다 같은 방식의 일회성 `llama-server`로 원문 프롬프트를 greedy로 한 번 요청하고 `runtime.speculative`를 기록합니다. 성공 조건은 그대로(종료 0, `n_ctx_slot`, 생성 토큰, GPU에서 대상과 draft 모두 전부 offload)입니다.

## `verified`의 의미와 한계

각 항목은 `docs/evidence/hw04/`의 실제 기록과 runner 요청 예시(`agent/examples/*-smoke-*.json`)를 가리킵니다. 테스트는 기록 시각, 요청 경로·런타임 SHA-256·OS/아키텍처·성공 종료(`state = succeeded`, `returncode = 0`)·`execution_context`를 대조하고, GPU 항목은 같은 device에 `offloaded N/N`이 기록됐는지도 확인합니다.

| 프로필 | 증적 | 실행 환경 |
| --- | --- | --- |
| CPU macOS aarch64 | `M5_MAX.json` | Apple M5 Max, 실행 환경 필드 미기록(`null`) |
| CPU Linux x86_64 | `REMOTE_LINUX.json#/hosts/wsl2_linux_x86_64` | WSL2(`wsl`). 네이티브 Linux x86_64 실행은 미검증 |
| CPU Linux aarch64 | `REMOTE_LINUX.json#/hosts/dgx_spark_linux_aarch64` | DGX Spark 계열 네이티브 host, CPU 경로만 |
| Metal macOS aarch64 | `GPU_M5_MAX_METAL.json#/runs/metal_development` | Apple M5 Max, Qwen3-0.6B Q8_0, 29/29 layer MTL0 |
| CUDA·Vulkan 5종 | 없음(`[]`) | 실제 GPU 실행 증적 전 |

CPU 세 기록은 upstream CI 전용 260K 모델 16 token smoke입니다. 어느 기록도 서버 동의나 모델 품질 근거가 아니며, Metal 기록의 처리량은 한 장비·한 번의 개발자 측정입니다.

## 갱신 절차

런타임 버전이나 asset을 바꿀 때는 runner 고정값(`runner_contract.py`의 `SOURCE_REVISION`·버전 상수, `agent/examples/*-smoke-*.json`)과 이 표를 같은 PR에서 바꾸고, 새 asset은 실제로 내려받아 위 측정값 표를 다시 계산합니다. 예시와 프로필의 (os, architecture, backend, checksum) 집합이 다르면 테스트가 실패합니다. 새 실행 증적이 없으면 `verified`는 비워 둡니다. backend 사본(`backend/vendor/runtime-profiles/`)도 바이트 동일하게 갱신합니다.

```bash
PYTHONUTF8=1 PYTHONPATH=agent/src python -m pytest agent/tests/test_runtime_profiles.py -q
```

## CUDA 학습: Spark의 기존 로컬 framework image

`agent/src/compass_agent/cuda_training_child.py`는 PyTorch·Transformers·PEFT의 실제 native CUDA 학습 worker입니다. LoRA는 bf16 base, QLoRA는 bitsandbytes NF4·double quantization·bf16 compute를 사용합니다. 같은 greedy 설정으로 학습 전/후 응답과 validation loss를 측정하고, adapter를 safetensors로 저장한 뒤 새 base에 재로딩해 출력이 정확히 같은지 확인합니다. CC0 예제의 반복 학습 사실을 외우는 실험이며 독립 일반화 평가가 아닙니다.

확인한 기존 로컬 이미지 ID는 `sha256:af419b805f5a73ed14de1ca7ce9a18f85d9bbf7ab2c60e3b87600088f4f6fab5`입니다. registry RepoDigest는 없으므로 다운로드 가능한 OCI 배포물이나 Python wheel-closure 프로필로 취급하지 않습니다. 설치된 버전은 PyTorch `2.14.0a0+b2c75dd062.nv26.9.68203377`, Transformers `5.17.0`, PEFT `0.21.2`, Accelerate `1.15.0`, bitsandbytes `0.50.2`, safetensors `0.8.0`, tokenizers `0.23.2`입니다. NVIDIA GB10 CUDA 장치와 compute capability 12.1을 확인했습니다. worker는 이 버전·장치 범위가 아니면 학습을 거부합니다.

재현 도구 `tools/measure_cuda_training.py`는 위 이미지 안에서 실행하며, 측정된 CC0 revision **`85575f5ada9a2f39228c577641218eac27426e4c`**만 허용합니다. 형식 이름을 정정한 현재 `8b8c774e...` manifest를 과거 측정에 몰래 대입하지 않습니다. [측정 당시 데이터](https://github.com/eouya2/local-llm-compass/tree/4419f171959574aa74621046a29d72620b7b76eb/datasets/compass-ko-sample-v1)를 `git archive 4419f171959574aa74621046a29d72620b7b76eb datasets/compass-ko-sample-v1`로 추출하고 worker·재현 도구와 함께 **자기 임시 작업 디렉터리**에 둡니다. 이 디렉터리만 `/job`으로 mount합니다. `--download-model`은 공개 `Qwen/Qwen3-0.6B@c1899de289a04d12100db370d81485cdf75e47ca`를 그 안에 내려받습니다. worker는 네트워크를 쓰지 않고 모델 각 파일·CC0 manifest/파일의 크기와 SHA-256을 검사합니다. 시스템 패키지·드라이버·기존 이미지는 변경하지 않습니다.

```sh
# 위 이미지에서 실행. /job 전체가 소유한 임시 디렉터리여야 합니다.
python /job/tools/measure_cuda_training.py --workspace /job \
  --dataset /job/datasets/compass-ko-sample-v1 \
  --worker /job/agent/src/compass_agent/cuda_training_child.py --download-model
```

기본 측정은 workload별 64회, rank 8, 마지막 8개 layer의 q_proj/v_proj, batch 1, sequence 128, 학습률 0.0005, seed 17입니다. 각 child는 600초로 제한하며 LoRA/QLoRA를 별도 프로세스로 실행합니다. 입력 허용 상한은 200회/rank 32/batch 4/sequence 512/학습률 0.001입니다. 결과의 `metrics`는 현재 C13 `TrainingMetrics` 필드와 같고, 추가 `evidence`에는 버전·정밀도·학습 손실·모델/데이터 무결성·재로딩 결과를 분리합니다.

**제품 dispatch는 연결되지 않았습니다.** 현재 제품 lease는 모델 형식 gguf/mlx와 llama.cpp/mlx-lm runtime만 허용하고 학습 validator는 MLX를 요구합니다. CUDA 후보를 열려면 (1) 공개 safetensors 모델 파일 manifest, (2) 배포 가능한 SHA-256 고정 Python/CUDA wheel closure 또는 registry digest·license·크기·장치 조건을 갖춘 OCI runtime 계약, (3) backend 계획/동의/lease의 명시적인 CUDA 학습 binding, (4) agent의 검증된 데이터 다운로드·bounded process·갱신/취소/result 업로드 dispatch를 함께 구현해야 합니다. 기존 MLX 필드에 CUDA 값을 넣거나 로컬 이미지의 존재만으로 지원 가능 후보를 만들지 않습니다.

측정 이미지 안의 Python은 `3.12.3`입니다(호스트 Python 버전과 별개). `seconds`/`seconds_per_iter`는 GPU 동기화를 포함한 **학습 loop만**의 시간이며 모델 로딩·전후 생성·새 base 재로딩 시간은 포함하지 않습니다. 이 이미지에서는 0.6B 모델의 첫 load/reload도 수분이 걸렸으므로 이 수치를 전체 작업 지연으로 표시하면 안 됩니다. bitsandbytes는 CUDA 13.4 전용 binary가 없어 13.2 binary를 선택했다고 보고했습니다. NF4는 패키지 import가 아니라 실제 학습과 동일 정밀도의 새 base 재로딩까지 성공한 기록만 근거로 삼습니다. 특히 `prepare_model_for_kbit_training`이 비양자화 layer를 fp32로 바꾸므로 reload에도 같은 준비를 적용해야 합니다.

실제 Spark 측정(동일 Qwen3 0.6B revision·CC0 revision·위 기본 64회 설정):

| workload | validation loss 전 → 후 | 키워드 적중 전 → 후 | 학습 s/iter | GPU peak allocated bytes | adapter 파일 합계 bytes | 새 base 재로딩 |
| --- | --- | --- | --- | --- | --- | --- |
| LoRA bf16 | 4.43240 → 0.58442 | 0/8 → 5/8 | 0.026730 | 1,440,537,600 | 1,321,253 | greedy 출력 일치 |
| QLoRA NF4 | 4.62175 → 0.58641 | 0/8 → 6/8 | 0.032439 | 1,115,090,944 | 1,321,253 | greedy 출력 일치 |

원문 응답 쌍·validation loss·학습 손실 64개·adapter 크기/SHA-256·모델 파일 무결성은 [LoRA 기록](evidence/hw04/CUDA_TRAINING_SPARK_LORA.json), [NF4 기록](evidence/hw04/CUDA_TRAINING_SPARK_QLORA.json)에 있습니다. [runtime metadata](evidence/hw04/CUDA_TRAINING_SPARK_RUNTIME.json)는 정확한 버전·이미지 ID·두 실행의 worker SHA-256과 제품 dispatch의 남은 계약을 구분합니다. 이 증적은 native framework 실험이지 제품 작업 생성/동의/lease/취소/result 업로드의 종단 간 성공 증거는 아닙니다.
