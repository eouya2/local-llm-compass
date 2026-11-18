# 운영·장애 대응 가이드 (INF-06)

로컬 단일 사용자 스택(`compose.yml`: web(nginx) · api · db)과 호스트 agent를 운영하는 사람을 위한 문서입니다. 아래 runbook은 모두 2026-11-16 Apple M5 Max(macOS 27.2, Docker 29.8.1, Compose 5.1.2)에서 실제로 재현했습니다. 원시 결과는 [OPERATIONS_RUNBOOK_M5.json](evidence/inf/OPERATIONS_RUNBOOK_M5.json)에 있습니다(코드 commit `6248474`, compose 프로젝트 `fd-ops-release`, CPU llama.cpp b12110 · qwen3-0-6b Q8_0). 시간은 한 번 잰 값이며 평균이 아닙니다.

예시 명령의 `-p`·`--env-file`은 설치에 맞게 바꿉니다. 소스 checkout에서는 `-f compose.yml`, 릴리스 번들에서는 번들의 `compose.yml`을 씁니다([RELEASE.ko.md](RELEASE.ko.md)).

```bash
P=local-llm-compass; ENV=.env            # 예: 프로젝트 이름과 .env 경로
dc() { docker compose -p "$P" -f compose.yml --env-file "$ENV" "$@"; }
```

## 1. 무엇을 보관하고 무엇을 다시 만드는가

| 위치 | 내용 | 분류 | 백업 |
| --- | --- | --- | --- |
| `postgres_data` 볼륨 | 호스트·진단·추천·계획·동의·작업·결과·로그·감사 기록 | 사용자 데이터 | `scripts/backup.py`가 `pg_dump`로 보관 |
| `run_artifacts` 등 그 밖의 compose 볼륨 | 학습 adapter 같은 사용자 artifact(있을 때) | 사용자 데이터 | 같은 백업에 tar와 파일별 sha256으로 보관 |
| `.env` | `DB_PASSWORD`, `LOCAL_OWNER_TOKEN`, `CATALOG_DATA_KEY` | 비밀값 | 백업에 넣지 않음. 따로 보관. **`CATALOG_DATA_KEY`가 바뀌면 저장된 보고서를 읽을 수 없음** |
| agent `--job-workspace`/`cache/` | checksum으로 검증한 런타임·모델 파일 | 재생성 가능 | 하지 않음. 지우면 다음 작업에서 다시 받아 다시 검증 |
| agent `--job-workspace`/`jobs/` | 작업별 임시 디렉터리 | 재생성 가능 | 하지 않음 |
| 이미지 | web/api/db | 재생성 가능 | 릴리스 번들 또는 소스에서 다시 빌드 |

`LOCAL_OWNER_TOKEN`은 DB에 저장되지 않으므로(owner id는 고정 `local-owner`) 새 값으로 바꿔도 복구한 데이터에 접근할 수 있습니다. `DB_PASSWORD`는 새 볼륨을 만들 때 정해지며 복구와 무관합니다.

## 2. 상태 확인과 로그

- `GET /health`: api 프로세스 생존(liveness). DB와 무관하게 200.
- `GET /health/ready`: DB 연결까지 확인(readiness). DB가 없으면 `503 {"status":"not_ready"}`.
- `dc ps`: 컨테이너 health. api healthcheck가 `/health/ready`를 씁니다.
- 용량: `docker system df`, `df -h <workspace>`, `du -sh <workspace>/cache`. agent는 다운로드 전에 `모델 크기 + max(1 GiB, 10%)`의 여유 공간을 요구합니다.

### Request ID 추적 (web → api → 감사·작업 이벤트)

1. nginx는 요청마다 `$request_id`(32자리 hex)를 만들어 `X-Request-ID`로 api에 넘기고 접근 로그 끝에 `rid=<id>`로 남깁니다.
2. api는 그 값을 UUID 형식으로 받아 쓰고(형식이 아니면 새로 만듦) 응답 헤더 `X-Request-ID`, 오류 본문 `request_id`, 접근 로그 한 줄(JSON)과 `audit_events.request_id`에 같은 값을 남깁니다.
3. 작업은 `audit_events`(`job.created`, `job.claimed`, `job.stop_confirmed` …)의 `resource_id`로, 진행 상황은 `job_events`의 `job_id`로 이어집니다. agent의 요청도 각자 request ID를 받고 경로에 job id가 들어갑니다.

```bash
dc logs web | grep 'rid=8841987fe9f77b503d45ac4e0c81b400'
dc logs api | grep '8841987f-e9f7-7b50-3d45-ac4e0c81b400'
dc exec -T db psql -U compass -d compass -c "SELECT action, resource_id FROM audit_events WHERE request_id='8841987f-e9f7-7b50-3d45-ac4e0c81b400'"
dc exec -T db psql -U compass -d compass -c "SELECT sequence, status, progress FROM job_events WHERE job_id='<job_id>' ORDER BY sequence"
```

