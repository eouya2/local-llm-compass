# Hugging Face 모델 찾기 (HF_PLAN C6·C7)

측정한 고정 카탈로그(curated)는 그대로 기본 경로입니다. 이 기능은 신뢰하는 게시자의 Hugging Face 저장소에서
GGUF 파일·MLX 스냅샷을 찾아 **파일 자체의 메타데이터**(GGUF 헤더, MLX `config.json`·safetensors 헤더)로 구조를 읽고,
소유자가 고른 것을 카탈로그에 `origin: discovered`로 추가합니다. 사용자 PC에서 모델을 실행해 비교하지 않습니다.
코드: `model_discovery.py`, 정책: `config/model-discovery.json`, migrations: `0008_model_discovery`·`0014_model_file_sets`.

## API (소유자 credential, catalog:write)

`POST /api/v1/model-discovery` — Idempotency-Key 불필요(보내면 무시). 호출마다 새 검색 결과.

```json
요청 {"format": "gguf" | "mlx", "query": "qwen3" (0..100자, 생략=""), "limit": 1..30 (12),
      "report_id": "<내 capability report>" (선택, 추정치용), "context_length": 512..131072 (8192)}
200  {"discovery_id": "disc_…", "format", "query", "publishers": [...],
      "found": [Model + {"in_catalog": bool, "estimate": null | {context_length, memory_bytes,
                 generation_tokens_per_second|null, quality_score|null, platform_id, backend}}],
      "excluded": [{"repo", "file": str|null, "reason"}], "fetched_at",
      "status": "completed"|"partial", "errors": ["공개 실패 단계·종류, 최대 32개"]}
```

- 검색은 공유 90초 기한과 개별 최대 5초 timeout을 적용하며 SDK pagination/backoff로 프록시 기한을 넘기지 않습니다.
- 일부 목록·저장소·양자화 수집이 실패해도 완전히 검증한 파일은 `status: partial`과 `errors`로 보존하며 가져올 수 있습니다.
  미완성 shard나 파일을 모델로 돌려주지 않습니다. `completed`도 요청한 제한 표본의 완료이지 HF 전체 탐색이 아닙니다.
- 502 `HF_UNAVAILABLE`(`code`와 `details[0].code`): 네트워크·기한·429·5xx 오류가 있고 검증을 완료한 artifact가 하나도 없을 때.
  이때 discovery·카탈로그에 아무것도 쓰지 않습니다. 저장소 하나의 4xx는 `metadata_unreadable` 제외로 처리합니다.
- 404: 없는/타인의 `report_id`. 503: 정책 파일이 없거나 형식이 틀림.
- `in_catalog`: 같은 checksum의 활성 카탈로그 revision이 있음(예: Qwen/Qwen3-8B-GGUF Q4_K_M = curated `qwen3-8b`).
- `estimate`: `report_id`가 있을 때 C8 추정기(`recommendation_adapter.estimate_record`)의 값. 실측이 아님.
- 결과는 `model_discoveries`에 24시간 보관합니다(소유자별). 가져오기는 그 결과에 있던 레코드만 받습니다.

`POST /api/v1/model-discovery/{discovery_id}/import` — Idempotency-Key 필수(다른 소유자 POST와 같음).

```json
요청 {"model_ids": ["hf-…", ...]}  (1..30개, 중복 불가)
201  {"imported": ["<카탈로그 model_id>", ...]}  (요청 순서)
```

- 각 레코드를 활성 `origin: discovered` revision으로 등록합니다. 추천은 다른 카탈로그 행과 똑같이 고려합니다.
- 같은 파일(checksum)이 이미 다른 id로 활성 상태면 새로 등록하지 않고 그 id를 돌려줍니다.
- 이미 가져온 같은 id·revision은 다시 확인만 합니다(hf 다운로드 수·시각이 달라도 재등록하지 않음).
  비활성화한 revision은 다시 활성화하지 않습니다(카탈로그 규칙).
- 404: 없는/타인의/만료된 discovery. 400 `NOT_IN_DISCOVERY`(`/model_ids/<i>`): 그 결과에 없던 id.

## 레코드 (C6)

카탈로그 Model에 선택 필드가 추가됩니다(목록·조회 응답에는 항상 키가 있음).

| 필드 | 값 |
| --- | --- |
| `origin` | `curated`(기본) / `discovered` |
| `architecture` | `{family, parameters, layers, kv_heads, head_dim, context_length, bits_per_weight, active_parameters, is_moe, attention_layers, recurrent_state_bytes, cache_type, tensor_types}` |
| `hf` | `{repo, url, downloads, likes, fetched_at}` (discovered만) |
| `files` | discovered MLX 또는 분할 GGUF의 전체 파일 목록(경로순, 최대 512개). 진짜 단일 GGUF는 기존처럼 null |

