# Hugging Face 모델 찾기 (HF_PLAN C6·C7)

측정한 고정 카탈로그(curated)는 그대로 기본 경로입니다. 이 기능은 신뢰하는 게시자의 Hugging Face 저장소에서
GGUF 파일·MLX 스냅샷을 찾아 **파일 자체의 메타데이터**(GGUF 헤더, MLX `config.json`·safetensors 헤더)로 구조를 읽고,
소유자가 고른 것을 카탈로그에 `origin: discovered`로 추가합니다. 사용자 PC에서 모델을 실행해 비교하지 않습니다.
코드: `model_discovery.py`, 정책: `config/model-discovery.json`, migration: `0008_model_discovery`.

## API (소유자 credential, catalog:write)

`POST /api/v1/model-discovery` — Idempotency-Key 불필요(보내면 무시). 호출마다 새 검색 결과.

```json
요청 {"format": "gguf" | "mlx", "query": "qwen3" (0..100자, 생략=""), "limit": 1..30 (12),
      "report_id": "<내 capability report>" (선택, 추정치용), "context_length": 512..131072 (8192)}
200  {"discovery_id": "disc_…", "format", "query", "publishers": [...],
      "found": [Model + {"in_catalog": bool, "estimate": null | {context_length, memory_bytes,
                 generation_tokens_per_second|null, quality_score|null, platform_id, backend}}],
      "excluded": [{"repo", "file": str|null, "reason"}], "fetched_at"}
```

- 502 `HF_UNAVAILABLE`(`code`와 `details[0].code`): 네트워크 오류, 429, 5xx. 저장소 하나의 4xx(파일 없음 등)는
  `metadata_unreadable` 제외로 처리하고 검색은 계속합니다. 실패하면 discovery·카탈로그에 아무것도 쓰지 않습니다.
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
| `architecture` | `{family, parameters, layers, kv_heads, head_dim, context_length, bits_per_weight}` |
| `hf` | `{repo, url, downloads, likes, fetched_at}` (discovered만) |
| `files` | discovered MLX만: 스냅샷 파일 목록(경로순). curated MLX는 고정 manifest를 씀 |

- `family`: GGUF `general.architecture` / MLX `config.json`의 `model_type`.
- `parameters`: 그 파일에 저장된 텐서의 양자화 전 원소 수. GGUF는 헤더 tensor info 합, MLX는 safetensors 헤더에서
  packed uint32 가중치를 bits(층별 override 우선)로 풀고 scales/biases를 뺀 값. 그래서 임베딩을 공유하는 Qwen3 0.6B/1.7B는
  MLX(lm_head 없음)가 GGUF보다 작습니다.
- `layers`/`kv_heads`/`head_dim`/`context_length`: GGUF `<arch>.block_count`, `.attention.head_count_kv`,
  `.attention.key_length`(없으면 embedding_length/head_count), `.context_length` / MLX `num_hidden_layers`,
  `num_key_value_heads`, `head_dim`(없으면 hidden_size/num_attention_heads), `max_position_embeddings`.
- `bits_per_weight` = size_bytes × 8 / parameters (소수 4자리).
- curated 10개도 고정 파일에서 읽은 `architecture`를 가집니다. KV 바이트/토큰(2×layers×kv_heads×head_dim×2)은
  `docs/evidence/hw05/KV_BYTES_PER_TOKEN.json`과 같습니다(114688/114688/147456/147456/163840). 기존 DB의 curated 행은
  migration 0008이 같은 값으로 채웁니다.
- model_id: `hf-` + `<repo>/<파일 stem>`(MLX는 repo)의 소문자 slug. 128자를 넘으면 앞부분 + sha256 10자리.
- revision = 저장소 commit sha. GGUF checksum = LFS sha256, source = `resolve/<sha>/<path>`.
  MLX checksum = `{repo, revision, files[path, checksum, size_bytes]}` canonical JSON의 sha256(contracts/mlx-model-manifests와 같음),
  LFS가 아닌 작은 파일은 내려받아 sha256을 계산합니다(파일당 16 MiB 상한).

## 검색·선택 규칙

1. 형식별 게시자마다 `list_models(author, search=query, filter=gguf|mlx, pipeline_tag=text-generation, sort=downloads, limit)`.
   모든 게시자 결과를 다운로드 수 내림차순으로 합쳐 `found`가 `limit`개가 될 때까지 8개씩 병렬로 검사합니다.
