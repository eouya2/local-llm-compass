# HW-04 고정 런타임 프로필 표 (runtime-profiles-v2)

원본은 `feature/15-mlx-runtime`의 `contracts/runtime-profiles.json`과 `contracts/runtime-profiles.schema.json`이다(revision은 manifest.json).
runtime-profiles.json ← contracts/runtime-profiles.json
runtime-profiles.schema.json ← contracts/runtime-profiles.schema.json

원본 Git blob bytes를 수정 없이 복사했고 manifest.json에 SHA-256을 기록했다.
플랫폼(os, architecture)마다 CPU 프로필이 정확히 하나 있고, GPU 프로필(Metal·CUDA·Vulkan)과 MLX 프로필(mlx-lm, Apple Silicon)은 `accelerator`와 `extra_artifacts`(CUDA archive 또는 Python wheel)를 가진다.
서버는 최신 capability report의 관측값으로 `runtime_profiles.select_runtimes`를 적용해 MLX·GPU 프로필(장치 vendor·실행 context·드라이버 하한 일치)을 먼저(MLX → Metal → CUDA → Vulkan), 플랫폼의 CPU 프로필을 마지막에 고른다. 일치가 없으면 프로필이 없으며 추측하지 않는다.
checkout에 `contracts/runtime-profiles*.json`이 있으면 `tests/test_runtime_profiles.py`가 이 복사본과 바이트 단위로 같은지 검사한다.