- `family`: GGUF `general.architecture` / MLX `config.json`의 `model_type`.
- `parameters`: 그 파일에 저장된 텐서의 양자화 전 원소 수. GGUF는 헤더 tensor info 합, MLX는 safetensors 헤더에서
  packed uint32 가중치를 bits(층별 override 우선)로 풀고 scales/biases를 뺀 값. 그래서 임베딩을 공유하는 Qwen3 0.6B/1.7B는
  MLX(lm_head 없음)가 GGUF보다 작습니다.
- `layers`/`kv_heads`/`head_dim`/`context_length`: GGUF `<arch>.block_count`, `.attention.head_count_kv`,
  `.attention.key_length`(없으면 embedding_length/head_count), `.context_length` / MLX `num_hidden_layers`,
  `num_key_value_heads`, `head_dim`(없으면 hidden_size/num_attention_heads), `max_position_embeddings`.
- `bits_per_weight` = size_bytes × 8 / parameters (소수 4자리).
- `active_parameters`: MoE만. 토큰 하나가 거치는 파라미터 = expert가 아닌 텐서 + routed expert 텐서 × 토큰당 사용 expert 수 / expert 수.
  expert 텐서는 GGUF `*_exps`(공유 expert `*_shexp`는 항상 사용), MLX `….switch_mlp.*`/`….experts.*`(공유 `shared_expert(s)`는 항상 사용).
  수는 GGUF `<arch>.expert_count`/`.expert_used_count`, MLX `num_experts`(`num_local_experts`/`n_routed_experts`/`moe_num_experts`)와
  `num_experts_per_tok`(`experts_per_token`/`moe_topk`). dense 모델은 null. 수를 정확히 계산하지 못한 MoE도 `is_moe: true`,
  `active_parameters: null`로 남겨 속도를 미상으로 처리합니다. 모든 expert 가중치는 메모리에 상주해야 합니다.
  하이브리드의 `attention_layers`는 실제 attention 층 수, `recurrent_state_bytes`는 시퀀스당 고정 recurrent 상태입니다.
  `cache_type: unknown`은 dense KV 메모리로 대신 계산해 fit을 주장하면 안 됩니다.
- curated 10개도 고정 파일에서 읽은 `architecture`를 가집니다. KV 바이트/토큰(2×layers×kv_heads×head_dim×2)은
  `docs/evidence/hw05/KV_BYTES_PER_TOKEN.json`과 같습니다(114688/114688/147456/147456/163840). 기존 DB의 curated 행은
  migration 0008이 같은 값으로 채웁니다.
- model_id: `hf-` + `<repo>/<파일 stem>`(MLX는 repo)의 소문자 slug. 128자를 넘으면 앞부분 + sha256 10자리.
- revision = 저장소 commit sha. 단일 GGUF checksum = LFS sha256, source = `resolve/<sha>/<path>`이며 기존 ID는 바뀌지 않습니다.
  분할 GGUF는 원본 상대 파일명을 보존하고 첫 shard가 실행 진입점입니다. checksum은 MLX와 같은 canonical manifest digest,
  source는 `tree/<sha>`입니다. 전체 shard 헤더에서 parameter/expert 수를 합산하며 파일 번호·개수·전체 tensor 수·중복 이름과
  겹치는 메타데이터의 일치 여부를 검증합니다. 한 shard만 읽어서 전체 모델 크기나 구조를 추측하지 않습니다.
  MLX checksum = `{repo, revision, files[path, checksum, size_bytes]}` canonical JSON의 sha256입니다.
  LFS가 아닌 작은 파일은 내려받아 sha256을 계산합니다(파일당 16 MiB 상한).

## 검색·선택 규칙

1. 형식별 허용 게시자·검색어·다운로드 순서·limit의 공식 모델 목록 API를 병렬 조회합니다.
   대화형 API는 기한이 있는 단일 `/api/models` 페이지를 쓰며 SDK의 자동 pagination/backoff를 사용하지 않습니다.
   `pipeline_tag=text-generation`은 강제하지 않으며 선택 `num_parameters` 범위도 전달할 수 있습니다. 다운로드 수순으로 병합해 제한 수까지 검사합니다.
   허용 게시자의 정확한 `org/repo`를 입력하면 목록 검색 없이 그 저장소를 직접 검증합니다. 라이선스·아키텍처·해시 검사는 생략하지 않습니다.
