# 최종 백엔드 검토와 검증 기록

2026-11-18 KST. 검토 대상 #89 `2c1ae372baa648b60395097efab09bccfbe72bd0`, 백엔드 수정 `133d118`, runtime 계약 초안까지 포함한 최종 검증 소스 **`33bb304fbc6507d034c0c8df65cda9dd2de10ea0`**. 이후 문서 커밋과 실행한 소스를 구분한다. 새 API 계약 합의·타 역할 승인·develop 병합·Issue 종료는 수행하지 않았다.

## 백엔드 수정

| 문제 | 수정과 검증 |
| --- | --- |
| 동일 모델·문맥이면 다른 설정의 속도가 붙음 | 전체 Configuration, 실제 log lease의 runtime profile/backend, 동의한 draft ID/revision/token 수를 대조한다. 로그의 speculative 표기가 계획과 다르면 제외한다. CPU·Metal·CUDA의 정상 draft 측정과 일반 후보·다른 quantization/batch/version/profile을 구분한다. |
| draft를 제거하고도 그 실행의 속도·메모리를 실측으로 표시 | 속도 수치를 제거하고 보수적인 메모리 상한을 borrowed/estimated로 표시한다. 제외 이유와 원래 근거는 trace에 남긴다. REC 정렬 알고리즘은 수정하지 않았다. |
| 최소 macOS 미달·미관측에서 MLX 선택 | 고정 wheel별 가장 낮은 호환 Apple tag 중 가장 높은 OS 요구를 계산한다. 관측 버전이 충족할 때만 MLX를 선택하며 Metal/CPU 대안은 유지한다. 15.7.2·null·잘못된 값·26.0·27.2.1 대조를 포함한다. |
| #63의 정상 과거 CPU 추천 조회가 409 | 저장된 단일 CPU 프로필·backend/version이 일치할 때 조회 응답을 투영한다. 원본 snapshot은 쓰지 않는다. 소유자 조회·타인 404와 이력 불변을 검증한다. 새 계획의 현행 profile/관측 검사는 유지한다. |
| persisted job 로그는 runner/enroll 형식만 마스킹 | 기존 access log 마스킹을 privacy.py에서 공유한다. HF·install·Bearer·운영자의 LOCAL_OWNER_TOKEN과 사용자 경로를 저장 전에 가린다. 로그 멱등·sequence·소유권도 유지한다. |
| 일부 backend vendor JSON의 Windows 줄바꿈 변환 | MLX·speculative-pairs·torch manifest JSON의 바이트를 .gitattributes에서 고정한다. manifest checksum을 다시 계산하거나 검사를 약화하지 않았다. |

이번 변경은 backend와 backend vendor를 위한 .gitattributes 규칙만 수정한다. frontend, Agent collector, 추천 알고리즘/계산기, Dockerfile/Compose/CI/릴리스 구현은 변경하지 않았다.

## 실제 검사

Windows 호스트의 Docker Desktop에서 기존 API 이미지를 **테스트 환경으로만** 재사용하고, 소스를 별도 컨테이너 /code로 복사해 임시 PostgreSQL 17-alpine 전용 네트워크·DB에서 실행했다. 기존 데모 컨테이너의 소스·환경·데이터를 바꾸지 않았다. 임시 컨테이너/네트워크는 종료·제거했다.

- Python **3.13.18**, `DATABASE_URL`의 DB 이름은 `backend_review_test`.
- 테스트 소스 경로: `PYTHONPATH=/code/backend:/code/recommendation`, `REC08_PLATFORMS_PATH=/code/recommendation/contracts/rec06/catalog.json`.
- backend에서 `python -m alembic upgrade head`, `downgrade base`, `upgrade head`, 이어서 `python -m pytest -q -ra --tb=short`.
- 최종 원문: **`989 passed, 2 skipped in 393.97s (0:06:33)`**, 모든 migration 명령과 전체 실행 exit 0.
- 2 skip은 `test_agent_install.py:93`의 opt-in 실제 Agent wheel/runtime 설치 smoke다. `AGENT_INSTALL_SMOKE=1`과 빌드된 assets가 필요하다. DB 테스트를 제외하거나 skip을 새로 추가하지 않았다.
- 집중 검사 원문: `225 passed in 68.69s (0:01:08)`. 초안 schema 검사도 별도로 `6 passed in 0.81s`였다.
- 후속 테스트 fixture alias 정리 `9aecb6781e0567162dfa40896fa7136b35458370`: 산출물·증적 실제 DB 검사 `10 passed in 26.43s`, backend 전체 Ruff와 git diff --check 통과. 제품 로직 변경은 없으며 전체 989개 실행 소스와 구분한다. 전체 로그는 작업공간 `work/backend89-final-full-linux.log`, 집중 검사 `work/backend89-targeted-final-linux.log`, 실행기 `work/test_backend89_container.py`에 보존했다. 실행기는 저장소 제품 코드/CI 변경이 아니다.