실측: `POST /api/v1/jobs`의 nginx `rid=8841987f…`, api 로그 `request_id 8841987f-e9f7-…`, `audit_events`의 `job.created`가 모두 같은 값이었고, 그 job의 `job_events` 5건(running 0→20→40→50, succeeded)과 agent claim 요청(nginx·api·`job.claimed`가 같은 ID)까지 이어졌습니다.

### 로그에 남기지 않는 것

- nginx 접근 로그: query string, `Authorization`, 쿠키 없음(`$uri`만 기록).
- api 접근 로그(`compass.access`, uvicorn 접근 로그는 끔): query string 없음. 경로의 `lc_runner_`/`lc_enroll_`/`lc_install_` 자격 증명, `hf_` 토큰, `Bearer` 값, `/Users/<이름>`·`/home/<이름>`·`C:\Users\<이름>`을 가립니다.
- 작업 로그: 서버가 runner·등록 자격 증명을 `[REDACTED]`로 바꿔 저장합니다. agent 요약 줄은 경로를 담지 않습니다.
- 실측: 실행 전체의 web/api/db 로그 481줄과 작업 로그에서 owner 토큰, DB 비밀번호, 데이터 키, 등록 secret, `lc_*` 자격 증명, `/Users/` 경로가 0건이었습니다. nginx 오류 로그의 `[warn]` 한 줄(요청 본문 임시 파일 경고)에는 요청 줄이 그대로 들어가 `?response=receipt`가 보였습니다. API는 자격 증명을 query string으로 받지 않으므로(설치 스크립트는 query가 있으면 거부) 비밀값은 나오지 않습니다.

## 3. Runbook

### 3.1 DB 중단

- 증상: 화면·API가 `503 {"code":"UNAVAILABLE","message":"Backend database is unavailable"}`, `/health/ready`가 503, api 로그에 5초마다 고정 문구 `Lease expiry sweep failed; retrying on next interval`(연결 문자열·DB 진단은 남기지 않음).
- 확인: `dc ps db`, `dc logs --tail 50 db`, `df -h`(DB 볼륨 디스크 부족 여부).
- 조치: `dc start db`(또는 `dc up -d --wait db`). api는 다시 시작할 필요가 없습니다.
- 확인: `curl -s http://127.0.0.1:$WEB_PORT/health/ready` → `{"status":"ready"}`.
- agent: connect 모드 agent는 장애 중 첫 503 heartbeat에서 종료합니다. DB 복구 뒤 3.2의 방법으로 다시 연결합니다.
- 실측: `stop db` 2초 뒤 `/health` 200, `/health/ready` 503, `/api/v1/hosts` 503(모두 `X-Request-ID` 포함). `start db` 0.7초 뒤 ready 200, 전체 장애 34.9초. agent는 05:31:19Z에 `connection_failed (503)`로 종료했습니다.

### 3.2 agent offline

- 증상: 호스트 `connection`이 `offline`, 작업이 `queued`에 머묾. 마지막 heartbeat에서 `offline_after_seconds`(기본 60초)가 지나면 offline입니다.
- 확인: `GET /api/v1/hosts/{host_id}`, agent 터미널의 마지막 `agent-connection-v1` 줄(`reason`, `http_status`).
- 조치: agent 프로세스를 다시 실행합니다. connect 모드의 등록 secret은 일회용이므로 `POST /api/v1/hosts/{host_id}/runners`(웹의 "이 PC 연결")로 새 secret을 받아 **같은 `--job-workspace`**로 실행하면 캐시를 다시 받지 않습니다.
- 실측: SIGTERM 후 agent가 `closed (interrupted)`를 남기고 종료, 호스트는 55.9초 뒤 offline(마지막 heartbeat 기준 60초). 새 runner로 다시 연결하자 즉시 online. DB 장애로 종료된 경우도 마지막 heartbeat 60초 뒤 offline이었습니다.

### 3.3 디스크 부족 (agent workspace)

- 증상: 작업이 `failed`, 실패 코드 `INSUFFICIENT_WORKSPACE`(작업 디렉터리 볼륨 부족) 또는 `ARTIFACT_INSUFFICIENT_STORAGE`(캐시 볼륨 부족). 다운로드·복사 전에 거부하므로 부분 파일이 남지 않습니다.
- 확인: `df -h <workspace> <workspace>/jobs <workspace>/cache`. 필요 공간은 `모델 크기 + max(1 GiB, 10%)`입니다.
- 조치: 공간을 확보합니다. 지워도 되는 것은 `jobs/`의 끝난 작업 디렉터리와 `cache/`의 쓰지 않는 항목(다시 받을 수 있음)입니다. 사용자 데이터는 서버 DB·볼륨에 있으므로 workspace 정리로 잃지 않습니다.
- 실측(안전한 재현): `hdiutil create -size 64m -fs APFS`로 만든 이미지를 `<workspace>/jobs`에 붙이고(캐시는 원래 디스크) 작업을 실행 → 13.9초 만에 `INSUFFICIENT_WORKSPACE`, 64 MiB 볼륨에는 아무것도 쓰지 않음. `hdiutil detach` 후 같은 작업이 26.3초 만에 성공. 이미지는 지웠습니다.

