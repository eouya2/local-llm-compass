# 학습 산출물(LoRA 어댑터) 보관과 내려받기

`artifact_store.py`. 학습한 어댑터 파일을 사용자 PC에만 두지 않고 서버에 보관해 소유자가 웹·API로 내려받는다.

## 흐름

1. 에이전트가 학습을 끝내면 각 어댑터 파일(`adapter_config.json`, `adapters.safetensors` 또는 CUDA의 `adapter_model.safetensors`)을 **lease가 살아 있는 동안**, 결과 제출 전에 올린다.
2. `PUT /api/v1/jobs/{job_id}/artifacts/{artifact_id}?lease_id=...&name=<파일명>`
   - runner Bearer, `Content-Type: application/octet-stream`, `Content-Length`(chunked 거부), `X-Checksum: sha256:<hex>`.
   - 서버는 소유자·host·배정 runner·live lease·학습 작업(`lora`/`qlora`, queued/running, 취소 요청 없음)을 확인한 뒤 본문을 `ARTIFACT_DIR/<job_id>/.upload-*`(0600)에 스트리밍한다. 받으면서 SHA-256과 길이를 계산하고 fsync 후 lease를 다시 확인하고 `ARTIFACT_DIR/<job_id>/<artifact_id>`로 rename한다. 디렉터리도 fsync한다. 그다음 `artifact_uploads`에 기록한다.
   - 201: 새로 저장. 200: 같은 id·파일명·바이트를 다시 올림(멱등. 파일이 사라졌으면 복구). PUT이라 `Idempotency-Key`는 쓰지 않는다.
   - 400 `ARTIFACT_TOO_LARGE`(파일당 512 MiB 초과, 본문을 읽기 전 거부), `ARTIFACT_CHECKSUM_MISMATCH`(본문과 X-Checksum 불일치), `ARTIFACT_QUOTA_EXCEEDED`(작업당 16개·2 GiB 초과), 헤더·파일명 오류.
   - 409 `ARTIFACT_CONFLICT`(같은 id나 파일명에 다른 바이트), `ARTIFACT_NOT_ACCEPTED`(추론 작업·종료·취소 요청), lease 해제·만료. 403 다른 runner·사용자 토큰. 404 다른 소유자. 503 저장소 미설정·공간 부족(여유 64 MiB 유지).
   - 거부된 업로드는 임시 파일을 남기지 않는다. 경로는 패턴 검사한 id로만 만든다. 파일명은 `^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$`이므로 `..`·`/`가 들어갈 수 없다.
3. `POST /jobs/{job_id}/result`의 `kind=adapter` 산출물은 **이 작업에 업로드·검증된 행과 id·checksum·size·media_type이 모두 같아야** 한다. 다르면 409 `ARTIFACT_NOT_UPLOADED`. DB trigger `adapter_artifact_upload`도 같은 규칙을 강제한다. `output`(모델 출력 로그, 프롬프트가 들어 있을 수 있음)과 `metrics`는 의도적으로 메타데이터만 둔다.
4. 소유자 `GET /api/v1/jobs/{job_id}/artifacts/{artifact_id}`는 결과가 참조한 업로드 파일만 스트리밍한다. 응답에는 `Content-Disposition: attachment`, `X-Checksum`, `Cache-Control: no-store`가 붙는다. 보내기 전에 파일을 다시 해시하며 바뀌었거나 없으면 409 `ARTIFACT_UNAVAILABLE`을 반환한다. 다른 소유자·없는 id·결과가 참조하지 않은 업로드는 404, runner 토큰은 403이다.
5. `GET /jobs/{job_id}/result`의 각 산출물에는 `file_name`과 `stored`가 붙는다. 웹 이력·작업 화면은 `stored=true` 어댑터에 내려받기 링크를 보여 준다. 이전 이력 행은 "서버에 보관되지 않음"으로 표시한다.

## 학습한 어댑터로 대화하기 (MLX 전용)

1. 소유자가 대화 작업을 만들 때 `input.adapter_job_id`에 학습 작업 id를 넣는다(`POST /api/v1/jobs`). 값이 없으면 키 자체가 wire에 없다. `mode=chat`이 아니거나 backend가 `mlx`가 아니면 422다.
2. 서버는 작업 생성과 재시도 때 참조를 검사한다. 모두 409이며 `details[0].field`는 `/input/adapter_job_id`다.
   - `Adapter job is not a finished MLX training job on this host`(`ADAPTER_JOB_UNAVAILABLE`): 없는 id, 다른 소유자·다른 host, `succeeded`가 아님, `lora`/`qlora`가 아님, backend가 `mlx`가 아님.
   - `Adapter was trained on a different model snapshot`(`ADAPTER_MODEL_MISMATCH`): 두 작업 configuration의 `model_id`·`model_revision`·`quantization` 중 하나라도 다름.
   - `Adapter files are not stored on the server`(`ADAPTER_NOT_STORED`): 학습 결과가 참조하는 업로드 중 `adapter_config.json`과 `adapters.safetensors`가 모두 있지 않음.