2. `model_info(files_metadata=True)`의 공개 또는 환경 credential로 허용된 메타데이터를 읽습니다.
   `gated` 또는 정책에 없는 라이선스는 계속 제외합니다. 게시자 목록 확장은 라이선스 우회를 의미하지 않습니다.
3. GGUF: 저장소당 첫 양자화만 고르지 않고 정책의 모든 Q2/Q3/Q4/Q5/Q6/Q8·IQ·MXFP4·NVFP4 artifact를 반환합니다.
   같은 모델의 작은 양자화도 유지합니다. mmproj/imatrix/draft/MTP/EAGLE 보조 파일은 본 모델로 선택하지 않습니다.
   `CodeFault`·`RecursiveSI`는 조사한 공개 NVFP4 GGUF를 제공하는 community conversion 게시자입니다.
   NVIDIA 공식 배포물이나 성능 측정이라는 뜻이 아니며 같은 라이선스·pin·checksum·구조 검사를 거칩니다.
   분할 set은 전부 검증되어야 하며 불완전하거나 서로 다른 set을 결합하지 않습니다.
   한 artifact의 잘못된 헤더는 나머지 정상 양자화를 숨기지 않습니다.
4. GGUF 헤더는 HTTP Range로 4 MiB부터 최대 16 MiB까지 읽고, 어휘 배열은 건너뜁니다.
   모든 shard에서 실제 tensor type을 검사해 제거된/미지원 타입은 거부하고 `tensor_types`에 정렬해 보존합니다.
   MXFP4/NVFP4라는 파일명만으로는 인정하지 않고 각각 실제 type 39/40을 요구합니다.
   혼합 텐서 모델도 `tensor_types`로 backend 제약을 적용합니다. **고정 llama.cpp Metal은 NVFP4를 지원하지 않습니다.**
   CPU/CUDA 지원과 NVIDIA GPU 보유만으로 native Blackwell 최적화나 실제 성능을 보장하지 않습니다.
5. MLX: 이름의 `-4bit`/`-8bit`와 파라미터 크기 규칙 대신 config의 전역·층별 `mode/bits/group_size`와
   safetensors의 packed weight/scales dtype·shape를 검사합니다. affine 2/3/4/5/6/8bit(그룹 32/64/128),
   MXFP4(4/32), NVFP4(4/16), MXFP8(8/32)를 지원합니다. FP4/FP8 scales는 U8이며 affine biases를 넣지 않습니다.
   root `model*.safetensors`와 root tokenizer/config만 선택합니다. nested checkpoint, adapter, vision 전용 weights,
   Python 코드는 제외합니다. index가 있으면 실제 root tensor의 경로 맵과 정확히 일치해야 합니다.
   큰 분할 snapshot도 전체 헤더를 검사하되 가중치 헤더는 저장소당 최대 4개씩 병렬로 읽습니다.
   외부 ModelOpt/compressed-tensors 선언은 알려진 매핑과 native packed layout 둘 다 맞아야 합니다.
   TensorRT용 safetensors를 GGUF 실행기에 전달하거나 원격 모델 코드를 실행하지 않습니다.
6. chat template: GGUF `tokenizer.chat_template`, MLX root `chat_template.jinja`/`.json` 또는
   `tokenizer_config.json`의 `chat_template`. aggregate 모델은 최대 **256 GiB·512파일**이며 runtime/archive의 48 GiB 보안 상한과 별개입니다.

내부 `evaluate(...)`는 항상 `{"records": [...], "excluded": [...]}`를 반환합니다.
네트워크/기한 오류가 뒤늦게 발생해도 이미 완성한 artifact를 보존하고 선택적인 `errors` 목록을 붙입니다.
live와 수동 discovery 모두 partial을 명시하고 완전히 검증된 결과만 보존합니다. 오류가 있고 완성 artifact가 전혀 없으면 수동 API는 502·무기록입니다.

제외 코드는 `license_not_allowed`, `gated`, `architecture_unsupported`, `split_gguf_unsupported`
(분할 자체가 아니라 불완전/잘못된 set), `no_allowed_quant`, `no_chat_template`, `too_large`, `metadata_unreadable`입니다.
기존 `moe_not_estimated` 코드는 저장 호환용으로 남지만 active 수 미상만으로 새 모델을 제외하지 않습니다.

## 정책 파일과 지원 아키텍처

