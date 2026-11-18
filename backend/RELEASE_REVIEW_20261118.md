# Release backend review — 2026-11-18

## 대상과 변경

검토한 스택은 #93 `2c1ae372`, #94 `12f1b799`, #95 `602901e2`, #96 `23997f95`다.
이전 #70/#92는 병합되지 않은 채 종료되었으므로 그 수정이 포함되었다고 간주하지 않는다.
새 백엔드 브랜치는 #96에서 분기하고 기존 백엔드 수정만 이식했다. 다른 역할의 구현은 변경하지 않았다.

- 관측 성능은 전체 설정·고정 runtime·speculative draft뿐 아니라 동일 보고서의 GPU 대상까지 일치해야 재사용한다.
  장치 변경·장치 누락·새 보고서에서 같은 `gpu-0`을 재사용하면 `observed_performance=null`이다.
  기존 보고서의 과거 추천 조회에는 원래 실측이 남는다. 보고서 간 물리 장치 동일성은 추정하지 않는다.
- 원본 추천 snapshot·digest에 조회 시점의 관측 성능을 저장하지 않는다. 실행·증적·로그는 기존 소유권 경계를 유지한다.
- 로컬 소유자/runner/HF 토큰과 사용자 경로의 로그 마스킹, 산출물/증적 fixture와 byte-accurate vendor 정책을 복원했다.
- 추천 입력의 모델·runtime checksum, 플랫폼/CPU·유효기간·설정 거부 사유를 구분한다.
  후보로 거부된 입력이 별도 보정 자료로 유효한지는 `calibration_usable`로 구분하며 추천 계산·정렬은 변경하지 않았다.
- 설치 credential의 생성·만료 시각을 동일 DB 시각으로 계산해 TTL 상한 초과를 해결했다.
- 작업 입력 → DB → lease → 채팅 polling → 여러 줄 응답의 줄바꿈 보존을 실제 PostgreSQL에서 검증했다.
- REC-07 설치 프로필/관측 runtime 분리는 [협의안](proposals/REC07_RUNTIME_BINDING.md)이다.
  합의 전 wire 계약을 임의 변경하지 않았으며 이 결함을 해결 완료로 표시하지 않는다.

## 실행 증거

백엔드 소스 `08ec61c`에서 최종 전체 검사를 실행했다. 결과 원문은
`verification/release-20261118/`에 보존한다. 이후 문서만 추가한 커밋과 구분한다.

| 검사 | 실제 결과 |
| --- | --- |
| 원본 #96 전체 백엔드 | `1 failed, 1072 passed, 2 skipped in 348.95s` |
| GPU 대상 회귀 수정 전 | `2 failed, 10 passed in 21.54s` |
| GPU 대상·채팅·여러 줄 전달 수정 후 | `22 passed in 32.82s` |
| 중간 수정본 `c44883c` 전체 백엔드 | `1092 passed, 2 skipped in 263.43s` |
| 최종 소스 `08ec61c` 전체 백엔드 | `1093 passed, 2 skipped in 242.03s` |
| 추천 adapter 최종 단위 검사 | `27 passed in 2.34s` |
| 백엔드 Ruff | `All checks passed!` |
| 추천 기존 검사 | `366 passed, 118 subtests passed in 8.51s` |
| Agent TUI·연결·채팅·작업 검사 | `362 passed in 54.48s` |
| 웹 검사·테스트·빌드 | lint 성공, `131 passed (17 files)`, TypeScript/Vite build 성공 |

실행 환경: Windows 호스트의 분리된 Linux 컨테이너, Python 3.13.18, PostgreSQL 17,
Node 24.21.0. 추천 기존 검사는 Windows/Python 3.14.5에서 실행했다. 테스트 DB·네트워크는 실행마다 생성·정리했고 기존 데모 데이터는 변경하지 않았다.
백엔드 의존 버전·라이선스 원문은 전체 검사 로그 앞부분에 기록했다.

백엔드 실행 명령은 `/code/backend`에서 다음과 같다. `DATABASE_URL`은 일회용 DB,
`PYTHONPATH=/code/backend:/code/recommendation`, `REC08_PLATFORMS_PATH`는 같은 소스의 REC-06 catalog를 가리켰다.
이미지에 남아 있는 과거 소스/정책을 import하지 않도록 경로를 지정했다.

```sh
python -m alembic upgrade head
python -m alembic downgrade base
python -m alembic upgrade head
python -m pytest -q -ra --tb=short
python -m ruff check backend
```

추가 검사 명령:

```sh
PYTHONPATH=recommendation python -m pytest recommendation/tests -q
PYTHONPATH=agent/src python -m pytest agent/tests/test_tui.py agent/tests/test_connection.py agent/tests/test_chat_session.py agent/tests/test_job_worker.py -q
cd web && npm ci --no-audit --no-fund && npm run lint && npm test && npm run build
```

전체 백엔드의 skip 2개는 실제 설치 산출물을 요구하는 opt-in installer smoke다.
Agent 362개는 위 네 모듈 검사이며 Agent 전체/실제 Mac 설치 검증이 아니다.
웹 최초 시도는 `/web`만 복사해 sibling `tools/`·`recommendation/` import 2건이 실패했다.
전체 저장소 문맥으로 다시 실행한 결과가 위 131개이며 제품 코드를 바꿔 통과시키지 않았다.
재현 스크립트는 `verification/release-20261118/rec_controls.py`와 `tui_paste_probe.py`다.
REC control은 `python backend/verification/release-20261118/rec_controls.py`, paste control은
Textual 8.2.8 설치 후 같은 디렉터리의 `tui_paste_probe.py`로 실행한다.

Actions 자동 실행은 저장소의 기존 billing 제한 정책으로 비활성화되어 있다.
위 결과를 GitHub Actions 성공이나 실제 장비 실행으로 표기하지 않는다.

## 미해결 리뷰와 소유자 인계

1. REC: planned 설치 프로필과 관측 runtime ID의 버전 있는 계약 합의·adapter 연결이 필요하다.
2. REC: REC-04가 host RAM 부족으로 `does_not_fit`인 경우에도 REC-08에서 target pool 수치만 남겨
   borrowed/fitted 후보를 eligible로 유지할 수 있다. 합성 control에서 VRAM 10224/99000,
   RAM 2458/1인 결과를 전달해도 선택되었다. 모든 필수 pool 부족을 유지·추적해야 한다.
   이는 계산 결과를 선택 정책에 투영한 합성 검사이며 제품 학습 실행을 뜻하지 않는다.
3. REC: NF4 double=false+양수 nested, int8 double=true, MLX affine+양수 nested가 현재 모두 `fits`다.
   checksum 불일치로 거부된 allocation의 policy revision/assumptions도 결과에 남는다.
   거부된 출처를 유효한 계산 근거로 표시하지 않도록 수정·회귀가 필요하다.
4. HW/TUI: #96의 `Input` 위젯에 `첫 줄 질문\n둘째 줄 조건\n마지막 줄`을 Paste하면
   실제 값은 `첫 줄 질문`만 남았다. 백엔드는 줄바꿈을 보존한다. 여러 줄 입력 위젯/제출 규칙과
   여러 줄 paste → 서버 전송 내용의 회귀 검사가 필요하다.
5. HW: native Windows에서 `agent/tests/test_runner_process.py:360`의 `signal.SIGKILL` 참조가
   수집 단계에서 `AttributeError`를 낸다. Mac 한정 릴리스와 별도로 플랫폼 guard가 필요하다.
6. HW/통합: Mac 실제 설치·MLX 다중 대화와 Spark/WSL2 실제 장비 확인은 각 소유자의 증적이 필요하다.
   이번 Linux headless 테스트로 대체하지 않는다.

기존 테스트가 모두 통과해도 위 독립 control에서 확인한 문제는 사라지지 않는다.
REC 계산기·Agent/TUI·Compose·이미지·CI 구현은 이번 백엔드 PR에서 수정하지 않았다.

## 발표 범위

- 백엔드 관점에서 검증한 범위: 소유자 인증/소유권, 진단·카탈로그·추천 저장/조회,
  계획·동의·배정·lease·로그·결과·채팅 전달의 API/실DB 동작과 실패 경계.
- 과거 데모 revision의 실제 CPU 실행 증거는 그 revision의 증거다. 새 #93~96 스택 전체가
  이미 배포·병합·실장비 E2E 완료되었다고 설명하지 않는다.
- 로컬 Agent는 진단·실행·모델 대화를 담당한다. `workload-availability.local_agent.local_tools=false`이며
  LLM의 로컬 파일/명령 도구 루프(harness)는 미구현이다. 발표에서 지원 기능으로 주장하지 않는다.
- 학습은 정확히 일치하는 실측 설정의 지원/근거와 실행 검증 상태를 구분한다.
  미실측/unknown을 불가능 또는 실행 성공으로 바꾸지 않는다.
- 중간발표에는 확인된 한 흐름과 한계를 보여준다. 미해결 계약·추천 계산·TUI paste를 남긴 상태에서
  전체 릴리스 완료나 병합 승인을 선언하지 않는다.