3. 그 작업의 lease(claim과 renew 모두)에 `adapter` 키가 붙는다: `{"job_id": "<학습 작업 id>", "files": [{"name", "checksum", "size_bytes"}, ...]}`(이름순 두 파일). `artifact_uploads`는 불변이라 갱신마다 같은 값이다.
4. runner는 `GET /api/v1/jobs/{대화 작업 id}/adapter/files/{name}?lease_id=...`로 받는다. dataset 파일과 같은 인가(같은 소유자·host·배정 runner, live lease, queued/running, 취소 요청 없음)에 더해 그 작업 input이 어댑터를 가리켜야 한다. 사용자 토큰·다른 runner는 403, 다른 소유자는 404, 어댑터 없는 작업·해제된 lease는 409, 두 파일 이름이 아니면 404다. 보내기 전에 파일을 다시 해시하고 `Content-Length`·`X-Checksum`을 붙인다. 없거나 바뀌었으면 409 `ARTIFACT_UNAVAILABLE`. 소유자용 내려받기 경로의 역할은 넓히지 않았다.
5. 에이전트는 lease의 `adapter`가 input의 `adapter_job_id`와 정확히 맞는 MLX 대화일 때만 받아들인다(아니면 `ADAPTER_NOT_ALLOWED`/`ADAPTER_GRANT_INVALID`로 거부). 같은 객체를 runner 요청의 `lora_adapter`에 넣어 요청 digest로 묶는다. `AgentClient.fetch_adapter_file`이 두 파일을 `<job-dir>/adapter/`(0700, 파일 0600)에 스트리밍하면서 크기와 SHA-256을 확인하고, 서버 시작 전에 다시 해시한다. `mlx_lm.server`는 `--adapter-path <dir>`로 시작한다. 받기 실패는 `ADAPTER_DOWNLOAD_FAILED`, 바이트 불일치는 `ADAPTER_VERIFICATION_FAILED`로 작업이 실패하며 base 모델만으로 시작하지 않는다. 디렉터리는 실패·종료·정리 때 함께 지운다. 대화 로그의 `Performance:`와 `Chat summary:` 줄 끝에 `adapter=<학습 작업 id>`가 붙는다.

어댑터를 base 가중치에 병합하지 않는다. llama.cpp·CUDA 대화는 지원하지 않는다.

## 에이전트

`AgentClient.upload_artifact`는 전역 1 MiB 업로드 한도를 늘리지 않는 별도 스트리밍 경로다. 파일을 `O_NOFOLLOW`로 열고 일반 파일·크기·SHA-256을 다시 확인한다. 64 KiB 블록으로 보내며 보낸 바이트를 다시 해시한다. 시간 제한은 요청 timeout과 512 KiB/s 최저 속도를 기준으로 한다. 재시도는 timeout·연결 끊김·503에서만 하며 같은 id·같은 바이트로 최대 3회다. 409·400·404는 재시도하지 않는다. 업로드가 실패하면 작업을 `failed`/`NOT_TESTED`/`ARTIFACT_UPLOAD_FAILED`로 보고하고 어댑터 메타데이터와 metrics를 제외한다. 401이면 세션을 끝내고 결과를 보내지 않는다.

올리기 전에 학습 child가 어댑터 메타데이터에서 이 PC의 경로를 지운다(checksum은 그 뒤에 계산). PEFT(CUDA)는 `adapter_config.json`의 `base_model_name_or_path`와 `revision`에 **학습에 사용한 Qwen 저장소와 커밋**을 기록하고, 경로만 담긴 자동 생성 `README.md`는 올리지 않는다. MLX는 `adapter_config.json`의 `model`·`data`·`adapter_path`를 base repo·dataset id·`.`로 바꾼다(어댑터를 불러올 때는 LoRA 설정만 읽는다). 다른 절대 경로가 남아 있으면 업로드하지 않고 `adapter_metadata_not_portable`로 실패한다. 경로 제거 기능을 도입하기 전 작업의 어댑터에는 학습 PC의 작업 폴더 경로(사용자 이름 포함)가 들어 있다.

## 배포

- compose: API에 `ARTIFACT_DIR=/var/lib/compass/artifacts`, named volume `run_artifacts`를 연결한다. 이미지가 그 디렉터리를 `compass`(uid 10001) 0700으로 만들어 새 볼륨이 그 권한을 물려받는다. `docker compose down --volumes`는 보관한 어댑터도 지운다.
- nginx: 이 경로(`^/api/v1/jobs/<id>/artifacts/<id>$`)에서만 `client_max_body_size 513m`으로 올린다. 업로드는 버퍼링 없이 API로 스트리밍하고 내려받기도 버퍼링하지 않는다. 다른 `/api/`는 1m 그대로다. runner용 `/adapter/files/<name>` 내려받기는 일반 `/api/` location을 지난다(nginx 기본 응답 버퍼링, `proxy_read_timeout 180s`).
- 마이그레이션 `0013_artifact_uploads`: `artifact_uploads` 테이블(불변 history trigger)과 adapter 행 trigger를 추가한다.

## 한계

- 보관 기간·삭제 API는 아직 없다. 볼륨 용량은 운영자가 관리한다.
- 서버는 받은 바이트의 무결성만 보장한다. 어댑터 내용이 안전하거나 품질이 좋다는 보증은 하지 않는다.
- 업로드 도중 연결이 끊기면 그 시도의 임시 파일은 요청 처리 종료 시 지운다. API 프로세스가 강제 종료되면 `.upload-*`가 남을 수 있으며 다음 업로드나 다운로드에 영향을 주지 않는다.
