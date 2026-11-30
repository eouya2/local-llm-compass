# BE-03 카탈로그 API 검토 초안

Refs #8. BE-01 `b557038`, BE-02 `5e59768`, HW-01 `9f49fb2`와 현재 고정 DTO/fixture 기준이다.
REC-01 #40 `2576b0c`의 실행 검증 enum/backend 식별자 수정과 REC-06/07 연결은 남아 있다.
이번 구현은 backend만 변경하며 추천 알고리즘·프론트·수집기·Docker/Compose·CI 실행 환경은 변경하지 않는다.

## 구현한 경로

모두 `/api/v1` 아래이며 기존 OpenAPI의 8개 경로 동작을 구현한다.

| 동작 | 모델 | 데이터셋 |
| --- | --- | --- |
| 등록 | `POST /models`, 검증된 user + catalog:write | `POST /datasets`, 서버가 소유자를 지정하는 private 등록 |
| 활성 목록 | `GET /models`, 인증 사용자 공통 | `GET /datasets`, 본인 private + public_example |
| 정확한 revision | `GET /models/{model_id}/revisions/{revision}` | `GET /datasets/{dataset_id}/revisions/{revision}`, 소유자 또는 공용 |
| 비활성화 | `POST /models/{model_id}/revisions/{revision}/deactivate`, catalog:write | `POST /datasets/{dataset_id}/revisions/{revision}/deactivate`, 등록 소유자 |

등록 시 immutable revision·checksum·source·license 등 기존 전체 JSON Schema/format/교차 필드를 검증한다.
license는 non-empty 식별자와 출처를 보존하며 법적 적합성이나 원격 파일의 실제 hash를 검증했다는 뜻은 아니다.
모델 응답에 format·quantization·size·gated/access 조건과 지원 근거/확인 시각을 포함한다.
근거의 supported/conditional/unsupported/unknown은 보존하며 실제 실행 PASSED/FAILED/NOT_TESTED와 합치지 않는다.
근거 배열 순서는 내부 ID의 순서 prefix로 보존한다. 새로운 근거/metadata는 새 revision으로 등록한다.

동일 ID/revision의 동일 metadata 재등록은 현재 레코드를 반환하고 다른 metadata는 409다.
기존 비활성 revision을 재활성화하지 않는다. 목록은 active만 반환하고 정확한 revision 조회와 과거 FK는 보존한다.
HF 발견 가져오기와 자동 추천 등록이 경합하면 모델 잠금 획득 후 동일 ID·revision의 checksum·크기·고정 source가 일치하는 기존 레코드를 재사용한다. 먼저 저장된 metadata와 비활성 상태는 그대로 유지한다. 파일 식별값이 다른 경우와 직접 등록 API의 전체 metadata 불일치 정책은 완화하지 않는다.
추천/새 작업에서 이 목록 또는 동일한 활성 검사를 사용해야 하며 실제 추천 API 연결은 REC-06/07/BE-04 후속 검증이다.
licenses.source는 첫 등록 metadata의 출처를 보존한다. 별도의 license 원문 URL/검증 서명 필드는 현재 DTO에 없으며 임의로 만들지 않았다.

## 인증과 테스트 경계

`catalog.verified_principal`은 향후 발급자/대상/만료/폐기를 검증한 서버 principal을 연결할 지점이다.
현재 기본 구현은 Bearer 누락/형식 오류 401, 제공된 토큰도 신뢰하지 않고 501이다.
헤더/본문에서 user_id·role·권한을 받아 인증하지 않으며 테스트용 로그인이나 고정 토큰 경로를 제공하지 않는다.
인증 공급자·catalog:write 부여 방식은 인프라/프론트 합의 후 연결한다.

테스트만 FastAPI dependency override로 신뢰된 principal을 주입한다. 그 뒤 실제 HTTP handler→SQLAlchemy→PostgreSQL
저장/조회·현재 사용자 상태·소유권·권한·idempotency를 검증한다. 토큰 검증/실제 로그인 성공의 증거는 아니다.
활성 users 행을 commit까지 FOR SHARE로 유지해 동시 비활성화와 등록/replay가 교차하지 않게 한다.
권한을 잃은 사용자·비활성 계정은 저장된 성공 응답도 재생하지 못한다. 타인/미존재 데이터셋은 동일 404다.
BE-05 브랜치에서는 진단·capability·계획·동의 12개 동작도 추가했다(CAPABILITIES.md).
나머지 24개 업무 동작은 계약 preview다. 기본 서버 전체의 인증 성공·업무 E2E를 완료 처리하지 않는다.

