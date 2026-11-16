# 런타임 프로필 고정 표 (`runtime-profiles-v2`)

서버가 설치 계획의 `changes`와 작업 lease의 `runtime`을 만들 때 쓰는 HW 소유 고정 표입니다(D4/D5). 서버는 런타임 URL·해시·크기를 직접 정하지 않고 이 표에서 그대로 가져옵니다. 추론과 학습 런타임은 `name`과 `backend`를 함께 구분합니다. 추론용 CUDA 성공은 CUDA 학습 가능성이나 학습 성능의 근거가 아닙니다.

- 데이터: [`contracts/runtime-profiles.json`](../contracts/runtime-profiles.json)
- 스키마: [`contracts/runtime-profiles.schema.json`](../contracts/runtime-profiles.schema.json) (JSON Schema Draft 2020-12)
- 검사: [`agent/tests/test_runtime_profiles.py`](../agent/tests/test_runtime_profiles.py) (`agent-test.yml`에서 실행)
- agent 패키지 사본: `agent/src/compass_agent/plan_contracts/runtime-profiles.json`(바이트 동일, 테스트로 확인)

## 대상

[llama.cpp b12110](https://github.com/ggml-org/llama.cpp/releases/tag/b12110)(commit `cd959bae99ff4bed22bef2604f45241c09bbb8c8`) 공식 prebuilt의 라이선스는 MIT입니다([LICENSE](https://github.com/ggml-org/llama.cpp/blob/b12110/LICENSE)). llama.cpp CUDA 프로필의 추가 압축 파일은 같은 release의 `cudart-llama-…` asset이며 NVIDIA CUDA 재배포 라이브러리입니다. 별도의 MLX wheel 프로필과 PyTorch CUDA 학습 wheel 프로필은 아래 절에서 구분합니다.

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
| `pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64` | linux / x86_64 | cuda (`pytorch`) | nvidia | native_host, wsl | 580.65.06 | standalone CPython + 고정 PyTorch cu130 wheel closure |
| `pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64` | linux / aarch64 | cuda (`pytorch`) | nvidia | native_host | 580.65.06 | standalone CPython(aarch64) + 고정 PyTorch cu130 aarch64 wheel closure |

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
   - 같은 `runtime.name` 안에서 CUDA 버전을 비교합니다. llama.cpp x86_64 추론은 해당하는 것 중 가장 높은 것(13 > 12)만 선택하며, 별도 PyTorch 학습 프로필과 대체하거나 합치지 않습니다.
   - GPU 메모리 예산은 장치의 `memory_pool_ids` pool(`dedicated_vram` 또는 `shared_system`)의 available bytes. pool이 없으면 GPU 후보 없음(추측 금지)
   - GPU 프로필 유일 키는 `(os, architecture, runtime.name, backend, min_driver_version)`입니다. PyTorch 학습은 관측 compute capability가 8.0 이상이어야 하며, 미확인 값으로 가능하다고 추측하지 않습니다.
- 값이 `null`(unknown), `other`, `windows`, `x86`, `armv7l`이거나 표에 없는 조합이면 프로필이 없습니다. 비슷한 플랫폼으로 대체하거나 기본 프로필을 고르지 않습니다.

## 필드

| 필드 | 의미 |
| --- | --- |
| `id` | 안정적인 프로필 id. BE id 패턴의 부분집합(`^[a-z0-9][a-z0-9-]{0,127}$`) |
| `platform.os`, `platform.architecture` | 선택 키(HW-01 값) |
| `runtime.kind/name/version/backend` | llama.cpp는 `package/llama.cpp/b12110`, MLX는 `python-wheels/mlx-lm/0.32.2/mlx`, CUDA 학습은 `python-wheels/pytorch/2.9.1+cu130/cuda` |
| `runtime.source_revision` | release tag가 가리키는 upstream commit |
| `accelerator` | CPU는 `null`. GPU는 `backend`(runtime.backend와 같음), `vendors`, `execution_contexts`, `min_driver_version`(없으면 `null`), llama.cpp `--device` 이름 `device`(`MTL0`/`CUDA0`/`Vulkan0`) |
| `artifact.source/checksum/download_bytes/installed_bytes/format` | release 또는 standalone CPython HTTPS URL, `sha256:<hex>`, 압축 파일 크기, 압축 해제 payload 합계, `tar.gz` |
| `extra_artifacts[]` | llama.cpp CUDA는 `role: cuda_runtime` 압축 파일. MLX/PyTorch는 `role: python_wheel`, `format: wheel`인 전체 의존성 closure(NVIDIA CUDA wheel 포함). 기존 MLX의 `installed_bytes`는 고정 wheel 파일 크기(`download_bytes`); 새 PyTorch CUDA profile은 실측한 비압축 일반 파일 payload 합계이며 staging에서 ZIP 목록·RECORD와 함께 재검증 |
| `entrypoint` | 압축 해제 루트 기준 `llama-completion` 또는 standalone `python/bin/python3.<minor>` 상대 경로 |
| `privilege` | `user`(관리자 권한 없음, 격리 작업 공간에만 설치) |
| `description` | 동의 화면에 보일 변경 설명 |
| `license.spdx_id`, `license.url` | llama.cpp/MLX는 MIT, PyTorch 프로필은 BSD-3-Clause 및 고정 upstream LICENSE URL. 개별 wheel 라이선스와 NVIDIA CUDA EULA는 별도 적용 |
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

## CUDA 학습 제품 프로필 v1

고정 ID는 아키텍처마다 하나입니다. `pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64`(Linux x86_64 native host 또는 WSL, 외장 GPU)와 `pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64`(Linux aarch64 native host, DGX Spark GB10 같은 통합/공유 시스템 메모리 GPU)입니다. 둘 다 runtime은 `kind=python-wheels`, `name=pytorch`, `backend=cuda`, `version=2.9.1+cu130`, 같은 recipe v1이며 NVIDIA driver **580.65.06 이상**, 관측 compute capability **8.0 이상**을 요구합니다. 두 프로필은 CPython·wheel closure·projection 규칙·bundle checksum이 각각 독립이며 한쪽의 실측·규칙을 다른 쪽에 쓰지 않습니다. aarch64에는 WSL이 없으므로 native host만 허용합니다. Spark의 기존 NGC 이미지 실험, 네이티브 Windows, 컨테이너를 이 프로필로 대체하지 않습니다.

OS 기본 ABI는 glibc 2.28 이상과 `libstdc++.so.6`, `libgcc_s.so.1`, `libz.so.1`입니다. 호스트 패키지를 자동 설치하지 않습니다. MPI·RDMA/GPUDirect Storage는 지원 범위가 아닙니다.

  기존 archive 기본 entry 상한 4096은 유지합니다. 별도 PyTorch CUDA 요청은 불변 profile의 SHA-256·개별 크기·총 payload를 검증한 뒤에만 CPython archive 8192 / wheel 32768의 유한 상한을 사용합니다. 실제 Linux CPython archive는 4563 entries이므로 기존 기본 상한으로는 준비할 수 없습니다. 전역 설정 변경이나 검사 생략은 없습니다.

준비는 사용자 권한 작업 공간에서 **standalone CPython과 전체 고정 wheel을 자동 다운로드**하고 SHA-256·크기·archive/wheel 구조와 의존성을 확인한 다음, 해당 Python 안에 offline 설치하는 방식입니다. 시스템 Python, `apt`, 시스템 CUDA toolkit 설치, driver 수정은 필요하지 않습니다. CPython은 `python-build-standalone`의 `x86_64-unknown-linux-gnu-install_only.tar.gz`이며, Torch wheel은 공식 `https://download.pytorch.org/whl/cu130/` 또는 공식 배포 mirror `https://download-r2.pytorch.org/whl/cu130/`의 URL-encoded local version `2.9.1%2Bcu130`을 사용합니다. NVIDIA 라이브러리도 `python_wheel`이지 llama.cpp의 `cuda_runtime` archive가 아닙니다.

PyTorch 자체 라이선스는 **BSD-3-Clause**입니다([v2.9.1 LICENSE](https://github.com/pytorch/pytorch/blob/v2.9.1/LICENSE)). 이 값이 모든 의존성의 라이선스를 뜻하지 않습니다. 각 wheel의 실제 배포 metadata/동봉 라이선스와 NVIDIA CUDA 라이브러리의 [EULA](https://docs.nvidia.com/cuda/eula/index.html)가 각각 적용됩니다.

### 고정 배포물 receipt

| 배포물 | 개수 / entries | 다운로드 bytes | 비압축 일반 파일 payload bytes |
| --- | --- | --- | --- |
| CPython 3.13.18 Linux x86_64 archive | 1개 / 4,563 entries | 77,155,083 | 264,234,651 |
| 전체 wheel closure | 58개 | 2,827,989,649 | 4,915,235,344 |

CPython archive SHA-256은 `50c774f6674740739f791c05a9177ed03e2fe02abebda9bca3512eb7309b37cc`, 공식 cu130 Torch cp313 wheel SHA-256은 `bdec3d5e26a472d292ec48d9d56e3feda86f3e60744cb49c92603502ba34d331`입니다. Torch wheel은 12,232 entries이며 가장 큰 단일 member는 547,757,673 bytes입니다. 각 파일의 실제 URL·SHA-256·크기는 고정 표를 따릅니다. Linux amd64 marker 환경에서 받은 전체 closure와 공개 배포 metadata로 pin을 확인했으며, 비압축 payload는 배포물 내부 일반 파일의 합계이지 pip 설치 후 총 디스크 사용량이나 GPU 메모리 요구량이 아닙니다.

#### aarch64 프로필 receipt

| 배포물 | 개수 / entries | 다운로드 bytes | 비압축 일반 파일 payload bytes |
| --- | --- | --- | --- |
| CPython 3.13.18 Linux aarch64 archive | 1개 / 4,563 entries | 59,041,869 | 185,158,266 |
| 전체 wheel closure | 58개 | 2,898,682,568 | 4,653,039,033 |

CPython archive SHA-256은 release `SHA256SUMS`의 `d25a65036d5e149db902fa52ad65878d0c00e9301360ec197832f99063087e9e`, cu130 Torch cp313 `manylinux_2_28_aarch64` wheel은 공식 index의 `32b47b951a9f4e8dc7e132bc2e2f60ac6dd236c5786c07320185bc5062ce5b92`입니다. 실제 `linux/arm64` Python 3.13 컨테이너의 `pip install --dry-run --report`로 cp313 aarch64 closure를 해석했고(순수 Python 배포물은 x86_64 closure와 같은 버전으로 고정), 받은 모든 파일을 PyPI JSON API의 SHA-256/크기와 대조했습니다([receipt](evidence/hw04/CUDA_LINUX_AARCH64_WHEEL_RECEIPT.json)). 배포물 이름·버전 58개는 x86_64와 같고 플랫폼 파일만 다릅니다.

NVIDIA가 공개한 `nvidia_cusparselt_cu13-0.8.0` aarch64 wheel은 파일명 tag가 `py3-none-manylinux2014_aarch64`인데 내부 `WHEEL`은 비표준 `py3-none-manylinux2014_sbsa`를 선언합니다. 설치기는 파일명 tag로 선택하므로, 이 **정확한 SHA-256의 wheel에 한해** 선언된 tag 집합을 profile 규칙(`wheel_tag_exceptions`)으로 허용하고 대상 호환성은 파일명 tag로 검사합니다. 바이트는 수정하지 않으며 이 예외도 bundle checksum에 결합됩니다.

[실제 Linux 소프트웨어 검증](evidence/hw04/CUDA_LINUX_SOFTWARE_PROOF.json)은 Apple arm64 호스트의 에뮬레이션된 Linux amd64 컨테이너에서 수행했습니다. 네트워크를 차단한 상태로 위 고정 배포물 전체를 제품 검사·추출·projection 함수로 준비하고, 작은 합성 Qwen3 CPU 구성의 파라미터 업데이트·어댑터 저장·새 base 재로딩 시 logits 일치를 확인했습니다. **NVIDIA 장치 실행, 실제 Qwen3-0.6B 학습, QLoRA/NF4 커널, GPU 자원 실측 및 서버 plan/consent/job E2E 검증은 아닙니다.** 이 JSON을 CUDA 학습 measurement로 등록하지 않습니다.

[aarch64 소프트웨어 검증](evidence/hw04/CUDA_LINUX_AARCH64_SOFTWARE_PROOF.json)은 Apple arm64 호스트의 네이티브(에뮬레이션 아님) `linux/arm64` 컨테이너에서 `--network none`으로 수행했습니다. 실제 제품 `CudaTrainingRunner.start()`가 고정 CPython·58개 wheel·고정 Qwen3-0.6B 파일을 검사·추출하고 native closure 확인, `--require-hashes` offline pip 설치, 설치본 projection, 데이터셋 staging까지 끝냈습니다. 이어 제품 child는 모델·데이터 pin과 고정 framework 버전을 확인한 뒤 NVIDIA driver(NVML) 경계에서 `cuda_driver_unavailable`로 멈췄습니다(CPU fallback 없음). 같은 projected interpreter·runner 환경·empty cwd에서 합성 tiny Qwen3 CPU LoRA forward/backward, adapter 저장, 새 base reload logits 일치를 확인했습니다. 고정 torch의 compile 대상은 `sm_80 sm_90 sm_100 sm_110 sm_120 compute_120`이며 GB10(CC 12.1) 전용 SASS는 없습니다. 실제 GB10에서의 실행 가능 여부는 장비 측정으로만 확인합니다. **GPU 실행·NF4 커널·통합 메모리 실측·서버 E2E 검증이 아닙니다.**

### 불변 단일 GPU runtime projection

`cuda-training-runtime-projection-v1`은 고정 CPython의 Tcl/Tk·tkinter·관련 data를 제외합니다.
`/tools/deps/lib` RUNPATH를 가진 GUI DSO를 포함한 원본 archive의 SHA-256·모든 entry 경로/크기·총 payload는
그대로 검사하지만 GUI를 staging하거나 ELF closure에 허용하지 않습니다. idlelib icon은 보존합니다.
같은 headless profile에서 사용하지 않는 **`python/share/terminfo` 전체 subtree**도 제외합니다.
이 고정 자료의 1,038개 alias 중 300개는 다른 하위 디렉터리를 가리키며 case-distinct Linux 이름도 있으므로,
버려지는 namespace 안에서만 원본 경로·정확 중복·크기·총 entry cap을 case-sensitive하게 계산합니다.
그 링크는 파일시스템에서 따라가거나 생성하지 않으며 target도 해당 subtree 안으로 정규화되어야 합니다.
실제 staging되는 runtime의 casefold 충돌 검사·동일 디렉터리 링크 제한은 그대로입니다.
`installed_bytes`는 제외 전 원본 payload의 보수적 상한입니다.

같은 정확한 CPython archive에 data로 동봉된 `pip/_vendor/distlib/`의 Windows launcher
`t32.exe`, `t64-arm.exe`, `t64.exe`, `w32.exe`, `w64-arm.exe`, `w64.exe`도 고정 경로로만 제외합니다.
전체 원본 hash·모든 entry 크기·총 payload 검증은 그대로이며 이 목록 밖의 외국 플랫폼 바이너리는 계속 거부합니다.
설치 projection의 일반 파일 읽기는 원본 pin/파일 크기에 결합된 `ReadBudget`을 사용하며 공통 reader의 제한을 해제하지 않습니다.
고정 `setuptools-84.2.1` wheel에서도 확인된 `setuptools/cli-32.exe`, `cli-64.exe`, `cli-arm64.exe`, `cli.exe`,
`gui-32.exe`, `gui-64.exe`, `gui-arm64.exe`, `gui.exe` 8개만 같은 방식으로 제외합니다.
원본 wheel의 모든 byte·RECORD는 검사하고 실제 설치본에서 import 전에 제거합니다. 각 제외 경로는
고정 wheel 이름·버전 및 profile의 source/hash와 함께 검증하므로 다른 wheel의 동명 파일을 허용하지 않습니다.

사용하지 않는 bitsandbytes CUDA/ROCm/XPU DSO, 외부 MPI/PMIx/InfiniBand/libfabric/UCX가 필요한 선택 NVSHMEM
plugin과 `nvidia-cufile==1.15.0.42`의 `libcufile_rdma.so.1`은 정확한 고정 source/경로로 제외합니다. 원본 wheel은 SHA-256·전체 파일 크기·RECORD를 먼저 검증합니다.
offline pip 후, 첫 framework import 전에 MIT/BSD 배포물인 다음 **두 DT_RUNPATH 슬롯만** 동일 길이 안에서
짧은 값과 NUL padding으로 재작성합니다. 원본 license notice와 파생 수정 고지·전후 해시를 보존하고
선택된 실제 ELF의 ABI·경로·의존성 closure를 엄격하게 재검사합니다.

| 설치본 member | 원본 RUNPATH | projection |
| --- | --- | --- |
| `bitsandbytes/libbitsandbytes_cuda130.so` | `/usr/local/cuda-13.0/targets/x86_64-linux/lib` | `$ORIGIN` |
| `nvidia/cusparselt/lib/libcusparseLt.so.0` | `$ORIGIN:` | **바이트 변경 없음**; 아래의 고정 empty-cwd 정책에 한정한 metadata view `$ORIGIN` |
| `functorch/_C.cpython-313-x86_64-linux-gnu.so` | `$ORIGIN/../torch/lib:/lib/intel64:/lib/intel64_win:/lib/win-x64:/usr/local/cuda/lib64` | `$ORIGIN/../torch/lib` |

aarch64 프로필은 실제 aarch64 ELF metadata를 같은 product reader로 검사해 정한 별도 규칙을 씁니다. interpreter는 `/lib/ld-linux-aarch64.so.1`, ELF machine은 183입니다. 제외는 bitsandbytes CUDA 118/121/124/126/128/132 변형(aarch64 wheel에는 ROCm/XPU 변형이 없음), 같은 NVSHMEM transport 7개, `libcufile_rdma.so.1`, setuptools launcher 8개, CPython GUI(`_tkinter.cpython-313-aarch64-linux-gnu.so` 포함)입니다. RUNPATH는 다음 **세 슬롯만** 재작성합니다.

| aarch64 설치본 member | 원본 RUNPATH | projection |
| --- | --- | --- |
| `bitsandbytes/libbitsandbytes_cuda130.so` (MIT) | `/usr/local/cuda-13.0/targets/sbsa-linux/lib` | `$ORIGIN` |
| `functorch/_C.cpython-313-aarch64-linux-gnu.so` (BSD-3) | `$ORIGIN/../torch/lib:/usr/local/cuda/lib64:/usr/local/lib` | `$ORIGIN/../torch/lib` |
| `torch/bin/torch_shm_manager` (BSD-3) | `$ORIGIN/../lib:/usr/local/lib` | `$ORIGIN/../lib` |
| `nvidia/cusparselt/lib/libcusparseLt.so.0` | `$ORIGIN:` | **바이트 변경 없음**; x86_64와 같은 empty-cwd metadata view |

NVIDIA SDK 라이선스에 따라 cuSPARSELt 바이너리는 수정하지 않습니다. 해당 정확한 원본 파일의 trailing-empty
RUNPATH만 `private-empty-owner-0500-v1` 정책과 함께 해석합니다. projection이 만든 private `empty-cwd`는 소유자만
접근 가능한 `0500` 빈 디렉터리이며 framework child 시작 직전에 소유권·권한·빈 상태·비-symlink 경로를 검증합니다.
모든 입출력은 절대 경로이고 로그는 별도 writable job 디렉터리로 보냅니다. 다른 파일의 empty-CWD나
absolute 경로·미확인 변수/슬롯은 계속 거부합니다.

원본 cache·staged wheel 및 NVIDIA 바이너리는 변경하지 않습니다. MIT/BSD 수정 설치본은 원본 RECORD와
같다고 표기하지 않고 license notice 참조·수정 고지·전후 해시를 기록합니다. 제외 목록·두 재작성 규칙·변경 없는
cuSPARSELt metadata 규칙·cwd 정책을 공통 `runtime_bundle_checksum`에 결합하므로 이전 정책의 실측을 재사용할 수 없습니다.

### 고정 학습 recipe v1

- Qwen3의 **마지막 8개 transformer layer**에서 `q_proj`, `v_proj`만 LoRA 대상으로 삼습니다. profile v1은 rank 8, batch 2, sequence 512, 120 iterations에 고정되며 다른 조합을 미측정 상태로 실행하지 않습니다.
- LoRA alpha는 **2 × rank**, dropout은 **0**, learning rate는 **5e-4**, seed는 **1**입니다.
- LoRA base는 **BF16**입니다. QLoRA는 bitsandbytes **NF4**, **double quantization**, **BF16 compute**를 사용합니다. 단순 CUDA import나 추론 성공을 이 학습 경로의 검증으로 보지 않습니다.
- CPython/wheel 준비·모델 파일 검증·학습 실행은 서로 구분합니다. wheel의 해시/크기 검증은 GPU 학습 측정이나 end-to-end 제품 작업 성공 증거가 아닙니다.
- `tools/measure_cuda_training_product.py --yes`는 정확한 최대 다운로드 bytes를 안내한 뒤 실행하는 **로컬 측정**입니다. `local-cuda-training-measurement-run-v1` / `scope=local_measurement` / `authorization=explicit_local_measurement_approval`을 사용하며 서버 lease를 구성하지 않습니다. 측정 JSON의 `server_consent_verified=false`는 자원 실측과 서버 plan·동의·제품 job E2E 증거를 구분합니다. 실제 서버 작업만 `agent-job-cuda-training-run-v1` / `agent_checked_server_lease` 경로를 사용합니다.
- CUDA `TrainingMetrics.peak_memory_bytes`는 전체 load/train/eval/save/reload 구간의 **Torch allocator reserved peak**인 `torch.cuda.max_memory_reserved()`입니다. `memory_metric=pytorch_cuda_max_memory_reserved`로 명시하고 allocated/reserved 두 값은 별도 evidence에 보존합니다. 이 값은 비-Torch CUDA 할당·다른 process를 포함한 전체 장치 VRAM peak가 아니며, 20%/512 MiB admission headroom도 물리 peak 실측이 아닌 정책입니다.

- aarch64(통합 메모리) 프로필의 측정 JSON은 `memory_metric=pytorch_cuda_max_memory_reserved_plus_process_peak_rss`입니다. allocator 예약 peak와 학습 프로세스 RSS high-water가 같은 시스템 메모리에서 나오므로 둘을 더한 값에 같은 20%/512 MiB 정책 여유를 적용합니다. 드라이버가 같은 페이지를 RSS에 매핑하면 이중 계산될 수 있어 과소가 아닌 보수적 상한입니다.

**두 제품 프로필 모두 GPU 학습 실측은 아직 없습니다.** `verified`는 빈 배열입니다. llama.cpp CUDA 추론이나 다른 PyTorch 버전의 성공을 이 프로필의 학습 속도·메모리·품질 수치로 전용하지 않습니다.

### 기존 Spark 개발 실험과의 경계

기존 [LoRA 기록](evidence/hw04/CUDA_TRAINING_SPARK_LORA.json), [NF4 기록](evidence/hw04/CUDA_TRAINING_SPARK_QLORA.json), [runtime metadata](evidence/hw04/CUDA_TRAINING_SPARK_RUNTIME.json)는 로컬 이미지 `sha256:af419b805f5a73ed14de1ca7ce9a18f85d9bbf7ab2c60e3b87600088f4f6fab5`의 개발 실험입니다. 당시 PyTorch는 `2.14.0a0+b2c75dd062.nv26.9.68203377`, Python은 `3.12.3`, GPU는 GB10(CC 12.1)이었으며, 제품의 Linux x86_64/aarch64 PyTorch `2.9.1+cu130` wheel closure와 다릅니다. 이 기록은 새 aarch64 제품 프로필의 실측으로도 쓰지 않습니다.

그 실험은 64회, rank 8, 마지막 8개 layer의 `q_proj/v_proj`, batch 1, sequence 128, learning rate 0.0005, **seed 17**, CC0 dataset revision `85575f5ada9a2f39228c577641218eac27426e4c`를 사용했습니다. 제품 recipe v1의 seed 1이나 새 dataset revision으로 소급해 표기하지 않습니다. 학습 loop 시간은 모델 다운로드·로딩·전후 생성·재로딩 시간을 포함하지 않으며, 기존 기록은 제품 동의/lease/취소/result 업로드의 종단 간 성공이나 독립 일반화 평가의 증거가 아닙니다.
