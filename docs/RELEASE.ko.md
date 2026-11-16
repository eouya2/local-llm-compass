# 릴리스·설치·업데이트·롤백 (INF-08)

로컬 설치형 버전을 하나의 **릴리스 번들**로 만들고, 깨끗한 설치·이전 버전에서의 업데이트·롤백을 같은 도구(`scripts/release.py`)로 수행합니다. 외부 registry push, git tag, GitHub release는 하지 않습니다. 그것은 명시적인 릴리스 권한을 받은 뒤 `.github/workflows/release.yml`의 `publish` 단계에서만 합니다. 실제 검증 기록은 [RELEASE_RC_M5.json](evidence/inf/RELEASE_RC_M5.json)에 있습니다.

## 1. 버전과 release gate

- 버전은 [Semantic Versioning](https://semver.org/)(`1.0.0`, `1.0.0-rc.1`)입니다. tag는 `v<version>`이며 publish 때만 만듭니다.
- **gate**: `scripts/test-local.sh`(6개 suite 전체)가 남기는 `test-results/local/summary.md`가 같은 commit, 수정 없는 worktree에서 모두 PASS여야 `build`가 진행합니다. 아니면 이유를 나열하고 거부합니다.
- gate 없이 확인용 번들이 필요하면 `--staging-unverified`를 붙입니다. 이 번들은 manifest에 `UNVERIFIED_STAGING`으로 남고, `install`·`rollback`은 `--allow-unverified` 없이 거부합니다.

```bash
scripts/test-local.sh                       # 6개 suite, summary.md 작성
python3 scripts/release.py build --version 1.0.0 --output-dir releases \
    --gate-report test-results/local/summary.md \
    --previous-manifest releases/local-llm-compass-0.9.0/release-manifest.json
```

`build`는 `git archive`로 HEAD를 내보낸 뒤 그것만으로 빌드하므로 commit되지 않은 파일은 이미지·번들에 들어가지 않습니다. 추적 파일이 수정된 worktree는 거부합니다.

## 2. 번들 내용

| 경로 | 내용 |
| --- | --- |
| `images/web.tar`, `images/api.tar` | `docker save` 이미지. OCI label에 version·revision·source·created |
| `agent/` | api 이미지의 `/opt/agent-install`을 그대로 복사한 agent wheel과 4개 플랫폼 의존성 wheel, `manifest.json` (api가 배포하는 파일과 바이트 단위로 같음) |
| `compose.yml` | 소스 `compose.yml`에서 web/api의 `build:`를 `image: …` + `pull_policy: never`로 바꾼 것 |
| `.env.example`, `config/`, `datasets/` | compose가 mount하는 설정·예제 데이터 |
| `scripts/` | `release.py`, `backup.py`, `restore.py`, `compose_ops.py` |
| `RELEASE_NOTES.ko.md` | 버전·commit·gate·이미지·migration·호환성·지원 플랫폼·알려진 한계 |
| `release-manifest.json` | 아래 필드 |
| `SHA256SUMS` | 모든 파일과 manifest의 sha256(`sha256sum -c` 형식) |

`release-manifest.json`: `version`, `tag`, `source.commit`·`commit_time`, `release_gate`(suite별 결과와 거부 이유), `images`(tag, image id, tar 파일), `agent_packages`(플랫폼별 파일과 checksum), `database`(alembic head와 migration 순서), `platforms`, `upgrade_from`, `publish`(`NOT_PUBLISHED`), `known_limitations`, `files`(모든 파일의 sha256·크기).

### 지원 플랫폼 표

상태는 소스에 commit된 증적 파일로 정합니다. 필수 플랫폼(CPU)에 증적이 없으면 `build`가 거부하고, 조건부 플랫폼은 증적이 없으면 `NOT_TESTED`가 됩니다.

| id | 지원 | 상태(1.0.0-rc.2) | 측정 장비 | 미검증 |
| --- | --- | --- | --- | --- |
| cpu-inference | 필수 | VERIFIED | Apple M5 Max(macOS arm64), Ryzen 7 8745HS(WSL2 x86_64) | - |
| apple-mlx-inference / apple-metal-inference / apple-mlx-training | 조건부: Apple Silicon | MEASURED | Apple M5 Max | - |
| nvidia-cuda-inference | 조건부: NVIDIA + 맞는 CUDA 런타임 | MEASURED | DGX Spark GB10(Linux aarch64), RTX 4080 SUPER(WSL2 x86_64, 기여자 제출, llama.cpp만) | 다른 NVIDIA 장비, 외장 x86_64 GPU의 제품 E2E |
| nvidia-cuda-training | 조건부: bf16 NVIDIA | MEASURED | DGX Spark GB10(LoRA, QLoRA) | 외장 x86_64 NVIDIA GPU LoRA/QLoRA **NOT_TESTED** |
| amd-intel-gpu | 미지원(CPU로 대체) | UNSUPPORTED | - | - |

## 3. 설치·업데이트·롤백

모든 명령은 먼저 번들 전체 checksum(`files`, `SHA256SUMS`, agent manifest)을 확인하고, 하나라도 다르거나 목록에 없는 파일이 있으면 아무것도 바꾸지 않고 거부합니다. 이미지를 불러온 뒤에는 image id가 manifest와 같은지도 확인합니다. `.env`는 번들 밖에 두고 `--env-file`로 넘깁니다(`.env.example` 참고).

```bash
B=releases/local-llm-compass-1.0.0
python3 $B/scripts/release.py verify --bundle $B

# 깨끗한 설치: 같은 프로젝트에 데이터가 없을 때
python3 $B/scripts/release.py install --bundle $B --project local-llm-compass --env-file ~/compass.env

# 업데이트: 데이터가 있으면 --backup-dir가 필수. 백업(scripts/backup.py) → 이미지 load·id 확인
#   → up --no-build --wait (api가 시작할 때 alembic upgrade head)
python3 $B/scripts/release.py install --bundle $B --project local-llm-compass --env-file ~/compass.env \
    --backup-dir backups

# 롤백: 이전 번들 + 업데이트 전 백업. 이전 이미지를 불러오고 restore.py --force로 DB와 볼륨을 되돌려 검증
OLD=releases/local-llm-compass-0.9.0
python3 $OLD/scripts/release.py rollback --bundle $OLD --backup backups/<project>-<UTC 시각> \
    --project local-llm-compass --env-file ~/compass.env
```

- 업데이트가 실패하면(예: migration 오류로 api unhealthy) `install`이 실패 원인과 위의 rollback 명령을 출력합니다.
- 롤백은 업데이트 직전 백업 시점으로 돌아갑니다. **업데이트 뒤 만든 데이터는 롤백에 포함되지 않습니다.**
- 업데이트·롤백 동안 api가 멈추므로 connect 모드 agent는 종료됩니다. 끝난 뒤 다시 연결합니다([OPERATIONS.ko.md](OPERATIONS.ko.md) 3.2).
- 백업·복구 세부는 [OPERATIONS.ko.md](OPERATIONS.ko.md) 3.5를 따릅니다.

## 4. GitHub Actions (`release.yml`)

수동 실행(`workflow_dispatch`)만 있습니다(Actions 결제 한도로 자동 실행 중단, [CI.ko.md](CI.ko.md)).

1. `bundle` job: 6개 suite gate(`scripts/test-local.sh`) → `release.py build --gate-report` → `verify` → 러너에서 깨끗한 설치와 `/health/ready` 확인 → 번들을 workflow artifact로 업로드(7일). 권한은 `contents: read`.
2. `publish` job: 입력 `publish: true`이고 보호된 `release` environment 승인이 있을 때만 실행됩니다. 내려받은 번들을 다시 verify한 뒤 `v<version>` GitHub release를 만들고 번들 tar, manifest, `SHA256SUMS`를 올립니다(`contents: write`는 이 job에만).

이 workflow는 아직 실행하지 않았습니다(결제 한도). 아래 로컬 검증이 같은 명령을 실행한 기록입니다.

## 5. 검증 기록 (2026-11-16, Apple M5 Max)

이전 버전 `0.9.0` = commit `4d3ff87`(임시 `git worktree`), 후보 `1.0.0-rc.2` = commit `50c79cc`. 이 브랜치의 어떤 commit도 6개 suite가 모두 통과하지 않으므로(기준 `6966b01`부터 contract 6건·recommendation 4건 실패) 두 번들 모두 `UNVERIFIED_STAGING`이며 `--allow-unverified`로 설치했습니다.

| 확인 | 결과 |
| --- | --- |
| gate | summary 없이 `build` → 거부. 실패 summary(다른 commit, 수정된 worktree, contract FAIL, 나머지 suite 미실행)로 `build` → 이유 8가지와 함께 거부 |
| checksum 거부 | `images/api.tar` 1바이트 변경 → `install` 거부, 볼륨 생성 없음. agent wheel 1바이트 변경 → `verify` 거부. 업데이트 중 `images/web.tar` 변경 → 거부, 실행 중인 0.9.0 유지(ready 200), 백업도 만들지 않음 |
| 깨끗한 설치 | 이미지 저장소에서 지운 뒤 번들 tar로 설치 19.6초. ready 200, 실행 중 image id = manifest, api가 배포하는 agent 파일 36/36 = 번들 |
| 업데이트 0.9.0 → rc.2 | 0.9.0에서 CPU 작업 2건 실행 → `install --backup-dir` 20.8초. 업데이트 뒤 결과·로그 API 응답 sha256 동일, DB 28개 테이블 217행의 행 수·내용 지문이 업데이트 전 백업과 차이 0 |
| 롤백 | rc.2에서 작업 1건 더 실행 → `rollback` 16.5초. api 이미지 0.9.0, DB가 백업과 차이 0, 결과·로그 동일, 업데이트 뒤 작업은 404 |
| 업데이트 실패 → 롤백 | 버리는 commit에 실패하는 migration `0013_rc_failure_probe`를 넣은 번들: api unhealthy로 `install` 실패(12.3초, rollback 명령 출력). DB는 `0012`에 그대로(트랜잭션 DDL, probe 테이블 없음). `rollback` 16.9초 뒤 DB·결과·대체 `run_artifacts` 파일 모두 일치 |
| 재현성 | 같은 commit을 캐시 사용/`--no-cache`로 두 번 빌드: 53개 파일 중 agent wheel 전부와 설정·스크립트 등 50개가 바이트 단위로 같음. web/api image id와 이미지 tar는 다름 |

`1.0.0-rc.1`(commit `6248474`)에서도 같은 흐름을 통과했고, 그때 같은 agent 소스의 wheel이 버전마다 달라 `backend/Dockerfile`에 `ARG SOURCE_DATE_EPOCH`를 추가했습니다.

## 6. 알려진 한계

- 번들은 서명하지 않습니다. checksum은 손상·교체를 감지하지만 출처를 증명하지 않습니다.
- web/api 이미지는 비트 단위로 재현되지 않습니다. 번들이 싣고 있는 image id로 고정·검증합니다.
- 두 버전이 같은 alembic head(`0012_credential_renewal`)여서 실제 스키마 변경이 있는 업데이트는 실패 probe 외에는 검증하지 않았습니다. 새 migration이 들어오면 이 절차를 다시 실행합니다.
- 무중단 업데이트, 외부 production 배포, Linux/Windows 호스트 설치, NVIDIA 장비에서의 번들 설치는 검증하지 않았습니다.