`config/model-discovery.json`(compose가 `/etc/compass/model-discovery.json`에 읽기 전용 마운트, `MODEL_DISCOVERY_POLICY`).
게시자·라이선스·양자화·크기 상한과 런타임별 아키텍처를 담습니다. 아키텍처 목록은 고정 소스에서 생성합니다.

- llama.cpp b12110 (`cd959bae…`): 고정 `LLM_ARCH_NAMES`와 비생성/재귀/확산 제외 목록을 사용합니다.
  Qwen3Next/Qwen3.5는 예외적으로 아무 구조나 허용하는 것이 아니라 해당 loader의 full-attention 주기 또는
  `attention.recurrent_layers`와 SSM 차원에서 attention 층·F32 convolution/recurrent 상태 크기를 계산합니다.
  MTP 층은 trunk attention/cache 층 수에 포함하지 않습니다.
- mlx-lm 0.32.2 (`93e6d4a6…`): root loader 규칙과 native quantization을 따릅니다.
  Qwen3Next/Qwen3.5의 convolution history는 실제 가중치의 float dtype을 보수적으로 반영하며 delta state는 F32입니다.
  필수 cache 차원이 없으면 `cache_type: unknown`으로 남깁니다. 미지원 재귀 모델을 일반 dense 모델로 가장하지 않습니다.
- `hybrid_architectures`는 위 코드로 cache 구조를 해석하는 두 Qwen 계열만 별도로 기록하며 정책 재생성에도 유지합니다.
  근거(모두 고정 revision):
  https://github.com/ggml-org/llama.cpp/blob/cd959bae99ff4bed22bef2604f45241c09bbb8c8/src/models/qwen3next.cpp ,
  https://github.com/ggml-org/llama.cpp/blob/cd959bae99ff4bed22bef2604f45241c09bbb8c8/src/models/qwen35.cpp ,
  https://github.com/ggml-org/llama.cpp/blob/cd959bae99ff4bed22bef2604f45241c09bbb8c8/src/llama-hparams.cpp ,
  https://github.com/ggml-org/llama.cpp/blob/cd959bae99ff4bed22bef2604f45241c09bbb8c8/ggml/include/ggml.h ,
  https://github.com/ggml-org/llama.cpp/blob/cd959bae99ff4bed22bef2604f45241c09bbb8c8/ggml/src/ggml-metal/ggml-metal-device.m ,
  https://github.com/ml-explore/mlx-lm/blob/93e6d4a6447b3080861985947f0820e76fcb957d/mlx_lm/utils.py ,
  https://github.com/ml-explore/mlx-lm/blob/93e6d4a6447b3080861985947f0820e76fcb957d/mlx_lm/models/qwen3_next.py ,
  https://github.com/ml-explore/mlx-lm/blob/93e6d4a6447b3080861985947f0820e76fcb957d/mlx_lm/models/qwen3_5.py ,
  https://github.com/ml-explore/mlx-lm/blob/93e6d4a6447b3080861985947f0820e76fcb957d/mlx_lm/models/gated_delta.py .

다시 생성:

```bash
cd backend
python model_discovery.py ../config/model-discovery.json --llama-arch <llama.cpp b12110 src/llama-arch.cpp> \
  --mlx-models <mlx-lm 0.32.2 mlx_lm/models> --mlx-utils <mlx-lm 0.32.2 mlx_lm/utils.py>
```

## 시험

- `tests/test_model_discovery.py`(네트워크 없음): recorded HF API + 합성 헤더로 기존 단일 ID/checksum,
  모든 양자화 보존·오류 격리, 160 GiB split manifest/전체 헤더/중복 tensor 검증, 실제 tensor type,
  MLX 2/3/4/5/6/8bit·native FP4 layout/root 선택/index, unknown-active MoE, hybrid cache 산식,
  부분 완료 후 네트워크 오류 보존을 검사합니다.
- `tests/test_model_discovery_database.py`(PostgreSQL): 저장·가져오기·재전송·멱등성, 기존 파일 재사용, MLX lease,
  소유자 인증(권한 없음·runner 403, LOCAL_OWNER_TOKEN 401/200), `report_id` 추정치(C8 `estimate_record`와 같은 값, 타인 report 404),
  502 시 무기록, 불변성.
  일부 양자화의 네트워크 오류 뒤에도 완성 파일만 가져올 수 있는지 검증합니다.
- 실제 실행(2026-11-15, huggingface.co): curated 10개를 고정 revision에서 다시 읽어 revision·checksum(MLX digest 포함)·
  크기·양자화·architecture가 모두 같음을 확인했습니다.
