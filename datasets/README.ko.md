# Datasets the backend pins and serves to runners

## `compass-ko-sample-v1`

첫 학습 검증용 자체 제작 한국어 예제 데이터셋 (CC0-1.0, 디렉터리의 `LICENSE` 전문).
제품 사실 8개를 대화 형식(`messages`)으로 반복한다. 학습 전후 결과는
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
