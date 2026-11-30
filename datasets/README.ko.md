# Datasets the backend pins and serves to runners

## `compass-ko-sample-v1`

첫 학습 검증용 자체 제작 한국어 예제 데이터셋 (CC0-1.0, 디렉터리의 `LICENSE` 전문).
제품 사실 8개를 **`jsonl-chat-v1`** 대화 형식(`messages`)으로 반복한다. 학습 전후 결과는
**학습 사실 암기 확인용이며 일반화 성능이 아니다**. validation/test도 같은 사실을 반복한다.

| 파일 | 내용 | 행 수 |
| --- | --- | --- |
| `train.jsonl` | 학습 (사실 8개 × 8) | 64 |
| `valid.jsonl` | 검증 (사실 8개) | 8 |
| `test.jsonl` | 평가 (사실 8개) | 8 |
| `eval_prompts.json` | 전후 비교 프롬프트 + 키워드 | 8 |

서버가 `DATASET_DIR`(기본 `datasets/`)을 읽어 카탈로그에 등록하고, runner 자격으로
`GET /api/v1/jobs/{job_id}/dataset/files/{name}?lease_id=...` 에서 파일을 내려준다.
해당 소유자·host·runner의 유효 training lease만 허용한다. 응답 헤더 `X-Checksum`은 실제
응답 바이트의 SHA256이다. agent는 lease의 `dataset_manifest`가 고정한 모든 파일의 크기와
SHA256(원본 manifest 파일 포함)을 검증한다. 파일이 바뀌면 새 revision을 사용해야 한다.
실행·비교 방법과 한계는 [학습 안내](../backend/TRAINING.ko.md)를 참고한다.

현재 revision: `8b8c774e0110466b88b4af04fe79f179c06ca612`.
`jsonl-text-v1`은 `{"text":"..."}` 행 전용이며 이 샘플의 messages 행과 별개다.
이전 revision `85575f5ada9a2f39228c577641218eac27426e4c`의 잘못된 형식 표기를 정정했다.
학습/검증/테스트/eval 파일 바이트는 바꾸지 않았지만, 형식 메타데이터도 snapshot의 일부이므로
새 revision을 사용한다. revision은 `revision` 필드를 제외한 전체 manifest의 canonical JSON
(UTF-8, ensure_ascii=False, key 정렬, 공백 없는 구분자)의 SHA256 앞 40자리다.
새 manifest는 `sha256:a41d8e9879c020d8def7bc8eb436e3e71b5a508ec67b61eb873d438a5f647fd9`
(1347 bytes)다. 과거 revision의 실측은 과거 증거로 남기며 새 revision 실측으로 이름만 바꾸지 않는다.

## 소유자 업로드 (`own-…`)

소유자가 자기 대화 JSONL을 올려 Apple Silicon(MLX)에서 학습할 수 있다. 이 디렉터리가 아니라 서버의
쓰기 가능한 `DATASET_UPLOAD_DIR`(Compose: named volume `dataset_uploads`, `/app/dataset-uploads`)에
`<dataset_id>/<revision>/`로 저장한다. 서버 시작 시의 공개 데이터 등록은 `DATASET_DIR`만 읽는다.

```
POST /api/v1/datasets/upload        (owner, Idempotency-Key, JSON 본문 1 MiB 이하)
{"name": "<1~64자 이름>", "content": "<UTF-8 JSONL, 한 줄에 대화 한 건>"}
-> 201 {"dataset": {dataset_id, revision, format, checksum, license, source, split, active},
        "rows": {"train": N, "valid": N, "test": N}, "eval_items": N}
```

- 형식: 모든 줄을 `jsonl-chat-v1`(`{"messages":[{"role":"system|user|assistant","content":"..."}]}`, user와
  assistant를 포함하고 assistant 답으로 끝남)로 검증한다. 빈 줄은 건너뛰고, 각 행은 같은 내용의 한 줄
  JSON으로 다시 쓴다. 8행 이상이어야 한다.
- 분할(결정적): 마지막 `max(2, min(64, n // 10))`행이 `valid.jsonl`, 나머지가 `train.jsonl`,
  `test.jsonl`은 `valid.jsonl`과 같은 바이트다. validation은 올린 데이터의 일부이며 별도 일반화 평가가 아니다.
- 평가: `eval_prompts.json`은 valid 행 중 앞에서 최대 8건의 첫 user 메시지(4,096자 이하)를
  `{"prompt": ..., "expect": []}`로 담는다. 키워드가 없으므로 학습 결과는 키워드 적중 대신 전후 응답과
  validation loss만 비교한다(`evaluation_scope = "validation_prompt_responses"`, `expected_keywords = []`).
  위 예제 데이터셋은 전과 같이 키워드를 채점한다(`training_facts_memorization`).
- 한도: 요청 본문은 다른 owner POST와 같은 1 MiB, 만들어진 각 파일은 runner의 파일당 다운로드 한도
  1 MiB 이하여야 한다.
- 422 메시지: `Line N is not valid JSON`, `Line N is not a chat row: …`, `At least 8 chat rows are required`,
  `Dataset name must be 1 to 64 printable characters`, `<file> would be N bytes; the runner downloads at most
  1048576 bytes per dataset file`, `None of the last N rows (the validation split) has a first user message of
  at most 4096 characters to evaluate with`. 본문 초과·필드 누락은 다른 경로와 같은 400이다.
- identity: `dataset_id = own-<이름의 영문 소문자·숫자 slug, 없으면 dataset>-<revision 앞 8자리>`.
  id와 `source`가 revision에서 파생되므로, 업로드의 revision은 위 canonical JSON 규칙을 `revision`,
  `dataset_id`, `source`를 제외한 manifest에 적용한 값이다. manifest에는 `owner`와 `name`이 들어가므로
  같은 소유자가 같은 이름·내용을 다시 올리면 같은 데이터셋이 돌아오고(오류 아님), 다른 소유자는 다른
  id를 받는다. 서버는 읽을 때마다 파일 바이트와 이 identity를 다시 검증한다.
- 메타데이터: 소유자 전용(private)이며 목록·조회·추천·작업·runner 다운로드 모두 소유자에게만 보인다.
  라이선스와 공개 출처를 주장하지 않는다. `license`는 `LicenseRef-owner-upload`, `source`는 해석되지
  않는 예약 TLD의 `https://compass.invalid/owner-upload/<dataset_id>`다.
- 저장: 검증과 카탈로그 등록이 끝난 뒤 임시 디렉터리를 fsync하고 한 번의 rename으로 공개한다. 검증이나
  등록이 실패하면 revision 디렉터리가 생기지 않는다. revision은 불변이며 비활성화한 revision은 같은
  이름·내용으로 다시 활성화되지 않는다(409). `docker compose down --volumes`는 올린 데이터도 지운다.
- 추천: 이 데이터로 잰 실측은 없다. MLX에서만 위 예제 데이터셋으로 실측한 학습 설정을 그대로 제안하고
  후보에 `evidence.memory_basis = "borrowed"`로 표시한다. CUDA는 제안하지 않는다
  ([추천 문서](../backend/RECOMMENDATIONS.md#내-데이터-학습-추천-업로드-데이터셋)).
