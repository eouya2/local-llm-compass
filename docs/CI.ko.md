# CI 운영 가이드

이 문서는 private 저장소 `eouya2/local-llm-compass`의 5인 학생 프로젝트용 CI 기준입니다. 로컬 모듈·계약·Compose 검사, 실제 하드웨어 실행과 GitHub Actions의 실행 결과는 별도 증거로 구분합니다.

## 현재 상태: 자동 실행 중단, 로컬 테스트로 검증

2026-11-15부터 GitHub Actions의 자동 실행(PR·push)을 껐습니다. 비공개 저장소의 Actions 사용량이 결제 한도에 걸려 job이 시작조차 되지 않았기 때문입니다("recent account payments have failed or your spending limit needs to be increased"). 워크플로 파일은 그대로 두고 트리거만 `workflow_dispatch`(수동 실행)로 남겼습니다. 결제 문제가 풀리면 Actions 탭에서 수동으로 돌릴 수 있습니다.

포함된 Actions compute 할당량은 **계정의 각 결제 주기 시작**에 초기화됩니다. 모든 계정이 매월 1일이거나 실패한 실행을 삭제하면 복원되는 것은 아닙니다. 유효한 결제 수단이 없으면 포함량 소진 후 차단되고, 결제 수단이 있어도 차단 예산이 적용될 수 있습니다. 따라서 위 오류만으로 결제 실패와 예산 소진을 구분하거나 정확한 재개 날짜를 단정하지 않습니다. 저장소 소유자의 Billing에서 주기·결제 상태·예산을 확인해야 하며, 자동 실행 트리거는 별도로 다시 켜야 합니다. [GitHub 공식 과금·초기화 조건](https://docs.github.com/en/billing/concepts/product-billing/github-actions)

검증은 같은 명령을 로컬에서 실행하는 `scripts/test-local.sh`로 합니다.

```bash
scripts/test-local.sh                    # 전체: agent contract backend recommendation web integration
scripts/test-local.sh agent backend      # 일부만
```

- 필요한 것: Python 3.13(`PYTHON=...`으로 지정 가능), Node.js 22와 npm(web), Docker(backend, integration).
- 워크트리마다 `.venv-test/`에 테스트용 가상환경을 만들고, 의존성 파일이 바뀌면 다시 만듭니다.
- backend는 임시 `postgres:17` 컨테이너에서 `upgrade head → downgrade base → upgrade head` 뒤 전체 테스트를 실행하고 컨테이너를 지웁니다.
- contract는 먼저 `tests/ops`(운영·릴리스 스크립트 단위 테스트)를, 이어 backend 계약 테스트를 실행합니다.
- integration은 비어 있는 포트와 새로 만든 비밀값으로 별도 compose 프로젝트를 띄워 smoke 테스트, DB 영속성 확인, 재실행을 한 뒤 컨테이너·볼륨·이미지를 지웁니다. 개발자의 기존 compose 볼륨에는 손대지 않습니다.
- 로그는 `test-results/local/<suite>.log`에 남고, 마지막에 suite별 결과 표와 커밋을 출력합니다. **PR에는 이 표를 붙입니다.** 같은 표와 전체 commit, worktree 수정 여부는 `test-results/local/summary.md`에도 저장되어 릴리스 gate가 읽습니다.
- agent는 실행한 운영체제에서만 검사됩니다(Actions는 Linux·macOS·Windows 3종). 다른 OS 결과가 필요한 변경은 해당 장비에서 따로 실행해 기록합니다.

## 워크플로 목록

`.github/workflows/`에는 아래 테스트 Workflow 5개가 있습니다. 지금은 수동 실행 전용입니다. agent Workflow는 실제 감지기·계약 테스트를 실행하며, 5개 파일이 있다는 것만으로 평가 기준의 5종 테스트 검증을 완료한 것은 아닙니다.

| 파일 | 필수 체크로 사용할 고유 job 이름 | 예상 구현 위치 | 핵심 검증 |
| --- | --- | --- | --- |
| `frontend-test.yml` | `frontend / lint-test-build` | `web/` | Node.js 22, `npm ci`, oxlint, Vitest(JUnit), `tsc -b`·Vite build |
| `backend-test.yml` | `backend / migration-pytest` | `backend/` | PostgreSQL 준비, 구현된 DB의 Alembic migration, pytest; 계약 전용 단계의 migration 미실행 명시 |
| `agent-test.yml` | `agent / pytest (ubuntu-latest / macos-latest / windows-latest)` 각각 1개 | `agent/` | Python 3.13, 플랫폼 fixture·수집/파일 오류·HW-01 계약 pytest, Ruff |
| `recommendation-test.yml` | `recommendation / pytest` | `recommendation/` | pytest |
| `integration-test.yml` | `integration / compose-pytest` | `compose.yml`, `web/`, `backend/`, `tests/integration/` | `compose.yml` 검증·build·기동(`--wait`), 호스트 pytest smoke(proxy·Host/Origin 차단·토큰 비노출·내부 포트 비공개), 컨테이너 재생성 후 DB 영속성·재준비 확인과 smoke 재실행, 로그, 정리 |

각 워크플로는 예상 디렉터리, 의존성 선언, 테스트 디렉터리가 없으면 실패합니다. pytest의 빈 테스트 컬렉션(exit code 5)을 성공으로 바꾸는 옵션이나 `|| true`를 테스트 명령에 사용하지 않습니다. 프런트엔드 테스트 역시 테스트 없음 성공 옵션을 추가하지 않습니다.

HW-02 구현 커밋 `2283a4f`의 [실제 Agent tests 실행](https://github.com/eouya2/local-llm-compass/actions/runs/42383788972)은 Ubuntu·macOS·Windows **각각 286 tests + Ruff 성공**, OS별 JUnit artifact 3개를 확인했습니다. 나머지 4종 Workflow의 실제 제품 검증은 아직 후속입니다.

## M1 계약 → M2 첫 구현 PR → M3 통합 증적

1. M1에서 API·하드웨어·추천 계약과 최소 fixture를 합의합니다. M2의 INF-03(CI)과 INF-04(공통 fixture·테스트 틀)는 이 계약으로 시작하며 전체 실제 장비 검증 완료를 기다리지 않습니다. CPU·Apple·일반 NVIDIA·Spark·AMD의 정상/경계/오류 입력을 같은 규칙으로 관리합니다.
2. M2에서 각 담당자가 실제 코드, 의존성 선언·잠금 파일, 1개 이상의 의미 있는 테스트를 같은 첫 PR에 추가합니다. 모듈 경로 변경으로 해당 Workflow가 자동 실행됩니다.
3. 해당 PR에서 실제 성공·실패 로그와 테스트 수를 확인하고 실패하면 수정합니다. 기능 담당자가 테스트 코드를, 인프라 담당자가 실행 환경을 책임집니다.
4. 모듈 준비 후 같은 PR에서 해당 Workflow 파일 자체와 사용하는 공통 계약 파일도 경로 필터에 추가합니다. 초기에는 모듈이 없으므로 Workflow 파일만 바꾸는 문서·준비 PR을 제품 테스트 통과로 세지 않습니다.
5. M3 INF-05에서 다섯 Workflow의 성공·실패 검출·수정 후 복구 증적과 Compose E2E를 모읍니다. 미실행, 취소, 스킵은 통과가 아닙니다.

예시: frontend Workflow의 트리거는 다음과 같습니다(자동 실행 중단 이후).

```yaml
on:
  # Automatic runs are off (Actions billing limit); run scripts/test-local.sh instead.
  workflow_dispatch:
```

backend·agent·recommendation은 각각 동일 이름의 폴더를 감시합니다. agent는 `contracts/**`, 런타임 프로필 테스트가 인용하는 `docs/evidence/hw04/**`, 의미 검사기, 계약 테스트와 자기 Workflow 파일도 감시합니다. frontend는 `web/**`, integration은 `compose.yml`, `web/**`, `backend/**`, `tests/integration/**`와 각자의 Workflow 파일을 감시합니다.

서버 보호 적용은 선택 후속 작업 INF-07입니다. 경로 필터로 생략되는 Workflow를 모든 PR의 필수 검사로 지정하면 검사가 대기 상태로 남을 수 있으므로, 그 시점에 항상 실행되는 통합 gate 또는 필터 없는 실행 구조를 먼저 검증합니다. [GitHub 경로 필터 문서](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#onpushpull_requestpull_request_targetpathspaths-ignore)

기본 브랜치는 `main`으로 설정합니다. 일반 기능 브랜치는 `develop`으로 PR을 보내고 관련 이슈는 `Refs #번호`로 연결합니다. `develop` PR에서는 자동 종료 키워드를 사용하지 않습니다. `main`에는 검증된 릴리스 통합만 반영합니다.

## 워크플로별 계약

### Frontend

- 위치: `web/`
- 필수 파일: `package.json`, `package-lock.json`
- 명령: `npm ci`, `npm run lint`, `npm test -- --reporter=default --reporter=junit --outputFile.junit=test-results/frontend.xml`, `npm run build`
- artifact: `web/test-results/*.xml`
- 런타임: Node.js 22
- 테스트 러너는 테스트가 0개이면 실패하도록 프로젝트 설정을 유지합니다.

### Backend

- 위치: `backend/`
- 필수 파일/디렉터리: `pyproject.toml`, `tests/`. DB 모듈·migration·Alembic 설정 중 하나라도 존재하면 `alembic.ini`와 `migrations/versions`도 필수입니다. DB 구현이 전혀 없는 계약 단계에서는 migration을 실행하지 않았음을 Actions summary에 기록하고 실제 backend 테스트는 실행합니다.
- 테스트 의존성 계약: `python -m pip install -e '.[test]'`
- CI PostgreSQL URL: `postgresql+psycopg://test_user:test_password@localhost:5432/local_llm_compass_test`
- migration: 임시 CI DB에서 `upgrade head → downgrade base → upgrade head`를 순서대로 실행합니다. 운영 DB에는 이 전체 초기화 검사를 실행하지 않습니다. 데이터 보존·스키마 검증은 backend 테스트에 포함합니다. [Alembic 문서](https://alembic.sqlalchemy.org/en/latest/tutorial.html)
- 테스트: `python -m pytest tests --junitxml=test-results/backend.xml`
- `test_password`는 GitHub-hosted 임시 서비스 컨테이너 전용 공개 테스트 값이며 실제 자격 증명이 아닙니다. 이 계정과 값을 배포 환경이나 개발자 공유 DB에 재사용하지 않습니다.

### Agent / Recommendation

- 위치: 각각 `agent/`, `recommendation/`
- 필수 파일/디렉터리: `pyproject.toml`, `tests/`
- 테스트 의존성 계약: 각 디렉터리에서 `python -m pip install -e '.[test]'`
- 테스트: 각 `tests/`를 pytest로 실행하고 JUnit XML을 생성합니다.

HW-02 로컬 구현은 Fastfetch 형식의 플랫폼별 합성 fixture로 parser를 검사합니다. GPU 없는 입력, 복수 GPU, 전용/공유 메모리의 잘못된 승격 방지, null/필드 누락, 도구 부재, 권한 거부, timeout, 손상된 JSON, WSL/컨테이너 경계를 포함합니다. GPU 빈 목록을 GPU 없음으로 처리하거나 공유 메모리 budget을 실제 가용량으로 복사하는 구현은 실패해야 합니다. NVML·AMD SMI·Metal 보강 probe와 그 테스트는 아직 후속입니다. 단위 테스트에는 GPU 드라이버 설치나 실제 장비를 요구하지 않습니다.

agent Workflow는 Linux·macOS·Windows에서 같은 fixture/오류 테스트와 기존 HW-01 계약 테스트를 실행하고 OS별 JUnit artifact를 남깁니다. 실제 감지 도구 호출·수치 대조는 [M5 Max smoke 증적](evidence/hw02/M5_MAX.ko.md)에 기록합니다. fixture 통과가 원격 장비의 실제 감지·추론·학습 성공을 뜻하지 않습니다. DGX Spark·WSL2의 실제 감지는 2026-11-08 [별도 원격 검증](evidence/hw02/REMOTE.ko.md)에서 확인했고, 각 장비에서 292개 테스트도 통과했습니다. 모델 실행은 여전히 미검증입니다.

### Integration

- 의존성: 루트 pyproject 없이 `tests/integration/requirements.txt`의 고정 버전을 설치합니다.
- Compose 필수 값: `DB_PASSWORD`에는 job 범위의 공개 CI 전용 값 `ci-only-test-password`를 제공합니다. 실제 자격 증명이 아니며 배포 환경에 재사용하지 않습니다. `LOCAL_OWNER_TOKEN`과 `CATALOG_DATA_KEY`는 job마다 Python `secrets`로 새로 생성하고 `::add-mask::`로 로그에서 가립니다.
- Compose 파일: `compose.yml`
- `docker compose config --quiet` 후 `up --build --wait --wait-timeout 180`으로 서비스를 준비하고, smoke test는 `http://127.0.0.1:8080`만 사용합니다.
- 통합 테스트는 GitHub-hosted 러너 호스트에서 실행합니다.
- 서비스 로그는 성공/실패와 무관하게 Actions 로그에 출력하되, 애플리케이션이 토큰·연결 문자열·개인정보를 로그에 남기지 않도록 구현합니다. 전체 서비스 로그는 artifact로 업로드하지 않습니다.
- `docker compose down --volumes --remove-orphans`는 `runner.environment == 'github-hosted'`인 임시 CI 러너에서만 실행합니다. 이 워크플로 정의를 로컬 정리 스크립트로 재사용하지 않으며 개발자 로컬 볼륨을 자동 삭제하지 않습니다.

## 테스트 결과와 민감 정보

- artifact에는 명시된 `test-results/*.xml` 또는 프런트엔드의 XML 보고서만 포함합니다.
- `.env`, 환경 변수 덤프, 전체 로그, 데이터베이스 덤프, 모델 입력 원문은 artifact로 업로드하지 않습니다.
- 비밀번호, API 키, PAT, OAuth 토큰, 쿠키, private key를 저장소·이슈·PR·로그에 넣지 않습니다.
- 민감한 설정이 나중에 필요하면 GitHub Environments와 최소 권한 Secrets를 사용하고, PR 로그에 값이 출력되지 않는지 검토합니다.
- 모든 워크플로 권한은 `contents: read`이며 checkout 자격 증명 지속을 비활성화합니다.

## 일반 CI와 하드웨어 증거 분리

일반 GitHub-hosted 러너의 단위/통합 테스트는 외부 LLM, GPU, MLX, 유료 API를 mock 또는 deterministic fixture로 대체합니다. mock 기반 통과는 실제 하드웨어 실행 증거가 아닙니다.

실제 CPU, Apple MLX 또는 GPU smoke test는 별도 수동 절차와 별도 증거로 기록합니다. 다음 정보를 포함해야 합니다.

- 실행 하드웨어와 OS/runtime 버전
- 모델/가중치 식별자와 해시 또는 고정 버전
- 실행 명령, 입력 조건, 종료 코드
- 측정 결과와 정제된 로그
- 일반 CI 결과와의 차이 및 남은 미검증 항목

실제 하드웨어 테스트를 실행하지 않았거나 결과가 불명확하면 `성공`으로 기록하지 않고 `미실행` 또는 `미확인`으로 남깁니다.

## 5인 리뷰 운영

- 실제 GitHub 핸들은 `.github/CODEOWNERS.example`의 역할 지침에 따라 확인 후 매핑합니다.
- 존재하지 않는 예시 계정은 사용하지 않습니다.
- 모든 PR은 작성자 외 독립 리뷰어 1명 이상의 승인을 받습니다.
- 독립 리뷰어는 코드뿐 아니라 PR의 테스트 명령, 실제 결과, 증거를 확인합니다.
- 실제 팀 매핑 뒤 리뷰를 요청합니다. 서버 보호는 INF-07의 요금제·권한 조건이 해결된 경우에만 적용하며 현재 개발의 선행조건으로 삼지 않습니다.

## CD와 릴리스

INF-08의 배포 절차는 테스트 5종과 별개이며 [RELEASE.ko.md](RELEASE.ko.md)에 있습니다.

- `scripts/release.py build`는 `test-results/local/summary.md`(이 스크립트가 suite 결과, 전체 commit, worktree 수정 여부를 기록)를 **release gate**로 읽습니다. 6개 suite가 같은 commit, 수정 없는 worktree에서 모두 PASS가 아니면 빌드를 거부하고, `--staging-unverified`로만 `UNVERIFIED_STAGING` 번들을 만듭니다.
- 번들: web/api 이미지(`docker save`)와 image id, api가 배포하는 agent wheel, 이미지를 쓰는 `compose.yml`, `.env.example`·설정, 운영 스크립트, release note, `release-manifest.json`(version·tag·source commit·image id·파일 checksum·alembic head·CPU 필수/Apple·NVIDIA 조건부/NOT_TESTED 플랫폼 표), `SHA256SUMS`.
- `install`(깨끗한 설치·백업 후 업데이트)과 `rollback`(이전 번들 + 업데이트 전 백업)은 checksum이나 image id가 다르면 아무것도 바꾸지 않고 거부합니다.
- `.github/workflows/release.yml`은 수동 실행 전용입니다. `bundle` job이 6개 suite gate → build → verify → 러너에서 깨끗한 설치 → 번들을 workflow artifact로 올립니다. GitHub release를 만드는 `publish` job은 입력 `publish: true`와 보호된 `release` environment 승인이 있어야 실행되며 그 job에만 `contents: write`를 줍니다. registry push는 하지 않습니다.
- 결제 한도 때문에 이 workflow는 아직 실행하지 않았습니다. 같은 명령의 로컬 실행 기록(gate PASSED인 1.0.0-rc.5의 깨끗한 설치, 0.9.0 → rc.5 업데이트와 migration `0013_artifact_uploads`, MLX LoRA 어댑터의 백업·복구, 롤백, checksum 거부, 이전 rc.2의 업데이트 실패 후 롤백)은 [RELEASE_RC_M5.json](evidence/inf/RELEASE_RC_M5.json)입니다.
- 운영 도구(`scripts/backup.py`, `restore.py`, `release.py`, `compose_ops.py`)의 단위 테스트 `tests/ops/`는 contract suite(`scripts/test-local.sh contract`, `backend-contract.yml`)에서 Docker 없이 실행합니다.
