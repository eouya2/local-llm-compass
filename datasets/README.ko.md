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
