# REC-08 v1 검증 기록

## 최종 전체 회귀 — 2026-11-14 KST

사용자가 제공한 BE-01 `1452c2ccba7905bdc83f47afc082139e37023f81`의 backend archive를
CI와 같은 `.contracts/backend` 위치에 풀어 기존 계약 테스트를 그대로 실행했다.
처음에는 독립 interpreter가 임시 PYTHONPATH의 Pydantic을 찾지 못해 77 passed / 1 failed였다.
검토용 venv에 이미 설치한 의존성 디렉터리를 등록한 뒤 해결했다. 제품 코드와 테스트의
import 순서·별칭·assertion은 변경하지 않았다.

```text
python -m pytest tests -q
78 passed in 2.96s

python -m ruff check rec08_selector.py tests/test_rec08_selector.py tools/build_rec08_fixtures.py
All checks passed!
```

78개에는 REC-08 신규 51개와 기존 27개가 포함된다. 아래의 부분 실행·Git 이력 부재는
이전 시도 기록이며 현재 전체 회귀는 통과했다. 원격 CI와 wheel 빌드는 여전히 미검증이다.

날짜: 2026-11-13 KST. 기준: 사용자가 feature/31-recommendation-selector에서 제공한
9cbb6fc 기반 Git archive. 실제 커밋은 아직 생성하지 않았다. 알고리즘 코드 revision은
fixtures/rec08/*.json의 request.algorithm_revision 및 trace에 고정한다.

환경: Windows, Python 3.13.4, Pydantic 2.14.3, pytest 8.4.2, jsonschema 4.26.0,
Ruff 0.14.4. 검토 환경의 의존성은 별도 폴더이며 사용자 시스템 패키지를 변경하지 않았다.

## 실행 및 결과

최종 변경 후: 모델 최대 문맥의 unknown/초과/정상 회귀 3개를 추가했다.
REC-08 신규 테스트는 51개이며, 아래 부분 회귀 실행에 모두 포함됐다.

```text
python -m pytest tests --ignore=tests/test_import_namespace.py --ignore=tests/test_wire_contract.py -q
76 passed in 0.86s
python -m ruff check rec08_selector.py tests/test_rec08_selector.py tools/build_rec08_fixtures.py
All checks passed!
```

이전 단계 기록 (recommendation 폴더):

```text
python -m pytest tests/test_rec08_selector.py -q
48 passed in 0.45s

python -m pytest tests --ignore=tests/test_import_namespace.py --ignore=tests/test_wire_contract.py -q
73 passed in 0.80s

python -m ruff check rec08_selector.py tests/test_rec08_selector.py tools/build_rec08_fixtures.py
All checks passed!

python -m tools.build_rec08_fixtures
exit 0 (CPU-only, M5, Spark, WSL2 합성 fixture 생성)
```

첫 전체 실행은 69 passed, 1 failed, 1 error였다. 두 실패는 기존 테스트가
`git show 1452c2c:backend/...`를 호출하지만 archive에 Git 이력이 없기 때문이다.
테스트를 수정하거나 성공으로 표시하지 않았다. CI가 사용하는 동일 revision의 .contracts 사본을
요청했으며, 사용자 원본 저장소 또는 그 사본이 있어야 두 테스트를 추가 검증할 수 있다.
위 73개 실행의 --ignore는 이 제한을 드러내기 위한 로컬 부분 실행이며 CI 명령은 변경하지 않았다.

초기 fixture 생성 도구의 E402 4건은 import 경로 조작을 제거하고
`python -m tools.build_rec08_fixtures`로 호출하도록 수정해 해결했다.
wheel 빌드는 검토 환경에 setuptools.build_meta가 없어 실행하지 못했다.
CI의 editable 설치 및 실제 사용자 저장소 전체 테스트 결과는 아직 미확인이다.

## 검사 범위

- REC-07 Python 모델과 기존 공개 response JSON Schema를 모든 선택 결과에 대조.
- 네 플랫폼 CPU fixture 재생, 입력/후보/근거 순서 변경 시 동일 응답·trace.
- 메모리 등호/초과/0/음수, GPU 한도/unknown, 단일 target의 대안 격리.
- 미지원/조건부/unknown/만료/충돌/다른 backend 근거와 누락 metadata.
- quality/speed/context/memory 및 공통 tie-break, 속도 전체 비교군 fallback.
- placeholder snapshot 경계, 실패 실행 제외, 출력 NOT_TESTED 유지.
- LoRA/QLoRA 별도 작업 근거와 rank/dataset 보존.
- CPU unknown/VM/container context, GPU context·Spark와 Jetson 구분.

모두 합성 계약 회귀다. 실제 HW 감지·모델 다운로드·추론/학습·BE API/DB·Compose 연동은
수행하지 않았다. MemoryEstimate는 입력값이며 REC-02/03/04 계산 구현 완료가 아니다.
예약 메모리 정책 확정과 실제 카탈로그 adapter 연결 전 #31을 종료하지 않는다.
