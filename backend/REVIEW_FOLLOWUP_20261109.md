# 2026-11-09 백엔드 리뷰·계약 보완 증적

기록 기준: 2026-11-09 KST. 실행 환경 Windows / Python 3.14.5 / pytest 9.2.0 / jsonschema 4.26.0.
다른 담당의 코드·Docker/Compose·CI 설정은 변경하지 않았다. 실제 장비·모델 실행 증거가 아니다.

## 프론트 계약 답변

[BE-01 답변](https://github.com/eouya2/local-llm-compass/pull/38#issuecomment-6737567114)에 인증 전 mock 화면, 관측 report와 수동 snapshot 분리, needs_information/no_candidates 의미를 답변했다.
구현/인증 생략을 승인한 것이 아니며 현재 업무 HTTP 401/501 경계와 전체 DTO 추가 검토를 유지한다.
FRONTEND_HANDOFF.md에도 같은 경계를 기록했다. 프론트 소스는 수정하지 않았다.

## HW-01 재검토

검토 revision: `9f49fb26457133f00a77152f054c287193eab6b3`.

- 쓰기 가능한 작업용 TEMP/TMP와 `PYTHONUTF8=1`에서 `python -m pytest tests -q`.
- 원문: `37 passed, 3 subtests passed in 0.57s`.
- `python tools/check_hardware_semantics.py`: 예제 3개 PASS.
- `python tools/render_issue_dependencies.py --check`: 종료 0.
- JSON Schema + 활성 format + 의미 검사: 예제 3개 통과.
- 기존 P2의 reference-scope complete inventory 입력은 schema를 통과하지만 수정된 의미 검사에서 거부되었다.

```text
local probe invalid-enumeration cannot claim a reference scope
complete GPU inventory requires enumeration evidence with an actual observation scope
```

같은 합성 입력의 scope만 execution_environment로 바꾼 control은 통과했다.
처음 실행의 의존성 문서 테스트는 검토 도구의 TEMP 권한으로 실패했고, 소스 수정 없이 작업용 TEMP/TMP에서 재실행해 위 결과를 확인했다.
[백엔드 재검토 승인](https://github.com/eouya2/local-llm-compass/pull/35#pullrequestreview-5824477126)을 남겼다. 병합/Issue 종료나 다른 역할 승인까지 대신한 것은 아니다.
백엔드 vendor pin을 위 revision으로 갱신하고 manifest SHA-256 검사를 유지했다. upstream이 수행하는 중복 소비자 guard만 제거했다.

## REC-01 검토

검토 revision: `2576b0ca2e70bc2b38f04f470a0d55fda04473eb`.
recommendation에서 `python -m unittest discover -s tests -v`.

```text
Ran 4 tests in 0.002s
OK
```

기존 테스트 성공과 별개로 두 가지 공통 계약 문제가 재현되어 [수정 요청](https://github.com/eouya2/local-llm-compass/pull/40#pullrequestreview-5824478352)을 남겼다.

1. REC의 SUCCEEDED가 HW/BE의 PASSED/FAILED/NOT_TESTED와 불일치하여 Candidate DTO의 execution_validation에서 literal_error로 거부된다.
2. Cell에 backend 이름 차원이 없어 같은 숫자 버전의 다른 backend 근거를 구분할 수 없다. 별도 이름 또는 이름이 필수인 qualified version 계약과 격리 테스트를 요청했다.

추천 구현은 수정하지 않았다. 우리 SupportEvidence의 conditional 누락은 백엔드 책임으로 보완했다.

## 우리 백엔드 수정과 로컬 검증

- BE-01 코드: `b557038c097d1a87b0cd41e842d68df2adb655a3`.
- BE-02 코드: `899a846d53fcb09ec025f0588e5299f7c9c6be66`; 부모 계약 병합 revision `4231c2ea9e5a41a7638966835aa478e8bee4e4a6`과 소스 tree가 같다.
- 각 backend에서 `python app.py`로 OpenAPI를 다시 생성하고 지정된 backend 디렉터리에서 실행했다.
- BE-01 `python -m pytest tests -q`: `219 passed, 1 warning in 5.39s`.
- BE-02 `python -m pytest tests -m 'not database' -q`: `221 passed, 56 deselected, 1 warning in 6.22s`.
- 기본 제한 환경의 TestClient 실행이 진행되지 않아 해당 실행을 중단한 뒤 같은 소스를 허용된 테스트 실행 환경에서 재실행했다.
- 경고는 기존 Starlette/httpx TestClient deprecation이다. DB 56개는 위 로컬 명령에서 실행하지 않았다.

API SupportEvidence는 conditional을 포함한 지원 상태 4개를 보존한다. 새 `0002_conditional_evidence` migration이 DB CHECK를 확장하며 `0001_core`는 변경하지 않았다.
conditional 행이 남은 downgrade를 거부하고 데이터를 보존하는 실제 DB 테스트를 추가했다.
이 문서 작성 시 새 head의 실제 DB CI는 아직 미확인이며, 최신 전체 DB 결과는 PR #39의 Checks와 실행 원문을 확인해야 한다. 이전 head의 274개 성공을 이번 수정의 성공으로 대신 표시하지 않는다.

BE-01의 migration CI 필수 파일 실패는 별도로 남는다. 두 PR은 Draft이며 인증/보존 정책·REC 수정·공통 HW 계약 연결·독립 리뷰·병합 조건을 완료 처리하지 않는다.
