# BE-02 숫자 타입 리뷰 수정 증적

2026-11-10 KST, Refs #7, [리뷰 요청](https://github.com/eouya2/local-llm-compass/pull/39#discussion_r4514146445).
수정 코드: `c30a5b317713b95701f45dce8a32d3638fc9a4d8`. 이후 증적 문서 변경은 코드 revision과 구분한다.

## 변경

공유된 `0001_core`/`0002_conditional_evidence`는 변경하지 않았다.
새 `0003_candidate_json_types`가 candidates에 CHECK를 추가해 context_length/batch_size의 JSON number 타입을 요구한다.
기존 guard_candidate의 양의 정수 정규식/후보 binding 검사도 그대로 적용된다.
SQL NULL도 허용하지 않도록 IS NOT DISTINCT FROM을 사용한다.

기존 이력에 숫자 문자열이 있으면 constraint 생성/검증이 실패하고 이전 Alembic head와 원본 값을 보존한다.
자동 형변환이나 삭제는 하지 않는다. 해당 경우는 별도의 검토된 복구가 필요하며 이번 변경이 운영 데이터 복구 완료를 뜻하지 않는다.

## 실패 재현

회귀 테스트만 추가한 코드 `19a640a0feb0bc2c059cfd93729054aa3f2fb77d`,
[PostgreSQL job](https://github.com/eouya2/local-llm-compass/actions/runs/42739929293/job/129578172605).

```text
FAILED tests/test_database.py::test_candidate_numbers_are_not_numeric_json_strings[context_length] - Failed: DID NOT RAISE IntegrityError
FAILED tests/test_database.py::test_candidate_numbers_are_not_numeric_json_strings[batch_size] - Failed: DID NOT RAISE IntegrityError
2 failed, 277 passed, 1 warning in 9.35s
```

다른 필드는 유효하게 유지하고 각 필드의 JSON 숫자 2048 저장/엄격한 Configuration 읽기를 확인한 다음,
같은 값의 JSON 문자열 "2048"이 거부되지 않는 기존 문제를 검출했다.

## 수정 후 성공

backend에서 실행했다. 로컬 Windows/Python 3.14.5, 원격은 기존 Ubuntu/Python 3.13/postgres:17 workflow다.
DB URL/실제 비밀값은 기록하지 않는다. 모든 실제 DB 검사는 전용 임의 schema에서 수행했다.

| 실행 | 명령 | 원문 |
| --- | --- | --- |
| 로컬 | `python -m pytest tests -m 'not database' -q` | `221 passed, 59 deselected, 1 warning in 10.08s` |
| [원격 계약](https://github.com/eouya2/local-llm-compass/actions/runs/42740721999/job/129580799027) | `python -m pytest tests -m 'not database' -q --junitxml=test-results/contract.xml` | `221 passed, 59 deselected, 1 warning in 7.29s` |
| [원격 실제 DB](https://github.com/eouya2/local-llm-compass/actions/runs/42740721199/job/129580793239) | `python -m pytest tests --junitxml=test-results/backend.xml` | `280 passed, 1 warning in 8.81s` |

전체 280개 = 비DB 221개 + 실제 PostgreSQL 59개, DB skip 없음.
기존 workflow의 upgrade head → downgrade base → upgrade head도 성공했다. 로컬 DB 59개는 실행하지 않았다.
숫자 문자열 거부 2개와 잘못된 기존 이력의 migration 실패/원본·head 보존 1개를 추가했다.
conditional evidence downgrade 실패 테스트는 시작 head를 캡처해 원래 head로 복구되는지 검사하도록 새 revision에 맞췄다.
경고는 기존 Starlette/httpx TestClient deprecation이다. 기존 workflow/skip 조건을 완화하지 않았다.

BE-03 의존 브랜치에도 같은 수정을 포함했다. 최종 문서 head의 Checks/원문은 PR #39/#41에서 별도로 확인한다.
인증·보존/key 정책·독립 리뷰·실제 HW/REC 연결 조건은 남아 있으며 Draft/열린 Issue 상태를 유지한다.