### 3.4 artifact(모델 캐시) 손상

- 증상: 작업이 `failed`, 실패 코드 `ARTIFACT_VERIFICATION_FAILED`. agent는 캐시 파일을 매번 크기와 sha256으로 다시 확인하고 맞지 않으면 실행하지 않습니다.
- 조치: 손상된 항목만 지웁니다: `rm -rf <workspace>/cache/<key>`(작업 로그나 캐시 디렉터리의 크기로 찾음). 다음 작업이 다시 받아 검증합니다.
- 실측: 캐시된 `model.gguf`(804,753,632바이트)의 400,000,000번째 바이트를 뒤집자(크기 그대로) 다음 작업이 14.3초 만에 `ARTIFACT_VERIFICATION_FAILED`. 해당 캐시 항목을 지우고 다시 실행하자 767 MiB를 다시 받아 47.3초 만에 성공, 다시 받은 파일 sha256 `361cc681…dc9e1d`.

### 3.5 백업과 복구

```bash
# 백업: db가 실행 중이어야 함. api(유일한 쓰기 주체)를 잠시 멈추고 dump한 뒤 다시 시작
python3 scripts/backup.py --project "$P" --compose-file compose.yml --env-file "$ENV" --output-dir backups

# 새 프로젝트(빈 볼륨)에 복구: checksum 확인 → alembic 호환 확인 → 비어 있는지 확인 → pg_restore
#   → 행 수·내용 지문·볼륨 파일 checksum 확인 → 전체 시작
python3 scripts/restore.py --backup backups/<project>-<UTC 시각> --project "$P-restore" --env-file restore.env
```

- 백업 디렉터리(0700, 파일 0600): `postgres.dump`(pg_dump custom), `volumes/<name>.tar`, `manifest.json`(파일별 sha256·크기, alembic revision, 테이블별 행 수와 내용 sha256, 볼륨 안 파일별 sha256, 이미지 id·버전 label, 소스 commit).
- `restore.py`는 손상된 백업, 대상 코드가 모르는 alembic revision(더 새로운 DB를 옛 코드에), 비어 있지 않은 대상(DB 테이블, 실행 중인 api, 내용 있는 볼륨)을 거부합니다. 기존 데이터를 바꾸려면 `--force`를 명시합니다(DB를 지우고 다시 만들고 볼륨을 비움).
- 복구 대상 `.env`: 새 `DB_PASSWORD`·`WEB_PORT`는 괜찮고 `CATALOG_DATA_KEY`는 원본과 같아야 합니다.
- 백업 중 api가 멈추므로 connect 모드 agent는 502를 받고 종료합니다. 실행 중인 작업이 없을 때 백업하고 끝난 뒤 agent를 다시 연결합니다.
- 실측: 작업 5건이 있는 프로젝트 백업 3.1초(28개 테이블 629행, dump 1,581,628바이트, 대체용 `run_artifacts` 볼륨 2파일). 한 바이트 바꾼 복사본은 `postgres.dump: checksum mismatch`로 거부되고 대상 볼륨도 만들지 않았습니다. 새 프로젝트 복구 37.4초(alembic `0012_credential_renewal`, 행 수·내용·볼륨 파일 모두 일치). 같은 대상에 다시 복구하면 `target is not empty (...); pass --force`로 거부. 원본과 복구본의 `/jobs/{id}/result`·`/logs` 응답 5건이 바이트 단위로 같았습니다. `run_artifacts`는 이 브랜치에 아직 없어 compose label을 붙인 대체 볼륨으로 검증했습니다.

## 4. 깨끗한 환경에서 다시 실행하기

3.5의 복구가 깨끗한 환경 재실행입니다: 새 compose 프로젝트 이름과 새 `.env`(같은 `CATALOG_DATA_KEY`)로 `restore.py`를 실행하면 빈 볼륨에 db만 띄워 복구하고 검증한 뒤 전체를 시작합니다. 릴리스 번들의 깨끗한 설치·업데이트·롤백은 [RELEASE.ko.md](RELEASE.ko.md)를 따릅니다.

## 5. 한계

- 온라인 백업은 지원하지 않습니다(api가 잠시 멈춤). 24시간 운영 SLO, 다중 사용자, 원격 백업 저장소는 범위 밖입니다.
- 서비스로 설치한 agent(`service` 모드)의 장애 중 동작은 재현하지 않았습니다. 위 agent 결과는 connect 모드입니다.
- 캐시 볼륨 전체가 부족한 경우(`ARTIFACT_INSUFFICIENT_STORAGE`)는 재현하지 않았습니다.
- 테이블 내용 지문은 행을 텍스트로 정렬해 해시하므로 같은 PostgreSQL 메이저 버전(17) 사이에서만 비교합니다.
