# 백엔드 재검증·역할 리뷰·연동 인계 기록

날짜: 2026-11-11 KST. 사용자가 BE-05 재확인/동기화, BE-01 회신, REC-07·HW-02 리뷰를 요청했다.
제품 소스 기준: BE94f9523, HW1f99b31, REC3f572ba. 뒤따르는 인계 문서 commit과 구분한다.

## BE-05 소유자 재확인

runner 폐기는 lease를 해제하지만 실제 중지를 확인하지 않는다. 94f9523의 공통 cancel_unclaimed 수정은 과거/해제된 lease 이력까지 검사한다.
두 호출부(철회/supersede)에서 이미 배정됐던 작업을 queued·cancel_requested·stopped_at=NULL·결과 없음으로 유지하는 방향을 확인했다.

backend 디렉터리, Windows/Python3.14.5:

```text
PYTHONUTF8=1 python -m pytest -m 'not database' -q
270 passed, 106 deselected, 1 warning in 21.15s
```

동일 소스의 변경 없는 Workflow를 별도 실행했다. PostgreSQL17 / Python3.13 / 임시 test DB:

```text
python -m alembic upgrade head
python -m alembic downgrade base
python -m alembic upgrade head
python -m pytest tests --junitxml=test-results/backend.xml
376 passed, 1 warning in 15.04s
```

[새 실행 job](https://github.com/eouya2/local-llm-compass/actions/runs/42928448281/job/130220823815).
JUnit의 전체376개와 신규 test_released_lease_without_stop_ack_does_not_assert_cleanup의 revoke/supersede2개가 failure/error/skip 없이 통과함을 확인했다.
비DB270+DB106이며 로컬 DB는 실행하지 않았다. 경고는 기존 Starlette/httpx TestClient deprecation이다.
작성자가 기록한 M5 HTTP smoke와 이번 hosted DB 재검증은 다른 실행이다. 이번 검증은 제품 인증·실제 장비·모델 실행/stop ACK가 아니다.

## HW-02 소비 범위 재리뷰

1f99b31의 optional memory/GPU/runtime·WSL 경계 변경을 검토했다.
Windows/Python3.14.5/pytest9.2.0/Ruff0.14.4, 저장소 루트:

```text
PYTHONUTF8=1, PYTHONPATH=agent/src + recommendation
python -m pytest agent/tests tests recommendation/tests -q
590 passed, 1 skipped, 89 subtests passed in 11.07s
# agent 디렉터리
python -m ruff check src tests
All checks passed!
```

skip1은 Windows symlink 권한 제한이다. 초기 로컬 명령에서 recommendation PYTHONPATH가 누락된 collection 오류를 바로잡았으며 제품 결함으로 세지 않는다.
현재 head의 [CI](https://github.com/eouya2/local-llm-compass/actions/runs/42842513084)는 agent/tests+test_hardware_contract 범위이며 세 OS 각각577개와 Ruff 성공이다.
실제 로그: macOS1.48s, Windows3.94s, Ubuntu3.11s. 로컬 root/추천 포함 범위와 개수를 구분한다.

합성 Fastfetch 출력8종과 작성자의 M5/Spark/WSL 보강 report3종이 현재 backend schema/format/의미·Report DTO/JSON roundtrip을 통과했다.
schema/semantics의 upstream/backend Git blob도 동일하다. 역사적 실측 시각을 바꾸거나 제품 DB에 seed하지 않았다.
기본 저장 코드가 전체 report 객체를 보존함을 검토했지만 새 보강3종의 제품 인증 HTTP/DB를 직접 수행했다고 주장하지 않는다.
[최신 head의 백엔드 scoped APPROVE](https://github.com/eouya2/local-llm-compass/pull/37#pullrequestreview-5851544579)를 게시했다.
collector/추천/CI 코드는 수정하지 않았고 인증/lifecycle·인프라 리뷰·#13 전체 종료는 별도다.

## REC-07 백엔드 리뷰

recommendation 디렉터리, Python3.14.5:

```text
python -m unittest discover -s tests -v
Ran 13 tests in 0.874s
OK
```

동일 Python process의 두 소스 경로를 각각 먼저 배치한 별도 격리 interpreter에서:

```text
backend only: import app -> OK
recommendation only: from contract import Request -> OK
REC first + backend: ImportError: cannot import name 'openapi_contract' from 'contract'
BE first + recommendation: ImportError: cannot import name 'Request' from 'contract'
```

이는 새로 설치하는 REC py-module contract가 기존 BE 이름과 충돌하는 통합 반례다. 실제 운영 장애/데이터 손실을 재현했다는 주장은 아니다.
REC에는 고유 import 이름과 함께 import하는 회귀 검사를 요청한다. 임의 sys.path 우회나 추천 소스 수정은 하지 않는다.
LoRA training을 기존 Configuration에 보존하면 extra_forbidden, priority=context는 literal_error임을 별도 검증했다.
필드를 제거하는 adapter를 만들지 않고 REC07_MAPPING_PROPOSAL.md에 config-v2/target/전체dataset/rank·context 제안을 기록했다.
이는 아직 구현/계약 동결이 아니다. BE-01의 확정/미구현·M1 기준 회신은 INTEGRATION_BASELINE.md를 따른다.

우리 PR Draft, 열린 Issue와 모든 독립 리뷰·실제 통합 gate를 유지한다. 이 검증으로 GitHub PR을 병합하거나 Issue를 닫지 않았다.