독립적으로 재실행할 때는 Python 3.13 이상에 저장소의 backend[test]·recommendation[test] 의존성을 설치하고 데이터가 없는 전용 PostgreSQL `_test` DB에서 위 migration/pytest 명령을 실행한다. 공식 POSIX 실행기는 저장소 루트의 `bash scripts/test-local.sh contract backend`다. 운영 DB에서 downgrade하지 않는다.

## 실패 검출과 환경 오류의 구분

초기 Windows 가상환경은 새 의존성이 없어 31개 collection error로 종료했다. dependency 미설치와 PyPI DNS 문제를 제품 결함으로 분류하지 않았다. Linux 컨테이너로 검사 경로를 바꿨다.

Windows CRLF checkout의 원본 JSON/JSONL이 고정 checksum과 달라 초기 전체 실행은 `12 failed, 960 passed, 2 skipped, 3 errors`였다. 내용 변경 없이 Git blob의 원본 바이트로 대조했고, 커밋에는 backend vendor의 checkout 규칙만 넣었다. 다른 역할의 측정 파일·계약 원본과 checksum은 수정하지 않았다.

회귀 추가 중에는 `8 failed, 131 passed`였고, 수정 중 과거 이력을 UPDATE하려던 테스트 fixture와 불완전한 설정 대조군도 실패했다. fixture는 과거 형태의 별도 행을 INSERT하고 실제 configuration을 일치시키도록 고쳤다. 정상 검사까지 실패하게 만든 임시 SQL도 수정했다. 해당 중간 실패를 제품의 새 결함 수로 세지 않는다.

기존 이미지의 REC08_PLATFORMS_PATH가 이전 /app 카탈로그를 가리키면, 새 /code 소스가 다른 조건으로 판정되어 CUDA fixture가 needs_information이 됐다. 검토 소스와 카탈로그 경로를 모두 명시해 해결했다. 이 환경 오류를 숨기려고 CUDA 지원 조건이나 테스트 assertion을 완화하지 않았고, 임시 진단 파일·CUDA fixture 변경도 제거했다.

## 오픈소스 실행·라이선스 증거

아래는 실제 검사 환경의 distribution metadata다. 모든 선언 의존성의 설치 버전이 pyproject.toml 범위에 속함을 검사했다. 수업에서 이미 쓴 기술인지 여부는 이 metadata로 판단할 수 없으므로 **수업 외 OSS 인정 여부는 미확인**이다.

| 배포판 | 실제 버전 | 설치 metadata의 license |
| --- | --- | --- |
| FastAPI | 0.163.1 | MIT |
| Pydantic | 2.14.3 | MIT |
| SQLAlchemy | 2.0.57 | MIT |
| Alembic | 1.20.1 | MIT |
| psycopg | 3.3.9 | LGPL-3.0-only |

전체 검사는 HTTP→실제 PostgreSQL 저장·조회·인가·경합·migration을 검증한다. 보고서·정책·Agent 업로드·학습 산출물은 테스트 입력이다. 실제 CPU D6 실행·API 재시작 증거는 #52의 098e48a 기록이며 이번 33bb304의 실제 장비 실행으로 바꾸어 기록하지 않는다.

## 아직 남은 검토

- REC-07 observed/planned runtime binding은 미승인이다. proposals/REC07_RUNTIME_BINDING.md와 schema/거부 예제를 준비했으며 운영 계약에 반영하지 않았다.
- #89에서도 REC-04의 allocation checksum 불일치 시 policy_revision·assumptions가 남고, double_quantization=false와 양수 nested metadata가 fits가 되는 사례가 재현됐다. 추천 담당의 수정·재검증이 필요하다. 계산기 소스는 수정하지 않았다.
- Windows에서 Agent test_runner_process.py를 collect하면 signal.SIGKILL 참조로 collection error가 재현됐다. Agent 담당의 수정 사항이다.
- backend의 추정·정책 순위·엔진 간 정렬과 REC 모듈 소유권 경계, 삭제·보존/purge 운영 정책은 공동 확인이 필요하다.
- #89와 후속 수정의 독립 리뷰·통합 인수, CI 실행 정책과 최종 릴리스는 해당 담당과 확인한다. 계정 제한으로 시작되지 않은 GitHub Actions를 로컬 성공으로 대체 기록하지 않는다.
