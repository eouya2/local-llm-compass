# HW speculative decoding pairs (speculative-pairs-v1)

원본은 `contracts/speculative-pairs.json`과 `contracts/speculative-pairs.schema.json`이다(최초 작성 branch는 manifest.json).
speculative-pairs.json ← contracts/speculative-pairs.json
speculative-pairs.schema.json ← contracts/speculative-pairs.schema.json

원본 bytes를 수정 없이 복사했고 manifest.json에 SHA-256을 기록했다.
GGUF(llama.cpp cpu/metal/cuda/vulkan) 초안은 카탈로그와 무관한 이 표에 `draft_checksum`과 대상의 checksum이 함께 있을 때만 허용된다(같은 tokenizer 계열 근거는 `tokenizer_evidence`).
MLX 초안은 이 표가 아니라 mlx-model-manifests의 tokenizer 파일 일치로 검사한다.
checkout에 `contracts/speculative-pairs*.json`이 있으면 `tests/test_speculative.py`가 이 복사본과 바이트 단위로 같은지 검사한다.
