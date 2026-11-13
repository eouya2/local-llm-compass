# BE-03 활성 목록 조회 리뷰 수정 증적

2026-11-10 KST, Refs #8, [리뷰 요청](https://github.com/eouya2/local-llm-compass/pull/41#discussion_r4514028857).
수정 코드 `8706ba4b4b1c6057788814daa0d9a735eb54dea0`, BE-02 수정을 포함한 테스트 코드 `17770bd8ef63d7147da36f5c93490030441c9cd7`.
이후 문서 갱신은 코드와 구분한다. 최종 문서 head의 Checks는 PR에서 별도로 기록한다.

## 변경

활성 ID 목록을 읽은 뒤 각 revision 상세를 다시 읽는 경로를 제거했다.
활성 필터·metadata·지원 근거를 한 SQL statement에서 읽고 같은 결과에서 응답을 만든다.
모델 지원 근거는 같은 SELECT의 JSON 집계로 포함하며 순서/UTC 표현을 유지한다.
모델과 데이터셋에 같은 처리를 적용하고, 정확한 revision 조회는 계속 비활성 이력을 반환한다.

각 페이지는 조회 시작 시점의 일관된 응답이다. 페이지 반환 전에 다른 연결이 비활성화하더라도
기존 시점에서 읽은 active=true metadata에 나중 시점의 active=false 값이 섞이지 않는다.
다음 HTTP 목록 요청은 해당 commit을 보고 제외하며, 여러 페이지 전체의 고정 snapshot을 보장한다는 뜻은 아니다.
이 범위는 [PostgreSQL 17 Read Committed의 statement snapshot 규칙](https://www.postgresql.org/docs/17/transaction-iso.html#XACT-READ-COMMITTED)과 일치한다.

## 실패 재현

회귀 테스트만 추가한 코드 `d4dd5c8cbcf6feb099c112a6e1139d98f658538a`,
[실패 job](https://github.com/eouya2/local-llm-compass/actions/runs/42739944511/job/129578224719).

```text
FAILED tests/test_catalog_database.py::test_active_page_is_one_snapshot_when_deactivation_commits_between_reads[models] - assert False
FAILED tests/test_catalog_database.py::test_active_page_is_one_snapshot_when_deactivation_commits_between_reads[datasets] - assert False
2 failed, 327 passed, 1 warning in 7.79s
```

하나의 연결에서 목록 SELECT가 끝난 직후, 별도 DB 연결에서 해당 revision을 비활성화하고 commit한다.
기존 구현은 뒤따르는 record()에서 바뀐 상태를 읽어 active=false를 응답했으며 두 catalog 모두 같은 문제가 검출됐다.

## 수정 후 성공

기존 DB fixture의 전용 임의 schema와 테스트 전용 trusted principal을 사용했다.
실제 로그인/토큰 발급·실제 모델/장비·Compose E2E 증거는 아니다.

| 실행 | 명령 | 원문 |
| --- | --- | --- |
| 로컬 계약 | `python -m pytest tests -m 'not database' -q` | `256 passed, 76 deselected, 1 warning in 10.69s` |
| [원격 계약](https://github.com/eouya2/local-llm-compass/actions/runs/42740802290/job/129581070042) | `python -m pytest tests -m 'not database' -q --junitxml=test-results/contract.xml` | `256 passed, 76 deselected, 1 warning in 5.46s` |
| [원격 실제 DB](https://github.com/eouya2/local-llm-compass/actions/runs/42740801832/job/129581065323) | `python -m pytest tests --junitxml=test-results/backend.xml` | `332 passed, 1 warning in 12.66s` |

전체 332개 = 비DB 256 + 실제 PostgreSQL 76, DB skip 없음. migration upgrade→downgrade→upgrade도 성공했다.
경고는 기존 Starlette/httpx TestClient deprecation이다. 로컬 DB 76개는 실행하지 않았다.
BE-02의 숫자 타입 수정/3개 DB 검사도 포함했으며 해당 증적은 BE02_REVIEW_FIX_20261110.md를 참조한다.
기존 327개 결과는 2026-11-09 코드의 증적이다. workflow/skip 조건은 변경하지 않았다.

## REC-01 재검토

`f22041a6acd32a9ddab194095836774fe7633859`에서 `python -m unittest discover -s tests -v`:

```text
Ran 8 tests in 0.735s
OK
```

현재 BE-01/02/03 Candidate/JobResult의 실행 상태 3개 통과·이전 SUCCEEDED 거부도 확인하고
[백엔드 재검토 승인](https://github.com/eouya2/local-llm-compass/pull/40#pullrequestreview-5835780586)을 게시했다.
이 승인은 이전 백엔드 P2 두 건의 해결 확인이며 HW 역할 재검토/공통 계약 freeze/실제 추천 통합은 별도다.

두 백엔드 PR은 Draft로 유지하고 리뷰 수정에 대한 독립 재검토를 요청한다. 실제 승인/연동 조건 전 병합하거나 Issue를 닫지 않는다.
