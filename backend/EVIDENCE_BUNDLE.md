# 작업 증적 내보내기 (`evidence-bundle-v3`)

소유자는 빈 JSON 객체와 `Idempotency-Key`로 `POST /api/v1/jobs/{job_id}/evidence-bundle`을 호출한다.
응답에는 JSON manifest, `schema_version: "evidence-bundle-v3"`, manifest의 SHA-256(canonical JSON)이 들어 있다.
같은 키로 다시 요청하면 같은 응답을 반환한다. 단, 구버전 번들이 저장된 키는 원문을 재전송하지 않고 409를 반환하므로 새 키로 다시 내보낸다. 내보내기는 감사 이벤트(`job.evidence_exported`)에 기록된다.
스키마는 `models.EvidenceManifest`, 예시는 `examples/api.json`의 `EvidenceBundle`을 참고한다.

## manifest 필드

| 필드 | 내용 |
| --- | --- |
| `job` | id, 상태, workload, `backend`/`backend_version`, `quantization`, `context_length`, `batch_size` |
| `model` | `id`, `revision`, `checksum`, `format`, `license`(허용 목록에 있을 때만, 아니면 null) |
| `runtime` | lease에 저장된 정확한 런타임 profile: `profile_id`, `name`, `version`, `backend`, `checksum`, `source_revision`, `license`. claim 전이면 null |
| `training` | 동의한 학습 설정: `dataset_revision`, `lora_rank`, `num_layers`, `iters`, `max_seq_length`. 추론은 null |
| `dataset` | `id`, `revision`, `format`, `checksum`(train 파일), `license`, `manifest_checksum`(작업에 고정한 dataset manifest 바이트) |
| `training_metrics` | 학습 설정·소요 시간·메모리·전후 손실·평가 건수 등 요약 수치. 데이터셋 공개 여부와 관계없이 문항별 질문·예상 키워드·전후 답변은 제외하며 원문은 소유자용 `GET /api/v1/jobs/{job_id}/result`에만 남는다. |
| `performance` | 이 작업 로그의 마지막 `Performance:` 줄(런타임 카운터): backend, generation/prompt tok/s. 없으면 null이며 추정값을 넣지 않는다 |
| `artifacts` | kind, `file_name`, `checksum`, `size_bytes`, `stored`(서버 보관·내려받기 가능). runner가 정한 artifact id는 넣지 않는다 |
| `reproduce` | 재실행 방법(아래) |
| v1 필드 | `observation`(os/architecture 상태), `recommendation`, `estimate`, `support_evidence`, `consent`, `events`, `execution`, `artifacts_absent_reason`, `service_version`, `verify_command` |

### `reproduce`

- `cli.args`: `python tools/demo_flow.py` 인자. 예: `run --host-id <HOST_ID> --workload lora --model qwen3-0-6b-mlx --priority memory --min-context 512 --backend mlx --dataset compass-ko-sample-v1 --yes`.
  `placeholders`는 재실행하는 사람이 채울 값이다(`<HOST_ID>`, 추론이면 `<PROMPT>`).
- `api_steps`: 진단 → 추천 → 계획 생성 → 동의 → 작업 생성 → 결과(학습이면 어댑터 내려받기) → 새 증적 내보내기 순서의 API 호출.
- `compare`: 재실행 결과를 같은 구성으로 인정하려면 같아야 하는 manifest 필드 목록(model revision/checksum, runtime profile/version/checksum, backend, quantization, context/batch, dataset revision/checksum/manifest, training).
- `notes`: CLI 후보 선택 방식, 측정값의 변동 가능성, 학습 평가 범위와 MLX 어댑터가 비트 단위로 재현되지 않는다는 한계.

## 포함하지 않는 것

원본 하드웨어 보고서, 사용자 프롬프트·채팅 내용, 자유 텍스트 로그, 학습 데이터 행, 자격 증명·lease id·host/runner id, 로컬 경로, 모델·데이터 source URL, runner가 정한 artifact id, 가중치와 산출물 본문은 넣지 않는다. 어댑터 본문은 `GET /jobs/{job_id}/artifacts/{artifact_id}`로 따로 받으며 그 결과는 manifest의 checksum과 대조한다([ARTIFACTS.md](ARTIFACTS.md)).

## 검증

응답을 `bundle.json`에 저장하고 backend 디렉터리에서 `python -m evidence_bundle bundle.json`으로 검증한다. v1·v2·v3 모두 같은 checksum 규칙으로 검증한다. checksum은 manifest가 바뀌지 않았다는 사실만 확인하며 서명이나 개인정보 검사 결과가 아니다. 이미 내려받은 v2 학습 번들은 평가 원문을 포함할 수 있으므로 공유하기 전에 v3으로 새로 내보낸다.
