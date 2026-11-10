# BE-01 계약 검증

검증일: 2026-11-08 Asia/Seoul. Windows / Python 3.14.5 / pytest 9.2.0.
적용 revision: `34a16a7927b07cd54d5385644d04c28814119f16`.
최종 증적 커밋은 이 문서만 변경한다. 위 revision의 코드/fixture를 실제 저장소 backend에서 실행했다.
계약 테스트는 실제 인증·DB·작업 실행·장비 측정 증거가 아니다.

## 실행 명령과 성공 원문

```sh
python -m pytest tests -q --junitxml=test-results/contract.xml
git diff --check
```

pytest 출력 중 최종 결과 원문:

```text
........................................................................ [ 60%]
...............................................                          [100%]
119 passed, 1 warning in 6.47s
```

종료 코드 0. `git diff --check`는 출력 없음, 종료 코드 0.
경고 원문(환경 경로 생략):

```text
StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
```

검증 내용: OpenAPI lint/생성물 일치, 30개 API의 인증 명세/오류/미구현 거부,
36개 DTO 예제, 역할·소유권 정책 결정, terminal 상태 전이,
dataset 필수값·빈 text 거부, HW 3개 예제의 schema/format/의미 검사,
잘못된 date-time/URI·unknown·GPU 증거 scope 거부, 고정 HW 파일 해시와 실제 JSONL checksum 일치.
인가 정책 테스트는 결정 함수에 대한 테스트이며 실제 DB 기반 타인 리소스 접근 차단 테스트가 아니다.

## 개발 중 실제 실패와 수정

초기 OpenAPI 생성은 외부 HW ref를 Pydantic에 직접 넣어 실패했다.

```text
KeyError: '#/components/schemas/HardwareReport'
```

생성 뒤 공통 HW schema를 병합하도록 수정했고 OpenAPI lint/예제 검증으로 확인했다.
GPU scope 회귀 fixture는 source 필드가 빠져 의미 검사 전에 schema에서 거부됐다.

```text
AssertionError: assert 'local_probe requires observation scope' in ['schema:$.evidence[4]']
1 failed, 116 passed, 1 warning in 6.55s
```

fixture 필수 source를 추가해 문제 scope는 거부하고 올바른 execution_environment scope는 통과하도록 확인했다.
JSONL bytes 확인에서는 초기 checksum 불일치가 검출됐다.

```text
AssertionError: assert 'sha256:c6328...14cb262b7627e' == 'sha256:cd322...2b0e9366293dd'
1 failed, 118 passed, 1 warning in 6.90s
```

JSONL 줄바꿈을 LF로 고정하고 실제 바이트 checksum을 metadata와 fixture에 반영했다.
.gitattributes로 checksum 대상 파일의 자동 줄바꿈 변환을 막았다.

## 미실행·남은 검증

- 실제 사용자 인증/토큰 발급·DB migration·동시 idempotency·runner lease·설치/작업 실행: 후속 구현 범위, 미실행.
- 실제 CPU/Apple/NVIDIA 장비: NOT_TESTED. HW fixture는 합성 데이터.
- HW-01 기준 revision: 43b2fb96ef5affa0a590fc1d2dd11c9421510ebc. PR #35 최종 수정 반영과 실제 통합은 미완료.
- GitHub Actions 결과는 PR Checks에 기록된다. 계약 CI를 추가했으며 기존 migration CI의 Alembic 부재는 해결되지 않았다.
- frontend/infrastructure 리뷰 및 인증/REC-07/TTL 계약 확정은 대기 중. #6을 종료하지 않는다.

## 2026-11-08 후속 계약 보완 검증

적용 코드 revision: `3974f70689c07f45499637a15de38af834104eb9`.
환경: Windows / Python 3.14.5 / pytest 9.2.0. 아래 증적 추가 커밋은 문서만 변경한다.

backend 디렉터리에서 실행:

```sh
python -m pytest tests -q --junitxml=test-results/contract.xml
git diff --check
```

최종 출력 원문:

```text
........................................................................ [ 33%]
........................................................................ [ 67%]
......................................................................   [100%]
214 passed, 1 warning in 9.13s
```

pytest와 git diff --check 모두 종료 코드 0. 경고는 앞서 기록한 Starlette/httpx deprecation 1건이다.
최초 재실행에서 작업 디렉터리를 저장소 루트로 잘못 지정했을 때 아래 collection 오류가 있었다.

```text
ModuleNotFoundError: No module named 'contract'
ModuleNotFoundError: No module named 'models'
1 warning, 3 errors in 1.69s
```

README/CI의 지정 위치인 backend에서 다시 실행해 위 성공 결과를 확인했다. 현재 도구는 소스 디렉터리에서 실행하는 계약 미리보기이며 배포 wheel/컨테이너 검증은 하지 않았다.

보완 범위:

- 총 44개 업무 API 동작: catalog 등록/상세/비활성화, 동의 조회/철회, 작업 재시도/로그/결과, 진단 실패/취소 추가.
- model checksum·지원 근거/시각, algorithm/catalog revision, configuration schema/backend version 추가.
- catalog:write 명시 및 권한 없는 변경의 정책 거부 검증.
- plan digest에 정확한 configuration 결합. backend/version/model revision/context/quantization/package version 변경 시 digest가 달라지고 객체 키 순서만 바꾸면 유지됨을 검증.
- retry payload의 config/dataset override 거부, incomplete lease/잘못된 timestamp/잘못된 terminal event 거부.
- 오프라인 schema/format/Pydantic/HW 검증 진입점, 오류에서 입력 원문 제거와 누락 필드 JSON Pointer 검증.
- 전체 작업 계획, 팀 답변 대기 사항, BE-02 테이블/제약/검증 준비안 기록.

HW-02 리뷰에 사용한 별도 증거(실제 장비 측정/HTTP 통합 아님):

- HW-02 revision: e7137c58cbfd6299a6cee6a95ba4169d007d3ee8.
- `PYTHONUTF8=1`, `PYTHONPATH=<HW-02>/agent/src` 설정, HW-02 루트에서 `python -m pytest agent/tests tests -q`.
- 원문: `291 passed, 1 skipped, 3 subtests passed in 3.62s`. Windows symlink 생성 권한으로 1건 skip.
- 8종 합성 Fastfetch fixture의 normalize 출력이 BE-01 hardware 검증을 통과했다.
- UTF-8 설정 없는 한국어 Windows의 테스트 subprocess decode 오류를 재현했고 PR #37 Comment 리뷰에 로컬 안내 보완 제안으로 기록했다.
- PR #35 수정·병합 및 HW-02 diff 정리/CI 재확인, 등록/인증/lifecycle 통합은 여전히 대기다.

기존 migration CI의 alembic.ini 부재는 해결되지 않았다. DB 파일을 가짜로 만들거나 기존 검사를 건너뛰게 변경하지 않았다.