2. `model_info(files_metadata=True)`(토큰 없이 공개 메타데이터만). `gated` → 제외, 라이선스 태그가 정책 목록에 없으면 제외.
3. GGUF: 단일 파일만. 양자화 선호 Q4_K_M, Q5_K_M, Q4_K_S, Q6_K, Q8_0. 헤더의 parameters가 1.5B 미만이면 Q8_0 우선
   (Q8_0, Q4_K_M, Q5_K_M, Q4_K_S, Q6_K)으로 다시 고릅니다. 4bit 미만 양자화는 후보가 아닙니다. mmproj/imatrix 파일 제외.
4. 헤더는 HTTP Range로 4 MiB부터 두 배씩, 최대 16 MiB까지 읽습니다(어휘 배열은 건너뜀).
5. MLX: 저장소 이름이 `-4bit`(1.5B 이상) / `-8bit`(1.5B 미만). config의 quantization bits가 이름과 달라도 제외.
   파일은 `*.safetensors`, `*.json`, `*.jinja`, `*.txt`, `*.model`, `*.tiktoken`(README·LICENSE·숨김 파일 제외, 최대 64개).
6. chat template: GGUF `tokenizer.chat_template`, MLX `chat_template.jinja`/`.json` 또는 `tokenizer_config.json`의 `chat_template`.

제외 코드(고정): `license_not_allowed`, `gated`, `architecture_unsupported`(런타임 목록 밖, 재귀/하이브리드 구조,
층마다 다른 KV head), `moe_not_estimated`(MoE 계열 또는 expert 수 > 0), `split_gguf_unsupported`, `no_allowed_quant`,
`no_chat_template`, `too_large`(agent `MAX_ARTIFACT_BYTES` 48 GiB 초과), `metadata_unreadable`.

## 정책 파일과 지원 아키텍처

`config/model-discovery.json`(compose가 `/etc/compass/model-discovery.json`에 읽기 전용 마운트, `MODEL_DISCOVERY_POLICY`).
게시자·라이선스·양자화·크기 상한과 런타임별 아키텍처를 담습니다. 아키텍처 목록은 고정 소스에서 생성합니다.

- llama.cpp b12110 (`cd959bae…`): `src/llama-arch.cpp`의 `LLM_ARCH_NAMES` 전체에서 `llm_arch_is_recurrent`/`_hybrid`/`_diffusion`이
  참인 이름, 비생성 모델(임베딩·인코더·TTS·OCR·draft head, 수동 목록), MoE 계열(수동 목록)을 뺀 것.
- mlx-lm 0.32.2 (`93e6d4a6…`): `mlx_lm/models/*.py` 중 `class Model(`을 정의한 모듈 + `mlx_lm/utils.py` `MODEL_REMAPPING` 키에서
  재귀 상태(ArraysCache/MambaCache)를 쓰는 모듈과 MoE 계열(수동 목록)을 뺀 것.

다시 생성:

```bash
cd backend
python model_discovery.py ../config/model-discovery.json --llama-arch <llama.cpp b12110 src/llama-arch.cpp> \
  --mlx-models <mlx-lm 0.32.2 mlx_lm/models> --mlx-utils <mlx-lm 0.32.2 mlx_lm/utils.py>
```

## 시험

- `tests/test_model_discovery.py`(네트워크 없음): `tests/fixtures/hf/recorded-api.json`의 실제 HF API 응답(2026-11-15 기록,
  ModelInfo가 읽는 필드만)과 합성 GGUF/safetensors 헤더로 검색·정렬·선택, 모든 제외 코드, 헤더 파싱·Range 증가·상한,
  MLX digest·lease, HF 장애(5xx·429·연결 오류) 처리, 정책 생성, curated architecture와 migration backfill.
- `tests/test_model_discovery_database.py`(PostgreSQL): 저장·가져오기·재전송·멱등성, 기존 파일 재사용, MLX lease,
  소유자 인증(권한 없음·runner 403, LOCAL_OWNER_TOKEN 401/200), `report_id` 추정치(C8 `estimate_record`와 같은 값, 타인 report 404),
  502 시 무기록, 불변성.
- 실제 실행(2026-11-15, huggingface.co): curated 10개를 고정 revision에서 다시 읽어 revision·checksum(MLX digest 포함)·
  크기·양자화·architecture가 모두 같음을 확인했습니다.
