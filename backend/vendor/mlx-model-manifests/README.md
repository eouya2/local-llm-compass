# HW MLX 모델 manifest (mlx-model-manifests-v1)

원본은 `chore/remove-smollm3-agent`(feature/15-llama-speculative에서 SmolLM3 제거)의 `contracts/mlx-model-manifests.json`과 `contracts/mlx-model-manifests.schema.json`이다(revision은 manifest.json).
mlx-model-manifests.json ← contracts/mlx-model-manifests.json
mlx-model-manifests.schema.json ← contracts/mlx-model-manifests.schema.json

원본 Git blob bytes를 수정 없이 복사했고 manifest.json에 SHA-256을 기록했다.
항목마다 (model_id, revision)의 Hugging Face repo와 loader가 읽는 파일 전체(`path`, `source`, `checksum`, `size_bytes`)를 고정한다.
서버(`model_manifests.py`)는 카탈로그의 `format`="mlx" revision을 `{repo, revision, files:[{path, checksum, size_bytes}]}` canonical JSON의 SHA-256이 카탈로그 checksum과 같고 파일 크기 합이 `size_bytes`일 때만 추천·계획·배정하며, 그 `files`를 `Lease.model.files`에 그대로 복사한다.
checkout에 `contracts/mlx-model-manifests*.json`이 있으면 `tests/test_model_manifests.py`가 이 복사본과 바이트 단위로 같은지 검사한다.