## 원자적 중복 요청 처리와 암호화

모든 카탈로그 POST에 16..128자의 Idempotency-Key를 요구한다.
principal + POST + path + key를 범위로 canonical payload hash를 저장하고, 같은 payload는 최초 status/body를 재생한다.
현재 인증/추가 권한·소유권 검사를 먼저 수행하고 응답의 request ID는 매 요청 새로 생성한다.
같은 key의 다른 payload·만료·동시 진행은 409이며 진행 중에는 Retry-After: 1을 제공한다.
PostgreSQL transaction advisory lock과 기존 idempotency_records의 PK로 예약을 보호한다.
metadata·근거·완성 응답을 한 transaction에 저장하고 암호화/DB 실패 시 함께 rollback한다.

응답은 cryptography의 [Fernet](https://cryptography.io/en/latest/fernet/)으로 인증 암호화한다.
직접 암호 알고리즘을 구현하지 않았다. 응답 ciphertext에 principal/path/key/payload hash도 결합해 다른 레코드의 암호문 재사용을 거부한다.
초기 DB의 response_ciphertext/key_version 컬럼을 재사용하므로 새 migration은 필요 없다.

프로세스 환경으로 다음을 공급한다. 실제 key·DB URL·token을 문서/PR/로그에 넣지 않는다.

- `CATALOG_ACTIVE_KEY_VERSION`: `[A-Za-z0-9_-]` 1..128자의 현재 쓰기 key version
- `CATALOG_DATA_KEYS`: version → URL-safe base64 Fernet key의 JSON object

소스에 기본 key가 없고 시작할 때 자동 생성하지 않는다. 누락/손상 설정은 일반적인 503으로 거부한다.
회전 시 새 version을 활성화하고 기존 유효 응답/커서를 복호화할 이전 key를 함께 제공한다.
테스트는 매 테스트 생성한 일회용 실제 Fernet key로 암호화·복호화/회전·누락·rollback을 검증한다.
키 발급·비밀 저장소·배포/폐기·보존 정책의 운영 합의를 대신한 것은 아니다.
idempotency TTL은 계약의 24시간 초안이다. 만료된 key를 새 작업에 자동 재사용하지 않는다.
DB에서 만료 기록을 자동 삭제하는 작업은 없으며 보존/정리 정책은 독립 검토가 필요하다.

## 페이지와 오류

활성 목록은 limit 1..100(기본 50), (ID, revision) 정렬이다. 접근 가능한 행부터 필터링한다.
다음 페이지가 있을 때만 X-Next-Cursor를 반환한다. cursor는 Fernet으로 보호하며 사용자·catalog 종류·활성/가시성 query에 묶인다.
다른 사용자/다른 catalog/변조 cursor는 400이다. key rotation 시 이전 key를 보존해야 한다.
각 페이지는 활성 필터·metadata·지원 근거를 하나의 SQL statement snapshot으로 읽는다.
다른 연결이 조회 중 비활성화를 commit해도 같은 응답에 서로 다른 시점의 active 값이 섞이지 않는다.
다음 페이지는 새 요청의 snapshot을 사용하므로 여러 페이지 전체를 장기간 같은 시점에 고정하는 계약은 아니다.

400 잘못된 입력/경로/query/key/cursor, 401 사용자 인증/상태, 403 역할/변경 권한,
404 없음/타인 소유, 409 immutable metadata/idempotency 충돌, 503 DB/key 이용 불가를 구분한다.
요청 metadata는 최대 1 MiB다. 오류에는 field/code만 포함하고 원문 입력·token·연결 문자열·SQL은 반환하지 않는다.
OpenAPI 공통 오류에 UNAVAILABLE/503을 추가했다. X-Request-ID/no-store 규칙은 유지한다.
지원 근거의 `checked_at`은 UTC로 정규화합니다. 시간대 변환으로 표현 가능한 날짜 범위를 벗어나는 입력도 원문을 노출하지 않는 공통 400 오류와 request ID로 반환합니다.

## 작은 예제 데이터셋

`examples/catalog-manifest.json`은 기존 `train.jsonl` 1행의 bytes checksum, 고정 Git revision/source,
CC0-1.0 metadata와 split/format을 묶는다. 프로젝트 내부 합성 예제이며 외부 학습 corpus·실제 학습 실행·법률 검토 증거가 아니다.
이 등록 경로(`POST /datasets`)는 원문 JSONL을 API/DB에 올리지 않고 metadata만 저장한다. 소유자가 원문을 올리는 경로는 `POST /datasets/upload` 하나이며, 파일은 DB가 아니라 비공개 볼륨에 저장한다(TRAINING.ko.md).
source는 고정 repository blob URL이며 GitHub 원본 접근 권한을 제공하는 API는 아니다.

DB 관리자가 해당 검토용 DB와 migration 상태를 확인한 뒤 backend에서 명시적으로 실행한다.

```sh
python -m catalog_seed
python -m catalog_seed --deactivate
```

자동 seed나 users 자동 생성은 없다. seed는 checksum·행 수·non-empty text를 검증하고 public_example으로 등록한다.
동일 seed는 중복 등록되지 않고 비활성 레코드를 재활성화하지 않는다. 사용자 API로 공용 예제를 수정/비활성화할 수 없다.
직접 DB 자격 증명을 가진 운영 프로비저닝 경계이며 최종 사용자에게 DB 권한을 배포하지 않는다.

## 데모 GGUF·MLX 카탈로그

`examples/demo-models.json`의 각 항목은 `POST /api/v1/models` 요청에 사용할 수 있다.
일괄 등록은 migration이 적용된 데모 DB를 지정해 backend에서 `python -m catalog_seed --demo-models`로 실행한다.
기존 등록과 같은 불변성 검사를 쓰며, 같은 seed를 다시 실행해도 중복하거나 비활성 모델을 재활성화하지 않는다.

크기와 SHA-256은 고정 revision의 Hugging Face 파일 메타데이터에서 확인했다.
가중치 다운로드와 실기기 실행은 seed에서 수행하지 않는다. `support_evidence`는 실측이 연결되기 전까지 비워 둔다.
현재 agent 작업 실행기는 1 GiB까지만 허용하므로 1 GiB보다 큰 모델의 실행은 HW 쪽 상한 변경 이후 검증한다.

MLX 항목(`format`="mlx", `quantization`="8bit"/"4bit", `source`=`https://huggingface.co/<repo>/tree/<revision>`)의 `checksum`은 고정 MLX manifest(`vendor/mlx-model-manifests`) 항목의 canonical digest, `size_bytes`는 파일 크기 합이다. seed는 MLX 항목마다 manifest가 이 값을 묶는지 확인하고, 맞지 않으면 등록하지 않는다.

모든 모델 레코드는 선택 필드 `origin`(curated 기본/discovered), `architecture`, `hf`, `files`, `generation_defaults`를 가진다(목록·조회 응답에는 항상 키가 있음). `generation_defaults`는 그 모델이 스스로 권장한 샘플링 값(출처 URL 포함)이며 대화 세션이 이 값을 쓴다. 데모 Qwen3 파일은 카드의 비사고(non-thinking) 권장값(0.7/0.8/20/0)을 담고, 발견된 모델은 generation_config.json(없으면 base 모델 것)에서 읽는다.
데모 10개는 curated이며 고정 GGUF 헤더·MLX config/safetensors 헤더에서 읽은 `architecture`를 가진다.
Hugging Face에서 찾아 가져온 레코드(discovered)와 규칙은 `MODEL_DISCOVERY.md`에 있다. discovered MLX는 자기 `files`의 canonical digest가 checksum과 같아야 lease된다.

## 검증과 남은 작업

backend에서 `python app.py`, `python -m pytest tests -m 'not database' -q`,
전용 PostgreSQL 테스트 DB에서는 `python -m pytest tests -q`를 실행한다.
실제 DB 테스트는 기존 임의 전용 schema fixture를 재사용하고 기존 개발 DB/volume을 초기화하지 않는다.

- [ ] 사용자 인증 운영/권한 공급과 key 배포·보존 정책 합의
- [ ] REC-01 수정 후 공통 증거 계약 연결, REC-06/07 활성 필터/추천 통합
- [ ] frontend/recommendation 독립 리뷰·승인
- [ ] 후속 통합/실제 제품 로그인·추천 동작 검증

이 조건을 확인하기 전 PR은 Draft이며 #8을 닫거나 병합하지 않는다.
