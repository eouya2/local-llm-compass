# 로컬 하드웨어 감지·agent 연결·설치 계획·개발용 CPU 실행기

`detect`는 **Fastfetch JSON + 메모리/저장 공간/GPU/runtime probe → HW-01 v0.2.0 JSON 파일**을 만듭니다. `doctor`는 로컬 준비 상태를 점검하고 `connect`는 BE 계약의 enrollment/heartbeat 클라이언트이며 연결 중 서버가 요청한 진단을 실행해 보고서를 업로드합니다. `--job-workspace`를 지정하면 서버가 배정한 CPU 추론 작업(lease)을 agent 자체 검사 후 실행하고 결과를 보고합니다. `plan`은 고정 계약과 카탈로그 metadata로 **설치하지 않는 HW-03 로컬 계획**을 생성하고, `preflight`는 이미 확보한 파일과 로컬 작업 디스크를 읽기 전용으로 검사합니다. 별도 `llm-compass-runner`는 명시적 개발용 승인에 한해 로컬 CPU 추론을 실행합니다.

## 실행

Python 3.9 이상이 필요하며 `psutil==7.2.2`는 agent와 함께 설치됩니다. PATH의 Fastfetch(실제 검증 버전 **2.61.0**)가 있으면 GPU 목록까지 수집하고, 없으면 OS·CPU·RAM·저장 공간(용량·SSD/HDD)만 수집하여 CPU 실행 경로를 유지합니다. 감지기가 도구·드라이버를 자동 설치하거나 관리자 권한을 요청하지 않습니다. 다른 Fastfetch 버전의 출력은 필드 검사를 거쳐 처리하지만 장비별 지원이 검증된 것으로 간주하지 않습니다.

저장소 루트에서 macOS/Linux:

```sh
python3 -m venv agent/.venv
agent/.venv/bin/python -m pip install -e ./agent
mkdir -p artifacts/hardware
agent/.venv/bin/llm-compass-agent detect --output artifacts/hardware/report.json
```

Windows PowerShell:

```powershell
py -m venv agent/.venv
agent/.venv/Scripts/python -m pip install -e ./agent
New-Item -ItemType Directory -Force artifacts/hardware
agent/.venv/Scripts/llm-compass-agent detect --output artifacts/hardware/report.json
```

기존 `memory` extra는 호환을 위해 남겨 두었고 같은 psutil을 가리킵니다. NVIDIA는 드라이버와 함께 설치되는 `nvidia-smi`(PATH, WSL2는 `/usr/lib/wsl/lib/nvidia-smi`)로 조회하며, `nvidia-smi`가 없을 때만 운영자가 선택 설치한 `nvidia-ml-py==13.615.71`(`pip install -e './agent[nvidia]'`)의 NVML로 대체합니다. AMD SMI는 해당 OS/장치에 맞는 설치를 사용합니다. Apple Metal은 OS API입니다. 라이브러리 부재·API 미지원은 unknown으로 남기며 감지기가 설치를 수행하지 않습니다.

`python -m compass_agent detect ...`로도 실행할 수 있습니다. `--inventory-only`는 보강 probe 없이 기존 Fastfetch 수집만 수행합니다. `--fastfetch`로 설치된 실행 파일을 지정하고 `--timeout 10`으로 **각 하위 프로세스**의 제한 시간을 정합니다. 전체 제한 시간이 아니므로 최악 대기 시간은 해당 환경에서 실행하는 probe 수에 비례합니다. 기존 파일은 덮어쓰지 않으며 의도적으로 교체할 때만 `--force`를 사용합니다. 출력 디렉터리는 먼저 만들어야 합니다.

| 종료 코드 | 의미 |
| --- | --- |
| `0` | JSON 저장 및 수집/파싱 완료. 일부 필드의 `unknown`은 정상적인 미수집 상태일 수 있음 |
| `1` | 파일 존재·출력 디렉터리·쓰기 실패. 기존 파일은 유지 |
| `2` | 명령 부재·timeout·파싱 실패·모듈 누락 등 수집 오류. 쓸 수 있는 경로라면 오류를 담은 JSON도 저장; 잘못된 CLI 인자도 `2` |

소비자는 종료 코드 외에 각 fact의 `status`·`reason`, `errors[]`, `gpu_inventory.status`를 읽어야 합니다. 0은 모든 GPU 기능 검증이나 모델 실행 성공을 뜻하지 않습니다.

출력 파일 존재 여부를 확인하는 사전 검사도 파일 저장과 같은 오류 경계 안에서 처리합니다. 파일명 길이 초과나 디렉터리 접근 거부는 종료 코드 `1`과 일반적인 저장 실패 메시지로 반환하며, 예외의 원본 경로나 traceback은 출력하지 않습니다.

## 초기 준비 점검과 UI 계약

```sh
agent/.venv/bin/llm-compass-agent doctor
agent/.venv/bin/llm-compass-agent doctor --output artifacts/hardware/readiness.json
```

위 명령은 개발자 설치 후 사용하는 CLI입니다. 사용자용 Python/Fastfetch/psutil 포함 설치 패키지는 INF-08의 별도 산출물이며 아직 제공하지 않습니다. 도구를 자동 설치하거나 하드웨어 inventory/서버 연결을 수행하지 않습니다. Fastfetch는 제한된 버전 조회, psutil은 격리 Python에서 import/버전 확인만 합니다. GPU probe의 설치·driver 사용 가능성은 `doctor`에서 추정하지 않고 실제 `detect`의 fact/error로 판단합니다.

[로컬 메시지 스키마](../contracts/agent-onboarding.schema.json)는 HW-01/BE wire 계약과 별개입니다. FE/desktop wrapper는 먼저 이 로컬 상태를 표시하고, 실제 HTTP 전송 필드를 임의로 추가하지 않습니다.

| `doctor` 필드 | 의미 |
| --- | --- |
| `schema_version` | `agent-readiness-v1` |
| `agent_version`, `checked_at` | agent 버전과 이 로컬 점검 시각 |
| `checks[]` | `id`, `required`, `status`, `version`, 정제된 `reason` |
| check `status` | `version_match`, `version_mismatch`, `missing`, `failed` |
| `readiness=ready` | Fastfetch 2.61.0·psutil 7.2.2 조회 일치. inventory/서버/GPU 검증은 아님 |
| `readiness=needs_attention` | 버전 불일치 또는 Fastfetch 부재/실패. OS·CPU·RAM·저장 공간(매체 포함)은 수집되지만 GPU 목록은 unknown |
| `readiness=blocked` | 필수 psutil 부재/조회 실패. 가용 RAM을 알 수 없어 메모리 예산을 계산할 수 없음 |
| `connection`, `execution_authorized` | 항상 `not_checked`, `false` |

psutil은 가용 RAM 관측에 필요한 필수 항목(`required=true`), Fastfetch는 GPU inventory를 더하는 항목(`required=false`)입니다. 모든 vendor 도구를 설치해야 `ready`가 되는 구조가 아닙니다. 원본 경로·stderr·예외 문자열은 출력하지 않습니다. stdout JSON 또는 `--output` 원자적 파일 저장을 사용하며, 기존 파일은 `--force` 없이 보존합니다. exit 0은 ready/needs_attention, 2는 blocked, 1은 파일/점검 입출력 실패입니다. UI는 exit 0만으로 모든 준비가 끝났다고 판단하지 않고 `readiness`와 각 check를 표시해야 합니다.

## 인증된 foreground 연결

소비 기준은 [BE-05 b2372d4의 인계](https://github.com/eouya2/local-llm-compass/blob/b2372d4b85f9161e87c18a2825d30e2906253d37/backend/INTEGRATION_BASELINE.md)(제품 94f9523)이며, 진단 API는 BE 스택 `feature/9-job-control` `62fbebd`의 `backend/contract.py`·`capabilities.py`를 따릅니다. 먼저 서버의 사용자 소유 host/agent runner 등록과 일회용 secret 발급이 필요합니다. **제품 사용자 인증은 아직 501이므로 이 클라이언트만으로 사용자 흐름이 완성되지 않습니다.** 임의 토큰·test Principal로 제품 흐름을 우회하지 않습니다.

```sh
agent/.venv/bin/llm-compass-agent connect \
  --server-url "$COMPASS_API_ORIGIN" \
  --host-id "$HOST_ID" --runner-id "$RUNNER_ID" \
  --heartbeat-interval "$HEARTBEAT_SECONDS"
```

이름 있는 환경 변수는 배포자가 제공할 값이며 예시 서버를 운영 서버로 사용하지 않습니다. enrollment secret은 터미널에서 숨김 입력하고 GUI가 실행할 때는 `--enrollment-secret-stdin`으로 한 줄을 전달합니다. secret/token을 인자·로그·댓글에 넣지 않습니다. `connect`는 메모리에만 보관하며 종료/실패 시 참조를 제거합니다. 명시적으로 설치한 `service`만 사용자 전용 0600 credential 파일을 저장합니다.

- origin-only HTTPS와 기본 인증서 검증을 사용합니다. userinfo/query/fragment/추가 URL 경로, redirect, 환경 proxy/netrc는 사용하지 않습니다. 개발용 `--allow-insecure-loopback`만 명시적 HTTP `127.0.0.1`/`::1`을 허용하며 일반 호스트나 `localhost`는 허용하지 않습니다.
- POST `/api/v1/runners/{runner_id}/enrollment`에 secret을 한 번 전달하고 Credential의 형식/만료를 검증합니다. 이후 heartbeat에 Bearer·새 Idempotency-Key·X-Request-ID를 보냅니다. host/runner/kind가 정확히 같은 `active` 응답과 유효한 `credential_expires_at`을 확인한 뒤 만료를 갱신하고 로컬 `connected` 이벤트를 보냅니다. API와 agent는 이 계약을 함께 적용해야 합니다.
- heartbeat 간격은 필수 인자입니다. 미확정 서버 TTL·offline 정책을 기본값으로 고정하지 않습니다. 전경 `connect`는 네트워크 실패/폐기/만료 시 종료하고 자동 재시도·secret 재사용을 하지 않습니다. 자동 재연결은 아래 `service`만 하며, 어느 쪽도 enrollment를 다시 하지 않습니다.
- `--once`는 enrollment와 heartbeat 한 번만 검사한 뒤 credential을 잊고 종료합니다. 일회용 secret을 소비하므로 장기 연결용 정보로 재사용할 수 없습니다.
- Ctrl+C/SIGTERM으로 로컬 연결을 끝냅니다. 로컬 종료/네트워크 단절을 서버 offline·stop ACK·실제 작업 중지로 기록하지 않습니다.
- 응답은 64 KiB·JSON 깊이 16으로 제한하고 duplicate key/비유한 수/잘못된 UTF-8/스키마·대상 충돌을 거부합니다. `--timeout`은 소켓 연결·응답 header/body의 deadline에 적용합니다. **OS DNS resolution 자체는 중단할 수 없으며**, 늦게 반환되면 credential을 보내기 전에 timeout으로 거부합니다.

stdout은 한 줄씩 `agent-connection-v1` JSON입니다. `state`는 `connecting`, `connected`, `reconnecting`(service만), `connection_failed`, `closed`; `reason`과 `http_status`가 원인을 설명합니다. `501/not_implemented`는 서버 미구현, `401/auth_required`는 인증 필요, `403/forbidden`은 권한 거부, `credential_expired`는 만료, `timeout`/`transport_disconnected`는 통신 실패입니다. 이 값들은 새 BE runner enum이 아닙니다. `server_offline_confirmed=false`, `execution_authorized=false`를 항상 유지합니다. 정상 검사/사용자 stop은 exit 0, 입력·연결 실패 2, Ctrl+C 130, 연결 중 SIGTERM 143입니다.

설치된 `service --config <private-file>`은 heartbeat로 연장된 credential을 유지하며 저장 만료가 남은 TTL의 절반 이내면 0600 파일을 원자 교체합니다. enrollment secret은 저장하지 않습니다. offline 상태로 만료되거나 폐기된 토큰을 되살리지는 않습니다. 기존 설치 갱신 전에는 자기 서비스를 중지해야 합니다. 설치기는 manager 상태/PID가 불명확하면 보존·거부하고, 중지 확인 후 같은 버전의 wheel도 새 코드로 재설치합니다. [설치·운영 계약](../backend/RUNNER_LIFECYCLE.md)을 참고합니다.

**자동 재연결(service).** heartbeat·진단 조회·claim이 일시적 실패(timeout, 연결 끊김, 5xx — API가 멈춘 동안 web proxy가 주는 502/503/504 포함)로 끝나면 서비스를 끝내지 않고 같은 credential로 1, 2, 4 … 최대 60초 간격(지수 backoff, 성공하면 처음부터)으로 heartbeat를 다시 시도합니다. 일시적 실패는 credential을 지우지 않으며, 기다리는 시간은 저장된 credential 만료를 넘지 않습니다. 그 사이 실행 중인 작업은 계속 실행되고 자기 lease를 따로 갱신합니다. 401, 만료(`credential_expired`), 폐기(`runner_revoked`)·비활성 응답과 403/404 같은 다른 거부, redirect·TLS 오류는 재시도하지 않고 서비스를 종료합니다(exit 2). 이때는 소유자가 web에서 다시 연결(새 설치 명령·코드)해야 하며 agent가 스스로 다시 등록하지 않습니다. stdout `agent-connection-v1`에 `reconnecting`(reason=실패 code, http_status)과 성공 시 `connected`(reason=`reconnected`)가 남습니다. 서버 `connection == "online"`만 연결 성공의 근거입니다.

`connect`는 host 생성, 사용자 로그인, 진단·작업 생성을 하지 않습니다. 보고서는 사용자가 서버에 만든 진단 요청에 대해서만 전송합니다. 진단·전송 동의 UX는 진단을 만드는 web 쪽 책임이며 후속 GUI가 이를 생략하면 안 됩니다. 작업 실행은 `--job-workspace`를 지정한 경우에만 하며 아래 D5 절을 따릅니다.

### 서버 요청 진단 (D3)

연결 중 heartbeat가 `active`로 확인될 때마다 같은 주기로 진단 요청을 조회합니다. 진단은 사용자가 `POST /api/v1/hosts/{host_id}/diagnostics`로 만들며 agent가 스스로 만들지 않습니다.

1. `GET /api/v1/hosts/{host_id}/diagnostics?status=queued&limit=100[&after_id=…]`(agent Bearer, 200). 서버가 `queued`만 돌려주며, ID 순 페이지를 최대 100쪽 읽습니다. 그래도 `queued`가 아닌 항목은 실행하지 않습니다. 필드 집합·host_id·상태 enum이 다르거나 ID가 중복되면 거부합니다.
2. `POST …/diagnostics/{diagnostic_id}/events` `{"status":"running","error_code":null}` → 200.
3. `detect`와 같은 전체 모드 감지기(Fastfetch + 선택형 probe)를 한 번 실행합니다. 설치·다운로드·모델 실행은 하지 않습니다.
4. `POST /api/v1/hosts/{host_id}/capabilities?response=receipt` `{"diagnostic_id", "report"}` → 201 `{"diagnostic_id", "report_id", "host_id", "received_at"}`. 서버가 보고서 저장과 `succeeded` 전환을 한 transaction으로 처리하므로 완료 이벤트는 없습니다(계약의 이벤트는 `running`/`failed`뿐). 접수 응답만 받으므로 보고서 본문이 되돌아오지 않습니다.

모든 POST에 새 Idempotency-Key·X-Request-ID를 붙이고 자동 재시도하지 않습니다. 요청 본문은 서버 한계인 1 MiB, 모든 응답은 64 KiB로 제한합니다. 추가 인자는 `--fastfetch`(기본 PATH의 `fastfetch`)와 `--detect-timeout`(subprocess별, 기본 10초)입니다.

| 상황 | 서버에 보내는 `failed` error_code | 세션 |
| --- | --- | --- |
| 감지기 예외 | `DETECTOR_FAILED` | 유지 |
| 직렬화 불가·report_id 형식 오류 | `REPORT_INVALID` (업로드 안 함) | 유지 |
| 요청 본문 1 MiB 초과 | `REPORT_TOO_LARGE` (업로드 안 함) | 유지 |
| 업로드 400 (HW-01 schema/의미/version 거부) | `REPORT_REJECTED` | 유지 |
| 업로드 409 (terminal 진단, 600초 시간 창 밖, report_id 중복) | `REPORT_CONFLICT` | 유지 |
| 그 밖의 업로드 실패 (503, timeout, 비정상 응답) | `UPLOAD_FAILED` | 유지 |
| `running` 이벤트 거부 (예: 취소 후 409) | 없음, 감지기 미실행 | 유지 |
| 401 또는 credential 만료 | 보낼 수 없음 | heartbeat처럼 종료 |
| 목록 조회 실패 (비정상·과대 응답, 403/404/503, 통신 오류) | 해당 없음 | heartbeat처럼 종료 |

예외 원문·로컬 경로·서버 message는 서버 이벤트와 stdout 어디에도 넣지 않습니다. 한 세션에서 같은 진단은 한 번만 시도합니다. stdout에는 진단마다 `agent-diagnostic-v1` 줄이 추가되며 `state`는 `running`, `uploaded`, `failed`(실패 이벤트 수락), `failure_unreported`(실패 이벤트도 거부), `skipped`입니다. 서버의 진단 상태가 권위 값입니다.

한계: 이전 세션이 `running`으로 남긴 진단은 다시 집지 않습니다(BE timeout 스케줄러 미구현). 목록 API에 상태 필터가 없어 매 주기 해당 host의 진단 이력 전체를 읽습니다. 작업이 실행 중인 주기에는 진단을 건너뛰고 작업이 끝난 뒤 처리합니다.

### 서버 배정 CPU 추론 작업 (D5)

```sh
agent/.venv/bin/python -m pip install -e './agent[plan]'
mkdir -m 700 "$JOB_WORKSPACE"
agent/.venv/bin/llm-compass-agent connect \
  --server-url "$COMPASS_API_ORIGIN" --host-id "$HOST_ID" --runner-id "$RUNNER_ID" \
  --heartbeat-interval "$HEARTBEAT_SECONDS" \
  --job-workspace "$JOB_WORKSPACE" [--job-timeout 600] [--job-download-timeout 600] [--job-threads N]
```

`--job-workspace`는 이미 존재하는 사용자 소유 디렉터리여야 하며 지정하지 않으면 작업을 claim하지 않습니다(기존 진단 전용 동작). `cache/`에 검증된 runtime archive(GPU 추가 압축 파일 포함)·GGUF를 작업 간 재사용하고 `jobs/cpu-run-*` 또는 `jobs/gpu-run-*`에 작업별 private 실행 디렉터리를 만듭니다. `agent[plan]` 의존성이 없으면 `job_dependencies_missing`으로 enrollment 전에 종료합니다. `--once`에서는 작업을 claim하지 않습니다.

**터미널 사용 경로.** `모델 사용 시작 → 사용`에서 용도·우선순위·모델을 고른 뒤 첫 메시지를 입력합니다. 캐시나 이력만으로 모델을 선택하지 않습니다. `구동 확인`은 실시간 검색 없이 카탈로그에서 모델별 가벼운 설정을 제시하고, 동의 후 기본 예제에 한 번만 응답한 뒤 모델을 내립니다. `내 모델·이력`에서만 명시적으로 진행 중인 대화로 돌아오거나 같은 모델 revision·양자화로 새 대화/구동 확인을 준비합니다. 재시작은 새 추천·계획·동의를 요구하며 이전 승인이나 종료된 job을 되살리지 않습니다. 같은 모델의 이전 설정이 없으면 지원 설정을 다시 고르게 하고 다른 모델로 자동 대체하지 않습니다.

**진단 재사용.** 서버의 최신 소유 호스트 보고서 ID를 읽고 추천·사용 범위 API가 freshness를 판정합니다. 유효한 보고서는 앱을 다시 열어도 재사용하며, 없거나 만료되면 새 진단을 수행합니다. 장비·가용 메모리 변경은 메뉴의 `하드웨어 재진단`으로 즉시 반영할 수 있습니다. 오래된 추천은 설치 계획 생성 단계에서도 서버가 거부합니다.

**학습·도구 상태.** 화면 상단의 LoRA·QLoRA는 각각 `GET /hosts/{host_id}/workload-availability?report_id=...`의 읽기 전용 판정을 표시합니다. 현재 고정 데이터셋·장비·런타임·메모리에서 실측 지원 후보가 있는 학습만 선택할 수 있습니다. 진단 결과에서 미실측·관측 부족·메모리 부족을 구분합니다. 구동 관리 에이전트의 연결과 로컬 모델 응답은 파일/명령 도구 에이전트의 연결이 아닙니다. 현재 채팅은 로컬 파일 읽기·수정·셸 명령을 수행하지 않으며 이 범위를 대화 화면에도 표시합니다.

**오프라인 가이드북.** 메뉴 또는 F1로 별도 독서 화면을 열고 Esc로 닫습니다. 모델이나 입력 중 메시지를 끝내지 않습니다. `compass_agent.guidebook.load_guidebook()`은 wheel에 포함된 한국어 장을 읽습니다. 편집 원본은 `backend/guidebook.ko.json`이고 `scripts/sync-guidebook.py`가 backend·agent 패키지 리소스를 동기화합니다. 웹의 독립 가이드북 API도 같은 내용을 제공하며 모델·작업·동의를 생성하지 않습니다.

**캐시 관리.** 설치 앱은 `<agent-root>/jobs/cache`만, 직접 `connect --job-workspace`를 쓴 경우에는 그 workspace의 `cache`만 다운로드 캐시입니다. 설정·독립 Python/에이전트 venv·사용 이력·학습 어댑터는 삭제 대상이 아닙니다. `cache_manager.inspect_cache(root)`는 이름·버전·모델/런타임 종류·논리 바이트·부분 다운로드와 `busy`를 반환하고, `delete_cache(root, entry_ids)`는 사용자 확인 뒤 명시적으로 선택한 항목만 삭제합니다(`['*']`는 현재 전체 항목). 화면은 실제 제거 파일의 논리 크기를 표시하며 hard link나 열린 파일이 있으면 그만큼 디스크가 즉시 반환된다고 보장하지 않습니다.

모든 다운로드와 `LocalExecutor`의 작업 시작부터 프로세스 정리까지 `cache_in_use(root)` 공유 잠금을 유지합니다. 삭제는 같은 `.activity.lock`에 배타적 비차단 잠금을 요구하므로 실행/대화/학습 중에는 `cache_busy`입니다. 프로세스 정리가 불확실하면 worker는 보호 scope를 보존합니다. 잠금 파일·안전 검증 밖 파일·symlink를 재귀 삭제하지 않으며, 과거 provenance가 없는 캐시는 미확인 항목으로 표시하고 캐시 hit 자체를 무효화하지 않습니다.

**주기와 스레드.** heartbeat가 `active`이고 실행 중인 작업이 없을 때만 주기마다 최대 한 번 `POST /api/v1/runners/{runner_id}/jobs/claim` `{}`을 보냅니다. 작업은 별도 worker 스레드에서 실행되어 heartbeat는 원래 주기를 유지하고, lease 갱신 스레드는 `min(heartbeat 주기, 남은 lease/2)`마다 `POST /api/v1/jobs/{job_id}/lease` `{"lease_id"}`를 보내 `expires_at` 전에 갱신합니다. claim 응답이 비정상이거나 실패하면 진단 목록 실패처럼 세션을 끝냅니다.

**실행 전 agent 검사(서버 권한만으로 실행하지 않음).** 다음 중 하나라도 어긋나면 다운로드·실행 없이 `running`(progress 0) 이벤트 뒤 고정 code의 `failed` 결과를 보냅니다(queued→failed 전이가 없기 때문).

| 검사 | failure_code |
| --- | --- |
| `job.configuration.workload == "inference"` | `JOB_WORKLOAD_UNSUPPORTED` |
| `job.configuration.backend == "llama.cpp"` | `JOB_BACKEND_UNSUPPORTED` |
| 이 장비의 HW-01 os/architecture에 맞는 패키지 내 runtime profile(CPU·GPU)이 하나 이상 존재 | `RUNTIME_PLATFORM_UNSUPPORTED` |
| `lease.runtime.profile_id`가 이 플랫폼의 profile이고, `lease.runtime`이 그 profile에서 만든 v2 값과 **정확히** 같음(`license`=profile `license.spdx_id`, `accelerator`·`extra_artifacts` 포함, true≠1 구분) | `RUNTIME_PROFILE_MISMATCH` |
| `lease.model`: `format=gguf`, `gated=false`, SHA-256과 고정 revision. 단일 파일은 revision 고정 Hugging Face `resolve` URL·파일 checksum을 사용. 분할 GGUF는 `tree/<revision>` source와 정렬된 전체 `files`(최대 512개)를 사용하며 canonical manifest digest·크기 합·같은 접두사의 `-00001-of-000NN.gguf` 완전 집합을 검사. query·userinfo·fragment·dot 경로는 허용하지 않음. MLX는 같은 manifest 결합과 `config.json`·최상위 safetensors를 요구 | `MODEL_NOT_ALLOWED` |
| `model.size_bytes` ≤ 모델 전체 상한 256 GiB. runtime archive 상한 48 GiB와 별개이며 장비 메모리에 적합하다는 뜻이 아님 | `MODEL_TOO_LARGE` |
| `job.input`: prompt 1..4096자(NUL 없음), max_tokens 1..1024, dataset=null, 선택 `mode` ∈ `single`(기본)·`chat`, 선택 `idle_timeout_seconds` 60..3600(기본 600), 그 밖의 키 없음 | `JOB_INPUT_INVALID` |
| `configuration.context_length`: 256..32768, 256 배수, max_tokens보다 큼 | `JOB_CONTEXT_UNSUPPORTED` |
| 위 값으로 만든 실행 요청이 실행기 schema 검사를 통과 | `JOB_REQUEST_INVALID` |
| GPU profile이면 다운로드 전 agent 자체 재검사: 관측 vendor ∈ `accelerator.vendors`(Apple=Metal 장치, NVIDIA=`nvidia-smi`, AMD/Intel=`/sys/class/drm/card*/device/vendor`), 실행 환경 ∈ `execution_contexts`(보고서와 같은 규칙: WSL 커널 표식·컨테이너/VM 표식·OS 가상화 응답 macOS `kern.hv_vmm_present`/Linux `systemd-detect-virt`; unknown은 macOS/Apple만 native_host로 취급), `min_driver_version` 이상(점으로 나눈 정수 비교) | `GPU_UNAVAILABLE` |

runtime profile 표는 `contracts/runtime-profiles.json`의 바이트 동일 사본을 패키지(`plan_contracts/runtime-profiles.json`)에 넣어 사용하며 테스트가 동일성을 확인합니다. `backend_version`·`batch_size`·`quantization`은 실행 매개변수로 쓰지 않습니다(batch는 실행기가 context와 512 중 작은 값으로 고정).

**실행.** 검사한 lease를 실행기의 `agent-job-cpu-run-v1`(CPU profile) 또는 `agent-job-gpu-run-v1`(GPU profile) 요청(scope `server_job_lease`)으로 변환해 기존 경로를 그대로 사용합니다. `development-*-run-v1`의 `local_development_only`·개발 digest 승인 의미를 서버 작업에 붙이지 않기 위한 형제 요청 종류이며, schema·artifact 검사·timeout·출력 한도·정리 규칙은 동일합니다. manifest에는 `agent-job-cpu-execution-v1`/`agent-job-gpu-execution-v1`, `authorization=agent_checked_server_lease`, `server_consent_verified=false`가 기록됩니다. `llm-compass-runner`(개발 CLI)는 이 요청 종류를 `development_request_required`로 거부합니다.

**GPU 실행.** CPU는 이전과 같이 `--device none --gpu-layers 0 --no-op-offload`로 실행합니다. GPU 요청은 `--device <accelerator.device> --gpu-layers 999`(op offload 허용)로 실행하고, `extra_artifacts`(CUDA runtime 라이브러리)를 runtime archive와 같은 `runtime/`에 풀어(서로 덮어쓰면 `archive_path_collision`) Linux에서는 entrypoint 디렉터리와 추가 압축 파일의 라이브러리 디렉터리만 `LD_LIBRARY_PATH`로 줍니다. 추가 압축 파일의 모든 파일은 대상 os/architecture의 공유 라이브러리 헤더여야 합니다. 성공은 llama 로그에서 요청 device의 `using device <device> (`와 마지막 `offloaded N/N layers to GPU`(N>0)를 모두 확인한 경우만입니다. GPU 작업 안에서 CPU로 대체 실행하지 않습니다.

1. 0% `running` 이벤트 → 고정 runtime archive를 HTTPS로 받아 크기·SHA-256 확인 후 cache(`model_cache.acquire_runtime`, 모델과 같은 규칙) → 20% → GGUF 취득·검증 → 40% → 작업별 snapshot·추출 후 같은 archive의 `llama-server` 실행 → 50%. 템플릿이 있으면 전체 사용자 대화를 한 번에 렌더링하고, 없으면 raw completion endpoint를 사용합니다. system-only prefix를 거부하는 Qwen3.6도 템플릿을 교체하지 않습니다. 캐시에 완성본이 없는 artifact는 받기 전에 `<workspace>/cache` volume의 여유 공간이 `크기 + max(1 GiB, 10%)` 이상인지 확인합니다.
2. 실행 기본값: threads=가장 빠른 코어 계층의 물리 코어 수(macOS `hw.perflevel0`, 그 외 SMT를 뺀 물리 코어, 최대 256), seed=1, 실행 timeout 600초(`--job-timeout`, 최대 3600), 출력 로그 합계 1 MiB, artifact당 다운로드 기한 600초 또는 `크기 / 512 KiB/s` 중 긴 쪽(`--job-download-timeout`이 최솟값). 스레드를 코어 수 전부로 늘리면 오히려 느려집니다. M5 Max(6+12코어)에서 18스레드는 상위 6코어보다 Qwen3-0.6B 4.7배, 8B 1.8배 느렸습니다.

**학습(LoRA/QLoRA).** `lora`/`qlora` 작업은 고정 MLX 런타임의 학습 API를 사용합니다. `input: null`과 동의한 데이터셋 revision·파일별 SHA-256을 받아, 해당 작업의 유효한 lease로만 데이터를 내려받습니다. rank·학습 층 수·batch·반복 횟수·시퀀스 길이를 그대로 적용하고, 학습 전후 검증 손실·답변·키워드 적중·MLX 메모리·시간을 `training_metrics`로 저장합니다. adapter 두 파일은 각각 실제 SHA-256과 크기를 기록하고 PC의 private 작업 디렉터리에 남습니다. 취소·기한·출력 한도는 추론과 같은 `ProcessRunner`로 강제합니다. 예제는 8bit base의 LoRA와 4bit base의 QLoRA이며, 동일 사실을 반복한 **암기 확인용**입니다. CUDA·CPU 학습은 미검증이므로 리소스 부족으로 단정하지 않고 지원 후보에서 제외합니다.

**모델별 샘플링.** 대화 세션은 `Lease.model.generation_defaults`를 검증한 뒤 실행 요청에 포함합니다. 모델이 게시한 temperature·top_p·top_k·min_p·반복/등장 페널티를 적용하고, 세션 manifest와 `Chat sampling:` 로그에 실제 값과 출처만 남깁니다. llama.cpp의 반복 페널티는 `repeat_penalty`, MLX는 `repetition_penalty`로 전달합니다. 게시된 값이 없으면 출처가 표시된 프리셋을 사용하며 최적값으로 주장하지 않습니다. 단발 측정 작업은 여전히 greedy입니다.

**단발 GGUF 실행.** CPU·GPU 모두 작업별 loopback 서버·비공개 API key로 한 요청을 처리하고 정상 종료합니다. 실제 Jinja 템플릿을 사용하되 텍스트 출력 API에 필요 없는 tool-response parser 탐색은 `--skip-chat-parsing`으로 끕니다. thinking switch가 있는 템플릿은 `enable_thinking=false`를 전달하고, 해당 변수가 없는 `/no_think` 템플릿은 완전한 system+user 대화로 렌더링합니다. [b12110 순수 텍스트 parser 경로](https://github.com/ggml-org/llama.cpp/blob/cd959bae99ff4bed22bef2604f45241c09bbb8c8/common/chat.cpp#L1550-L1576), [CLI의 증분 system 렌더링](https://github.com/ggml-org/llama.cpp/blob/cd959bae99ff4bed22bef2604f45241c09bbb8c8/tools/completion/completion.cpp#L238-L270).

3. 종료 후 log 업로드: 요약 1건(profile, model@revision, context, max_tokens, threads, exit code, 소요 시간, 출력 bytes), GPU면 `GPU offload: device <dev>, N/M layers`, 성공한 실행의 `Performance:` 1건, stdout 앞부분 최대 2,000자 미리보기. 미리보기는 workspace·home·작업 경로를 `[local path]`로 바꾼 뒤 제어 문자와 chat 표식(맨 앞의 빈 `<think></think>`, 끝의 `[end of text]`)을 제거하고 자릅니다(output artifact checksum은 원본 stdout 기준). prompt·stderr·로컬 경로·토큰은 올리지 않습니다. 실패 시 `Job failed: CODE` error 항목이 추가됩니다.

   `Performance:` 줄은 서버 계약 변경 없이 처리량을 전달하는 고정 형식입니다(ResultUpload에는 수치 필드가 없음). 공백으로 구분한 `key=value`가 항상 이 순서이며, 로그에 없는 값은 `unknown`입니다. 속도는 llama.cpp 자체 `common_perf_print`의 prompt eval / eval 값(소수 둘째 자리), `generated_tokens`는 eval run 수입니다.

   ```text
   Performance: backend=<cpu|metal|cuda|vulkan> device=<none|MTL0|CUDA0|Vulkan0> offloaded_layers=<N/M|unknown> prompt_tokens=<int> prompt_tokens_per_second=<float> generated_tokens=<int> generation_tokens_per_second=<float> load_ms=<float> prompt_format=<chat_template|raw> thinking=<disabled|not_applicable>
   ```
4. `ResultUpload` 전송. 성공이면 출력의 sha256/size를 `kind=output`, `text/plain` artifact 메타데이터로 붙입니다. 이후 작업 디렉터리의 runtime/model 사본을 지우고 manifest·로그는 남깁니다(prompt.txt 포함, 사용자 PC의 private 디렉터리).

| 결과 | status / execution_validation / failure_code |
| --- | --- |
| 실행기 `succeeded`(실제 context 일치 포함) | `succeeded` / `PASSED` / null |
| 실행 timeout | `failed` / `FAILED` / `RUNNER_TIMEOUT` |
| 출력 한도 초과 | `failed` / `FAILED` / `OUTPUT_LIMIT` |
| 비정상 종료 코드 | `failed` / `FAILED` / `RUNNER_EXIT_FAILED` |
| 요청/관측 context 불일치 | `failed` / `FAILED` / `RUNTIME_CONFIGURATION_MISMATCH` |
| GPU 작업: 요청 device·offload 줄 없음(장치 없음, backend·드라이버 라이브러리 로드 실패, `invalid device`) | `failed` / `FAILED` / `GPU_UNAVAILABLE` |
| GPU 작업: 일부 layer만 offload(`offloaded M/N`, M<N) | `failed` / `FAILED` / `GPU_OFFLOAD_INCOMPLETE` |
| GPU 작업: 다운로드 전 agent 재검사 불일치 | `failed` / `NOT_TESTED` / `GPU_UNAVAILABLE` |
| 다운로드 기한 초과 / 실패 | `failed` / `NOT_TESTED` / `ARTIFACT_DOWNLOAD_TIMEOUT` / `ARTIFACT_DOWNLOAD_FAILED` |
| 크기·SHA-256 불일치, 작업에 연결된 모델이 검증 후 변경됨(`artifact_changed`) | `failed` / `NOT_TESTED` / `ARTIFACT_VERIFICATION_FAILED` |
| 실행 중 연결된 모델 변경(`staged_model_modified`, 종료 후 확인) | `failed` / `FAILED` / `ARTIFACT_VERIFICATION_FAILED` |
| cache 권한·입출력 오류 | `failed` / `NOT_TESTED` / `ARTIFACT_CACHE_FAILED` |
| cache volume 여유 공간 부족(다운로드 전 확인 또는 받는 중 `ENOSPC`) | `failed` / `NOT_TESTED` / `ARTIFACT_INSUFFICIENT_STORAGE` |
| 작업 디렉터리 디스크 부족 / 정리 실패 / 입출력 / 그 밖의 시작 실패 | `failed` / `NOT_TESTED` / `INSUFFICIENT_WORKSPACE` / `RUNNER_CLEANUP_FAILED` / `RUNNER_IO_FAILED` / `RUNNER_START_FAILED` |
| 서버 취소(`job.cancel_requested=true`를 lease 갱신·이벤트 응답에서 확인) | process group 취소 후 `cancelled` / `NOT_TESTED` / null |
| 로컬 종료(Ctrl+C·SIGTERM) | process group 정지 후 `failed` / `NOT_TESTED` / `RUNNER_STOPPED`를 재시도 없이 1회 보고. 성공은 보고하지 않음 |
| 학습 성공 후 어댑터 업로드 실패(재시도 후 timeout·연결 끊김·503, 409/400/404, 파일 변경 `artifact_changed`) | `failed` / `NOT_TESTED` / `ARTIFACT_UPLOAD_FAILED`, 어댑터 메타데이터·`training_metrics` 제외, 로그 `Adapter upload failed: <code>` |
| lease 갱신 409/403/404·비정상 응답·만료, 다른 runtime/model | process group 정지, **결과는 보고하지 않음**. 정리가 확인되면 아래 중지 확인을 보냄 |
| 작업 중 401·credential 만료 | process group 정지, 보고 없음, 세션 종료(exit 2, `auth_required`). 중지 확인도 보낼 수 없음 |

**lease 만료 뒤 중지 확인.** 서버는 만료된 lease의 작업을 `timed_out`(`LEASE_EXPIRED`)으로 바꾸지만 실제 중지 시각(`stopped_at`)은 비워 두므로 그대로는 재시도가 막힙니다. agent가 lease 상실·만료로 실행을 멈추고 `wait()`가 process group 정리(SIGTERM→SIGKILL→reap)를 마쳤거나 아직 아무 프로세스도 띄우지 않았을 때, 그리고 결과를 전달하지 못한 채(`result_unreported`·`start_unconfirmed`) lease가 끝나게 될 때 그 작업을 대기 목록에 넣고(`stop_pending`) `POST /api/v1/jobs/{job_id}/stop-confirmation` `{"lease_id"}`를 보냅니다. 로컬 시계로 lease 만료 전에는 보내지 않고, 이후 heartbeat가 성공할 때마다 한 번씩 최대 10회(409=서버에서 아직 lease 유효, 일시적 실패) 보냅니다. 각 시도는 같은 Idempotency-Key로 최대 3회 재전송합니다. 성공하면 `stop_confirmed`, 403/404·비정상 응답이나 10회 소진은 `stop_unconfirmed`(reason=code)이고, 401이면 세션을 끝냅니다. 정리를 확인하지 못한 실행(`process_cleanup_failed` 등)은 보내지 않고 `stop_unconfirmed`/`cleanup_unconfirmed`만 남깁니다. 대기 목록은 작업 공간의 `pending-stops.json`(0600, 원자 교체)에 남으므로 서비스가 재시작·갱신돼도 다음 프로세스가 첫 heartbeat 뒤 확인을 보냅니다. 형식이 잘못된 항목은 무시합니다.

학습 성공 반환과 로컬 종료가 겹쳐 `RUNNER_STOPPED`로 전환할 때는 adapter 메타데이터와 `training_metrics`를 함께 제외합니다. 성공 artifacts만 제거하고 양의 `adapter_bytes`가 담긴 metrics를 남겨 서버가 종료 결과를 거부하는 불일치를 만들지 않습니다.

학습이 성공하면 결과를 보내기 전에, lease를 갱신하는 동안 각 어댑터 파일을 `PUT /api/v1/jobs/{job_id}/artifacts/{artifact_id}`로 스트리밍합니다(진행 90 "Uploading adapter files to the server"). 파일은 `O_NOFOLLOW`로 열고 일반 파일·크기·SHA-256을 다시 확인합니다. 64 KiB 블록으로 보내며 보낸 바이트도 해시합니다. 파일당 512 MiB를 넘으면 보내지 않습니다. 같은 id·같은 바이트의 PUT은 서버에서 멱등이므로 timeout·연결 끊김·503에 한해 최대 3회 다시 보냅니다. 전역 업로드 한도(1 MiB)는 그대로이며 이 경로만 파일 스트리밍을 씁니다. 서버 동작은 [backend/ARTIFACTS.md](../backend/ARTIFACTS.md)를 참고하세요.

진행 이벤트가 409이면 취소인지 lease 상실인지 즉시 lease 갱신으로 확인합니다. 첫 `running` 이벤트가 취소로 거부되면 실행하지 않고 `cancelled`(queued→cancelled)를 보냅니다.

**전송 안전성.** 기존 호출과 같이 timeout·redirect 거부·응답 64 KiB(파일 집합을 포함하는 claim·lease 갱신만 8 MiB)·엄격한 JSON 검사를 적용하고, 작업 POST 본문은 64 KiB, log는 1..100건·항목당 4,096자로 보내기 전에 제한합니다. POST마다 새 Idempotency-Key를 만들고, timeout·연결 끊김·503에 한해 **같은 key와 같은 본문**으로 최대 3회 보내 서버가 저장한 응답을 재생하게 합니다(중복 적용 없음). event/result sequence는 하나의 증가 카운터, LogEntry.sequence는 작업별 1부터의 별도 카운터입니다. 401은 공유 credential을 지워 세션 전체를 끝냅니다.

stdout에는 `agent-job-v1` 줄이 추가됩니다: `claimed`, `running`(progress), `refused`, `succeeded`, `failed`, `cancelled`, `lease_lost`, `session_lost`, `start_unconfirmed`(첫 이벤트 미확인), `logs_unreported`, `result_unreported`, `stop_pending`, `stop_confirmed`, `stop_unconfirmed`, `cleanup_failed`, `agent_error`. 서버의 작업 상태가 권위 값입니다.

**검증(2026-11-13, M5 Max macOS arm64).** 단위 테스트는 loopback 서버와 가짜 실행기 seam으로 정상 실행, 작업 없음, runtime 불일치·모델/입력/context 거부 20종, 실행 timeout, 실행 중 서버 취소(그 사이 heartbeat 계속), lease 갱신 409, 실행 중 401, 로컬 종료, 출력·log 크기 한도, 응답 유실 시 같은 key 재전송·1회 적용, 짧은 lease의 만료 전 갱신을 검사합니다(실제 다운로드 없음). 실제 검증은 임시 디렉터리의 stdlib fake backend(claim/lease/events/logs/result·idempotency 재생·sequence·lease 만료 구현)에 위 `connect --job-workspace`를 연결해, upstream에서 받은 b12110 macOS archive(SHA-256 `4f5b8de1…`, 기존 M5 보관본과 동일)와 CI 모델 `stories260K`(`270cba1b…`)로 CPU 추론을 실행했습니다: claim → event 0/20/40/50 → heartbeat·lease 갱신 → logs 2건 → result `succeeded`/`PASSED`(seq 5), 실제 context 256·`offloaded 0/6 layers`, 실행 후 runtime/model 사본 제거·cache 유지. 실제 llama 프로세스에 대한 서버 취소·lease 상실·SIGTERM 중단과 Linux 장비 실행은 이번 검증에 포함되지 않았고, 실제 BE claim/lease/logs 구현과의 연동도 아직 확인하지 않았습니다.

**제품 경로 실장비 검증(2026-11-17).** 실제 TUI에서 진단 → 추천 → 고정 계획·동의 → 다운로드 검증 → GPU 추론 → 서버 결과 저장까지 확인했습니다. 외부 모델을 mock으로 대체하지 않았습니다.

| 장비·런타임 | 고정 모델 | 결과 | 생성 토큰 | 생성 속도 | 로컬 작업 이력 ID |
| --- | --- | --- | --- | --- | --- |
| M5 Max 128 GiB, mlx-lm 0.32.2 | [Qwen3-4B-Instruct-2507 native MLX NVFP4](https://huggingface.co/mlx-community/Qwen3-4B-Instruct-2507-nvfp4/tree/111ab717db337468c86004a79bd9df19c6e3986d) | succeeded / PASSED | 9 | 213.77 tok/s | `job_38e4b2dcad9f4f70afa47618ee863a7f` |
| GB10 SM 12.1, driver 615.71.09, llama.cpp b12110 CUDA 13 | [Qwen3.6-27B NVFP4 GGUF 변환(CodeFault), A 파일](https://huggingface.co/CodeFault/Nvidia-Qwen3.6-27B-NVFP4-GGUF/tree/7b924fe25de894eed88c29138e57d408761f5fc3) | succeeded / PASSED, CUDA0 66/66 layers | 55 | 16.44 tok/s | `job_96a4ff32935749f7bfddd76e2033cea5` |

두 실행 모두 설정 문맥 16,384·최대 생성 256의 짧은 한국어 응답 검사입니다. 전체 16K 입력 점유·장시간 안정성·정확도 평가가 아니며 모델·장비·질문이 달라 속도 우열 비교도 아닙니다. NVFP4가 다른 양자화보다 빠르거나 정확하다는 결론은 내리지 않습니다. GB10은 먼저 `llama-completion`의 system-only 템플릿 초기화에서 실패했고, 실제 템플릿을 보존한 전체 대화 서버 경로로 수정한 뒤 재실행해 통과했습니다.

대형 모델은 별도로 실제 HF metadata·모든 weight header를 검증해 등록했으며, 아래 두 모델의 전체 weights 다운로드·추론은 하지 않았습니다. `lmstudio-community/Qwen3-Next-80B-A3B-Instruct-MLX-4bit`(전체 79.67B, 파일 41.78 GiB)는 M5 추천 후보에 나타났습니다. `ggml-org/gpt-oss-120b-GGUF` MXFP4(파일 59.03 GiB)는 GB10 추천에서 보수적 추정 예산 초과로 제외됐습니다(CUDA 최소 141.5 GiB > 당시 예산 약 117 GiB). 이것은 실장비 실행 불가를 확정한 결과가 아닙니다. TUI에서 해당 제외 사유를 확인했고, 별도로 API 중단 시 진행 표시 종료·메뉴 복귀·API 복구 후 재진단도 실제 터미널에서 확인했습니다.

#### 대화 모드 (C3 chat session)

`job.input.mode="chat"`이면 모델을 한 번 올린 채 대화 한 건 전체를 처리합니다(`chat_session.py`). 실행 전 검사·다운로드·검증·staging은 단일 실행과 같고, 요청에는 `session {"mode":"chat","idle_timeout_seconds","max_session_seconds"}`가 digest에 묶여 들어갑니다. `mode` 생략과 `single`은 같은 단발 요청을 만들며 대화 세션을 유지하지 않습니다.

- **llama.cpp(CPU·Metal·CUDA·Vulkan):** 같은 archive의 `llama-server`를 `127.0.0.1`·`--port 0`(서버가 고른 포트를 로그에서 읽음)·작업별 0600 API key 파일·`--no-webui --no-slots --parallel 1 --cache-ram 0 --log-verbosity 4`로 띄웁니다(b12110은 `using device`·`offloaded N/M` 줄을 verbosity 4에서만 기록하며, 이 수준에서도 메시지·답 본문은 로그에 남지 않음을 실측으로 확인했습니다. 턴당 약 5 KB). lease에 draft가 있으면 단일 실행과 같은 `--model-draft … --spec-type draft-simple`과 draft tokenizer 검사를 적용합니다. 첫 턴 전에 로그로 `n_ctx_slot`=요청 context와 GPU면 target(및 draft) 전체 offload를 확인합니다(불일치 시 `RUNTIME_CONFIGURATION_MISMATCH`/`GPU_UNAVAILABLE`/`GPU_OFFLOAD_INCOMPLETE`).
- **MLX:** 고정 interpreter에 wheel을 설치한 뒤 `mlx_lm.server`(mlx-lm 0.32.2)를 얇은 wrapper로 실행합니다. 0.32.2 서버에는 API key와 실제 포트 출력이 없어(`--port 0`이면 `port 0`만 기록), wrapper가 127.0.0.1의 임의 포트에 bind해 포트를 로그로 알리고 `/health` 외 모든 경로에 같은 Bearer key를 요구하며, 서버와 같은 chat template 적용으로 토큰 수를 세는 `/compass/token-count`를 추가합니다. 0.32.2 서버는 초안 토큰 수락 결과를 응답에 싣지 않으므로, wrapper가 mlx-lm의 speculative 생성기를 감싸 검증 단계마다 초안 토큰 수와 수락된 토큰 수를 세고 `/compass/draft-stats`로 알립니다. draft가 있는 세션은 답마다 그 차이를 기록해 `Draft acceptance:` 합계를 남깁니다. 0.32.2는 모델을 생성 스레드에서 늦게 올리므로 1 token warm-up으로 로드와 GPU를 확인합니다. `--max-kv-size`가 없어 context 한도는 아래 토큰 계산으로 지킵니다.
- **턴 처리:** 약 1초마다 `POST /api/v1/jobs/{id}/chat/next` `{"lease_id"}`(204 = 대기)를 호출하고, 응답의 `history`+새 메시지를 `/v1/chat/completions`로 보냅니다. thinking은 끔(`chat_template_kwargs.enable_thinking=false`, 해당 template이 없으면 `/no_think` system 메시지). 모델의 `generation_defaults`가 있으면 출처와 함께 적용하고, 없으면 명시적인 Qwen3 non-thinking fallback(temperature 0.7·top_p 0.8·top_k 20·min_p 0·seed 1)을 사용합니다. 공개 설정에서 생략한 top_k/min_p는 중립값 0이며 fallback의 제한을 몰래 섞지 않습니다. 실제 전송 설정은 `Chat sampling:` 로그로 확인합니다. 이를 모델별 최적값으로 보증하지 않습니다. 런타임 tokenizer로 센 prompt + `max_tokens`가 context를 넘으면 가장 오래된 history부터 버리고, 새 메시지만으로 넘으면 그 턴은 `failed`입니다. 답은 `POST …/chat/messages/{message_id}/reply` `{"lease_id","content"(≤32,000자),"status","performance"}`로 보냅니다. `performance`는 llama.cpp의 `timings` 또는 MLX token stream 실측값입니다.
- **종료:** 마지막 답 이후 `idle_timeout_seconds` 동안 새 메시지가 없으면 서버를 SIGTERM으로 끝내고 `succeeded`/`PASSED`(artifact 없음). 소유자 취소(대화 종료)는 대화 중 lease를 5초마다 갱신해 확인하고 서버를 멈춘 뒤 `cancelled`/`NOT_TESTED`. lease 상실·401은 단일 작업과 같습니다. 서버가 죽으면 진행 중 턴에 `failed` 답을 보내고 `RUNNER_EXIT_FAILED`(GPU 로그 근거가 있으면 `GPU_UNAVAILABLE`), 턴이 `--job-timeout`을 넘거나 서버가 그 시간 안에 준비되지 않으면 `RUNNER_TIMEOUT`. 세션 전체 상한은 4시간(`JobSettings.chat_session_seconds`), 서버 로그 상한은 16 MiB입니다.
- **업로드 로그(대화 내용 없음):** 메시지·답 본문은 이벤트·로그·manifest에 쓰지 않습니다. 로그는 다음 형식입니다(GPU면 단일 실행과 같은 `GPU offload:` 줄 추가, draft면 `Draft acceptance:` 합계 추가, 실패면 `Job failed: CODE`).

  ```text
  <CPU|GPU (metal, MTL0)|GPU (mlx, gpu)> chat session <state>: runtime <profile_id>, model <model_id>@<revision>, context <N> tokens, max_tokens <M> per reply, idle timeout <S> s[, threads <T>], ended by <idle_timeout|cancelled|server_failed|session_limit|agent_stopped>, turns answered <A>, turns failed <F>, exit code <code>, duration <D> s
  Performance: backend=<…> device=<…> offloaded_layers=<N/M|unknown> prompt_tokens=<합계> prompt_tokens_per_second=<턴 평균> generated_tokens=<합계> generation_tokens_per_second=<턴 평균> load_ms=unknown prompt_format=<…> thinking=<…> speculative=<none|draft:<id>/<n>>
  Chat summary: <A> replies answered, <F> failed, mean generation <x|unknown> tok/s, mean prompt <y|unknown> tok/s, <G> tokens generated, <K> history messages dropped to fit the context
  ```

  `Performance:` 줄은 답한 턴이 1개 이상일 때만, 취소로 끝난 경우에도 보냅니다(C4 실측 집계용).

**검증(2026-11-15, M5 Max).** 단위 테스트는 chat route를 갖춘 loopback 가짜 job-control 서버로 다중 턴(history 전달), 204 대기 후 idle 종료, 소유자 취소, 서버 비정상 종료(`failed` 답 + `RUNNER_EXIT_FAILED`), 거부된 턴 후 계속, 대화 중 lease 상실, 입력 거부를 검사하고, 가짜 `llama-server` 프로세스로 argv·context/offload 준비 검사·history 절단·요청 본문·timings를, 가짜 `mlx_lm` 패키지로 MLX wrapper의 key 요구·포트 출력·token 계산·stream 시간 측정·SIGTERM 종료 0을 검사합니다. 실제 검증은 같은 가짜 control 서버에 실제 `JobWorker`를 연결해 Qwen3-0.6B로 3턴씩 실행했습니다(다운로드만 로컬 검증본으로 대체·idle 한도만 3초로 낮춤, staging·hash 재검사는 실제 경로). Metal `llama-server`: `MTL0` 29/29 layers, `n_ctx_slot` 2048, 두 번째 턴이 앞 답을 참조("Paris."), idle 종료 → `succeeded`/`PASSED`, 턴 평균 생성 331.81 tok/s, stderr 23.8 KB에 대화 본문 없음. MLX `mlx_lm.server`(wrapper): 같은 3턴 후 대화 종료(취소) → `cancelled`/`NOT_TESTED`, 업로드 로그에 `Performance: backend=mlx … generation_tokens_per_second=393.97`(agent가 stream으로 잰 값), 서버 exit 0.


## 수집 범위와 변환

외부 프로세스는 인자 배열로 호출하며 shell을 사용하지 않습니다. stdout은 1 MiB, stderr는 64 KiB까지 수집하고 초과하면 프로세스를 종료해 `parse_error`로 기록합니다. `fastfetch --version-raw`로 버전을 확인한 뒤 `fastfetch --config - --format json`에 아래 **프로젝트 소유 설정을 stdin으로** 전달합니다. 사용자 설정 파일의 모듈·명령·GPU 숨김 필터를 읽지 않습니다. Fastfetch 2.61.0은 이전의 `--gpu-*` 모듈 옵션 대신 JSON 설정을 사용합니다.

```json
{
  "modules": [
    "OS", "Kernel", "CPU", "Memory",
    {"type": "GPU", "hideType": "none", "detectionMethod": "auto", "driverSpecific": true}
  ]
}
```

| 원본 | HW-01 결과 | 제한 |
| --- | --- | --- |
| OS·Kernel | OS, 버전, 배포판, kernel release, 정규화한 아키텍처 | 물리 host OS로 복사하지 않음; kernel 전체 build 문자열 제외 |
| CPU `cpu`, `cores.physical/logical` | CPU 모델·코어 수 | 0·음수·boolean·문자열 숫자는 오류/unknown, online과 logical을 혼용하지 않음 |
| Memory `total` | 현재 실행 환경이 조회한 RAM과 `environment-ram` pool | container 신호가 있으면 cgroup 한도 미확인으로 unknown 처리. WSL 값을 물리 host RAM으로 승격하지 않음 |
| Memory `used` | 현재 계약에는 저장하지 않음 | `total-used`를 관측된 가용 메모리로 만들지 않음 |
| GPU `vendor/name/driver` | 장치별 vendor·모델·드라이버 fact | 발견한 장치는 `partial`; 목록이 비어도 GPU 없음으로 확정하지 않음 |
| GPU `type`, `memory` | 현재 보수적으로 미확인 | heuristic 유형·전용/공유 budget을 물리 VRAM으로 승격하지 않음 |
| WSL kernel marker | `execution_context=wsl`; 명시적 WSL2 marker일 때만 세대 2 | container 신호가 있으면 현재 경계는 container, WSL kernel 정보는 유지 |
| `.dockerenv` / `.containerenv`, 알려진 DMI VM 신호 | container/VM 관찰 | 양성 신호만 사용. 부재로 native host를 단정하지 않으며 원본 DMI 문자열은 폐기 |
| OS의 가상화 응답: macOS `sysctl kern.hv_vmm_present`, Linux `systemd-detect-virt` | `0`/`none`이면 `execution_context=native_host`, 가상화 응답이면 vm/container | OS가 명시적으로 답한 경우만 사용. 도구 없음·실패·모르는 값은 unknown 유지, VM/container 표식이 하나라도 있으면 그쪽이 우선. Windows는 미구현(unknown). `--inventory-only`에서는 실행하지 않음 |

### 보강 probe

| 경로 | 직접 확인하는 값 | 보존하는 한계 |
| --- | --- | --- |
| CPU/OS 메모리 | psutil 7.x의 total, macOS/Windows `available`; Linux kernel `MemAvailable` | OS 가용량 추정은 할당 보장이 아님. Linux cgroup v2의 경계·모든 상위 한도를 확인할 수 있을 때만 기록; 유한 한도·v1/hybrid·숨겨진 경계·container는 `virtualization_boundary` |
| 저장 공간 | 사용자 홈 볼륨의 전체/여유 bytes(`shutil.disk_usage`)와 그 볼륨 장치의 매체, 홈과 다른 장치일 때의 시스템 볼륨 | 경로·파일 시스템·장치 번호는 저장하지 않음. 여유 공간은 예약이 아님. 매체는 Linux sysfs `rotational`(파티션·device-mapper·md 추적), macOS `diskutil` `SolidState`, Windows 볼륨 GUID의 seek-penalty 조회(드라이브 문자가 아닌, 폴더 마운트까지 반영한 홈 경로의 볼륨)로 홈 볼륨의 장치에서만 읽음. 대응 불가(네트워크·overlay·혼합 볼륨)와 WSL/VM/container는 unknown |
| Fastfetch 대체 수집 | Fastfetch를 실행하지 못할 때의 OS·아키텍처·CPU 모델·코어 수·RAM (`platform`/psutil) | GPU는 추측하지 않고 Fastfetch 실패 코드로 unknown 유지. `--inventory-only`에서는 실행하지 않음 |
| NVIDIA/`nvidia-smi` | `--query-gpu=index,name,driver_version,memory.total,memory.free --format=csv,noheader,nounits`(MiB×1048576)와 별도 `--query-gpu=index,addressing_mode` | 숫자 `memory.total`이고 `addressing_mode`가 ATS가 아니면 GPU별 `dedicated_vram` pool(`<gpu-id>-vram`, `scope=device`, total/free 관측). `memory.total`이 `[N/A]`/`[Not Supported]`이고 ATS면(GB10/DGX Spark처럼 framebuffer 없이 시스템 RAM 사용) 기존 `environment-ram`을 `shared_system`으로 연결(Apple과 같음, WSL·VM·container 경계에서는 연결 안 함). 숫자 total+ATS(Grace Hopper 등)는 `kind=unknown`, 그 밖의 조합은 unknown. driver는 관측 문자열 그대로 |
| NVIDIA/NVML(대체) | `nvidia-smi`가 없을 때만 일치 장치의 total/free bytes·driver | API 메모리 영역을 `kind=unknown`, `scope=device`로 기록. Spark/NUMA/WDDM을 전용 VRAM으로 단정하거나 환경 RAM과 합산하지 않음 |
| AMD/AMD SMI | `amdsmi_get_gpu_memory_total(VRAM)`의 bytes·driver | VRAM API 영역의 topology는 unknown. 가용량·APU 공유 연결을 추정하지 않으며 `total-used`를 계산하지 않음. WSL 도구/API 미지원은 unknown |
| Apple/Metal | `hasUnifiedMemory`가 확인된 장치와 기존 `environment-ram`의 공유 연결 | CPU/GPU가 같은 pool ID를 사용해 중복 합산하지 않음. 권장 working set·최대 buffer 크기를 용량/가용량/할당 한도로 복사하지 않음 |
| runtime 설치 정보 | 격리된 현재 Python의 distribution metadata, 해당 환경 PATH의 버전 명령 | 다른 venv·사용자 site·`PYTHONPATH`까지 조사한 결과가 아님. 프레임워크를 import하지 않고 장치 접근·추론·LoRA·QLoRA는 모두 `NOT_TESTED` |

GPU 연결은 두 목록에서 vendor와 정제된 모델명이 정확히 하나씩 일치할 때만 수행합니다. 동명 장치 여러 개·조회 불가 handle·불일치는 index 순서로 대응하지 않고 unknown을 유지합니다. GPU architecture·장치 유형·addressable allocation limit과 Intel 상세 메모리 probe는 미확인입니다. `memory_pool_ids=[]`는 메모리 없음이 아니라 연결 관계 미확인입니다.

WSL2의 `/run/systemd/container=wsl` 표시는 일반 컨테이너의 증거로 취급하지 않습니다. marker와 WSL2 kernel을 함께 확인한 뒤에도 전체 cgroup v2 경계·상위 `memory.max` 검사를 그대로 적용합니다. 유한 한도·숨겨진 root·실제 container marker는 계속 unknown이며, 관측한 RAM은 Windows host가 아닌 WSL guest 범위입니다.

Python distribution 부재는 **격리된 현재 interpreter 범위에서만** `installed=false`입니다. PATH 명령을 못 찾은 경우는 `installed=unknown`이며 시스템 전체 미설치로 단정하지 않습니다. `nvcc`는 toolkit compiler, `vulkaninfo`는 instance API 관측으로 이름에 구분하며 실제 ML runtime/장치 실행 증거로 승격하지 않습니다. 선택 도구 부재로 종료 `2`여도 다른 관측과 유효한 보고서는 보존됩니다.

오류가 난 모듈만 unknown으로 남기며 다른 성공 값은 보존합니다. 미설치·권한·timeout·잘못된 JSON/자료형·필드 누락을 구분합니다. 그 밖의 명령 실패는 계약에 정의된 `not_collected`를 쓰며 임의 오류 enum을 추가하지 않습니다. 오류 원문, serial, 사용자 경로, 장치 UUID·deviceId, Host/User/Network 모듈은 보고서에 넣지 않습니다. 보고서 ID는 매번 새로 만든 식별자이며 GPU ID는 **그 보고서 안에서만** 유효합니다.

배포판 표시 이름(`OS.result.name`)에서는 `Debian GNU/Linux`처럼 이름 내부의 `/` 구두점을 보존합니다. 이 필드에서도 절대 경로, `~/`·`~user/`·`./`·`../` 경로, 여러 `/`로 이어진 경로 형태, Windows 경로·역슬래시, URI·이메일 형태의 `:`·`@`, 제어 문자는 거부합니다. 다른 텍스트 필드의 `/` 금지는 유지합니다. 단일 내부 슬래시를 가진 `vendor/name` 같은 문자열은 출처 정보 없이는 표시 이름과 상대 경로를 구분할 수 없으므로, 이 제한적인 표시 이름 허용이 모든 상대 경로의 비식별화를 보장하지는 않습니다.
경로 구성요소에 공백이 있어도 `/`가 두 개 이상이면 거부합니다. 예를 들어 `relative/private dir/device`를 OS 이름으로 보존하지 않습니다.

## HW-03 로컬 설치 계획

`feature/14-install-plan` / #14의 plan-only 기능입니다. `planned`는 검토할 로컬 계획이 생성됐다는 뜻이지, 실행 가능 판정·서버 동의·설치 성공이 아닙니다. 이 명령은 네트워크 요청, 패키지 설치, 모델 다운로드, subprocess 실행을 하지 않습니다. 사용자가 지정한 JSON 출력만 기존 원자적 저장 방식으로 기록합니다.

```sh
agent/.venv/bin/python -m pip install -e './agent[plan]'
agent/.venv/bin/llm-compass-agent plan --input request.json --output plan.json
# PLAN_DIGEST에는 검토 시 따로 보관한 sha256:... 값을 설정합니다.
agent/.venv/bin/llm-compass-agent check-plan --input plan.json --expected-digest "$PLAN_DIGEST"
```

Windows에서는 실행 파일 경로를 `agent/.venv/Scripts/llm-compass-agent.exe`로 바꿉니다. `plan` 자체에는 Fastfetch가 필요하지 않습니다. 이미 수집한 보고서와 추천·카탈로그 입력이 필요합니다. `--force` 없는 덮어쓰기는 거부하며 입력 파일을 출력으로 덮어쓰는 것은 `--force`로도 허용하지 않습니다.

### 입력과 공급 책임

정확한 입력 구조는 [request schema](src/compass_agent/plan_contracts/request.json), 소비 계약과 원본 hash는 [manifest](src/compass_agent/plan_contracts/manifest.json)를 따릅니다.

| 입력 | 의미 |
| --- | --- |
| `schema_version`, `host_id`, `recommendation_id`, `version` | `hw03-request-v1`, 서버 식별자, 증가시킬 계획 version. 로컬 생성기가 서버 ID를 발급하지 않음 |
| `hardware` | 원본 HW-01 보고서. observation·출처·scope·시간·메모리 topology를 그대로 검사 |
| `recommendation_request`, `recommendation_response` | REC-07 원 요청과 응답 전체. 대상 runtime/device/pool·목표·예산·선택 설정을 생략하지 않음 |
| `catalog.revision`, `catalog.model`, `catalog.dataset` | 추천과 같은 catalog revision, 고정 BE Model metadata, 추론에서는 dataset=null |
| `catalog.artifacts` | runtime·dependency·model의 source, version, SHA-256, 크기, 플랫폼, license/access와 resolved wheel 의존성. 다운로드 없이 공급 metadata를 검사 |
| `catalog.model_layout` | GGUF 단일 파일 또는 safetensors 전체 snapshot archive의 파일별 경로·역할·크기·checksum과 shard 연결 |
| `catalog.runtime_environment` | prebuilt runtime 조건, Python version/ABI·wheel platform·완전한 dependency set 선언, 또는 OCI platform |

artifact와 layout metadata는 카탈로그 공급자가 제공해야 합니다. 생성기가 패키지 이름으로 checksum·다운로드 크기·라이선스·Python ABI·모델 파일 목록을 추측하지 않습니다. `model_layout`/`runtime_environment`가 null이거나 필요한 정보가 없으면 추가 정보를 요구합니다. `plan`은 metadata를 검사하고, 아래 `preflight`는 실제 로컬 바이트를 검사합니다. 출처·라이선스의 진위, 설치 환경과 사용 직전 파일 무결성은 별도 검증 대상입니다.

### 생성 경로와 검증

- **CPU:** 관측 OS/architecture에 맞는 prebuilt llama.cpp archive와 GGUF 모델. 소스 archive를 추출하는 것만으로 빌드가 완료된다고 처리하지 않습니다.
- **Apple:** macOS/aarch64·Metal 대상과 MLX wheel 집합. Python/ABI/platform과 정규화한 distribution 이름·고정 의존성 집합을 검사하며 safetensors 전체 snapshot을 계획에 넣습니다.
- **NVIDIA:** Linux x86_64/aarch64의 CUDA 대상과 정확한 OCI digest/platform. Spark에 x86_64 이미지를 적용하지 않습니다. llama.cpp/GGUF 또는 PyTorch/safetensors의 모델 형식도 구분합니다.
- **AMD:** CPU 대상 선택은 가능합니다. 현재 REC-07에는 AMD 가속 runner 매핑이 없으므로 CUDA로 치환하거나 가속 지원을 만들어내지 않습니다.

선택 후보뿐 아니라 **모든 대안 후보**도 같은 REC 요청의 runtime/device/pool 대상과 대조합니다. CPU 대상에 CUDA/PyTorch 대안을 섞으면 거부합니다. 정상적인 같은 대상 대안에 별도의 artifact 카탈로그를 요구하지 않습니다.

계획은 허용된 데이터 명령만 생성합니다. 파일 다운로드·checksum 확인·격리 환경/volume 준비·검증된 모델 배치의 목적과 rollback을 포함하지만, **HW-04 실행기를 호출하지 않습니다.** rollback은 해당 계획이 만든 자원에 한정하고 기존 파일·공유 cache/image를 삭제하지 않습니다. 시스템 패키지·드라이버 설치와 sudo는 계획에 자동 추가하지 않습니다.

원본 입력 전체·설치 단계·rollback·license/access·모델 및 파일 checksum·생성/만료시각을 로컬 SHA-256에 묶습니다. `check-plan`은 외부에 보관한 digest와 비교하고 원래 입력에서 계획을 재구축하여 단계 삽입·순서 변경·변조·만료를 거부합니다. 로컬 검토 TTL은 M1 잠정 1800초이고 서버 만료시각이 아닙니다. 검사 성공은 **동의 발급이나 실행 권한이 아닙니다.**

`plan`은 다운로드 합계와 staging+설치 파일의 디스크 추정량만 계산합니다. `preflight`에서는 지정한 로컬 workspace의 여유 공간도 측정하지만 실행 대상 장비의 공간을 증명하는 것은 아닙니다. 명시한 Python/system-library/container 전제의 현재 충족 여부는 설치 단계에서 확인해야 합니다. 메모리 예산·지원 판정은 실제 할당/추론 성공을 보장하지 않습니다.

### 출력·종료 코드

| 결과 | 의미 |
| --- | --- |
| `planned` / exit 0 | 완전한 로컬 계획 생성. `execution_authorized=false`, 백엔드 제출은 여전히 차단 |
| `needs_information` / exit 2 | 필수 관측·binding·layout/environment 정보 등이 부족. 실행 단계 없는 결과 저장 |
| `blocked` / exit 2 | placeholder/예제, 형식·대상 충돌, 초과 예산, 미합의 training 전달 등. 실행 단계 없는 결과 저장 |
| 입력·변조·만료 오류 / exit 2 | 오류 코드와 필드 위치만 출력. 원본 입력·secret·경로 traceback을 출력하지 않음 |
| 파일 오류 / exit 1 | 기존 파일·출력 충돌·권한 등. 기존 내용을 보존 |

JSON 입출력은 4 MiB 한도이며 duplicate key·NaN/Infinity·잘못된 UTF-8·타입을 거부합니다. 확장된 결과가 한도를 넘으면 기존 출력을 바꾸지 않고 거부합니다. 예제/합성 fixture는 실측 증거가 아니며 `placeholder=false`만으로 관측 신뢰도를 높이지 않습니다.

태그 확장의 자원 사용량도 제한합니다. Python 환경은 `3.<0..99>.<0..999>`, macOS 배포 태그는 major 11..99/minor 0..99를 받으며, 관측 OS가 불명확하거나 더 오래됐으면 호환 태그를 열거하지 않습니다. wheel 압축 태그는 파일당 Cartesian 조합 256개 이하로 제한합니다. 범위 안에서는 `packaging`의 CPython·abi3·이전 minor 순수 Python 호환 규칙을 사용합니다. 이 범위는 파서 한도이며 해당 버전의 MLX 지원 보증이 아닙니다.

### 다운로드 없이 실제 파일 사전 검사

운영자가 별도로 확보한 파일을 artifact ID별 JSON으로 연결합니다. 상대 경로는 이 JSON 파일의 디렉터리 기준입니다. OCI 입력은 docker save tar가 아니라 **OCI image-layout 디렉터리**입니다.

```json
{
  "runtime": "./downloads/runtime.tar.gz",
  "model": "./downloads/model.gguf"
}
```

```sh
agent/.venv/bin/llm-compass-agent preflight \
  --input request.json --artifacts local-paths.json \
  --workspace existing-workspace --output preflight.json \
  --plan plan.json --expected-digest "$PLAN_DIGEST"
```

`--plan`과 `--expected-digest`는 함께 지정합니다. 검토한 계획의 입력·digest·만료를 확인하고 현재 보고서의 신선함도 다시 검사합니다. 둘 다 생략하면 파일 부분 검사는 가능하지만 `reviewed_plan_missing`으로 전체 상태는 `needs_information`입니다. 원본 HW 보고서의 관찰 시각은 갱신하지 않습니다.

| 대상 | 실제 검사 | 검사하지 않는 범위 |
| --- | --- | --- |
| 모든 파일 | 전체 SHA-256·download bytes, 읽는 동안 변경 여부 | 출처/라이선스 진위·다운로드 |
| GGUF | 고정 단일 파일과 GGUF 2/3 header | tensor 의미·모델 로드·추론 |
| 모델 ZIP/tar | 정확한 파일 목록·각 크기/SHA·JSON·weights index 연결 | safetensors tensor 의미·모델 품질 |
| runtime ZIP/tar | 안전한 목록·일반 파일 bytes 합계·entrypoint ELF/Mach-O/PE의 OS/architecture | 동적 라이브러리 호환성·실행 권한·실제 기동 |
| wheel | METADATA/WHEEL/RECORD, Python 조건·대상 플랫폼 marker·고정 의존성 집합 | 설치·import·MLX 실행 |
| OCI layout | pinned index/manifest·선택 platform·config/layer blob 크기와 SHA | layer 추출·실제 설치 크기·CUDA/컨테이너 실행 |
| workspace | 로컬 free bytes와 카탈로그 staging+installed 추정치 비교 | executor 장비 일치·공간 예약·미래 가용량 |

압축을 풀어 저장하거나 바이너리를 실행하지 않습니다. 경로 이탈·중복/case 충돌·특수 파일을 거부합니다. runtime tar에서만 같은 디렉터리의 일반 파일로 끝나는 심볼릭 링크 체인(최대 32개)을 검사하며, dangling/cycle·디렉터리 링크·hardlink·ZIP/model 링크는 거부합니다. 일반 파일 합계는 실제 디스크 점유량이나 링크 inode 비용의 측정값이 아닙니다.

원본+압축 해제 읽기 합계의 기본 한도는 1 GiB이며 `--max-bytes`로 명시적으로 변경합니다. archive 항목은 4,096개, JSON은 4 MiB로 제한합니다. 검사 한도·파일 부재·미지원 binary는 미확인으로 남기고 checksum·구조·platform 충돌은 차단합니다. `--force`로도 입력·plan·artifact를 덮어쓰거나 OCI 입력 디렉터리 내부에 결과를 기록하지 못합니다.

출력은 `hw03-preflight-v1`이며 request/plan digest, 개별 artifact 결과, workspace 범위, 읽기량과 `inspection_digest`를 포함합니다. `verified`/exit 0은 **표에 적힌 로컬 검사 범위만 통과**했다는 뜻입니다. `needs_information`·`blocked`는 exit 2, 파일 입출력 오류는 exit 1입니다. 항상 `execution_authorized=false`이며 서버 동의·대상 장비 인증이 아닙니다. 파일·디스크·하드웨어는 바뀔 수 있으므로 HW-04가 사용 직전 다시 검사해야 합니다.


### 백엔드 연결 경계

BE 제품 기준은 `94f9523`, REC는 `3f572ba`, HW 입력 계약은 `1f99b31`입니다. 서버가 Plan ID/hash/expiry 및 사용자 동의를 생성하는 권한을 로컬에서 대신하지 않습니다.

현재 BE PlanCreate에는 artifact source/checksum·전체 설치 단계/rollback·REC target을 구조적으로 묶을 필드가 없습니다. `backend_preview`는 기존 inference DTO와 digest를 비교하기 위한 **제출 금지 preview**이며 전체 설치 계획 digest와 다릅니다. 설명 문자열이나 version에 숨겨 넣어 해결하지 않습니다. 구조화된 manifest/target 결합과 실제 인증·동의 API가 합의·구현되기 전에는 제출/실행을 차단합니다. LoRA/QLoRA는 rank/dataset/target 매핑이 미합의라 명시적으로 차단하며 필드를 버리지 않습니다.

현재 HW-02 보고서의 runtime/device binding과 GPU allocation limit이 unknown이면 자동으로 채우지 않습니다. M5의 신선한 실제 보고서를 넣어도 연결 근거가 부족하면 계획이 차단되는 것이 맞습니다. 따라서 로컬 생성기 검증만으로 #14 전체나 실제 환경 구성 완료를 선언하지 않습니다.

## HW-04 개발용 CPU 실행기

### 범위와 승인

`feature/15-runtime-runner`는 HW-03 위에 놓인 CPU 경로입니다. 사용자용 서비스 installer·추천 실행 버튼·서버 worker가 아닙니다. 기존 HW-03의 `execution_authorized=false`와 제출 금지 preview는 그대로 유지합니다. 개발자가 검토한 **전체 요청 digest**를 명시적으로 전달해야 실행되며, 다른 요청/다른 digest/HW-03 preview는 거부합니다. 서버 인증/동의가 완성되기 전 제품 요청을 이 경로로 우회하지 않습니다.

```sh
python3 -m venv agent/.venv
agent/.venv/bin/python -m pip install -e './agent[plan]'
mkdir -p artifacts/runner

# source URL·checksum·라이선스/제한·실행 매개변수 전체를 먼저 검토합니다.
agent/.venv/bin/llm-compass-runner review \
  --request agent/examples/cpu-smoke-b12110-macos-arm64.json

# 검토한 digest를 REVIEWED_DIGEST에 직접 넣고, 이미 확보한 두 파일 경로를 지정합니다.
agent/.venv/bin/llm-compass-runner run \
  --request agent/examples/cpu-smoke-b12110-macos-arm64.json \
  --runtime "$RUNTIME_ARCHIVE" --model "$MODEL_GGUF" \
  --workspace artifacts/runner \
  --approve-development-digest "$REVIEWED_DIGEST"

# 완료 이벤트가 출력한 job_dir를 JOB_DIR로 지정합니다. 로그/manifest는 보존합니다.
agent/.venv/bin/llm-compass-runner cleanup --job "$JOB_DIR"
```

실행 요청은 [M5 CPU 예제](examples/cpu-smoke-b12110-macos-arm64.json), 검증 규칙은 [runner_contract.py](src/compass_agent/runner_contract.py)의 `request_schema()`를 따릅니다. HW-03 artifact 정의와 검증기를 재사용합니다. 예제의 upstream 모델은 **CI 전용·production 사용 금지**이고 모델 카드에 라이선스가 명시되지 않아 `UNSPECIFIED_UPSTREAM_CI_ONLY`로 기록했습니다. 이 문자열은 승인된 라이선스나 배포 허가가 아닙니다. 바이너리/모델은 저장소·wheel에 포함하지 않습니다. `run`은 다운로드하지 않으며, 공개 모델 취득은 다음 명시적 명령으로 분리합니다.

### 승인된 공개 모델 다운로드·캐시

동일한 전체 요청을 먼저 검토하고 승인한 뒤 실행합니다. 공개 단일 또는 완전한 분할 GGUF를 합계 **256 GiB**까지 취득하며, 받기 전에 캐시 volume의 여유 공간을 확인합니다. gated token이나 개발 승인을 제품 서버 동의로 대체하는 기능은 없습니다.

```sh
agent/.venv/bin/llm-compass-runner fetch-model \
  --request agent/examples/cpu-smoke-b12110-macos-arm64.json \
  --cache artifacts/models \
  --approve-development-digest "$REVIEWED_DIGEST" \
  --timeout 60 --attempts 3
```

출력 JSON의 `model_path`는 단일 모델이면 경로 문자열, 분할 모델이면 manifest 순서의 경로 배열입니다. 분할 모델의 개발 `run`에는 `--model <경로>`를 그 순서대로 반복합니다. 개발 CLI는 runtime archive를 별도로 확보하며 `connect --job-workspace`는 직접 받습니다. `fetch-model`은 실행하지 않습니다. Python API는 `model_cache.acquire_model(spec, cache_root, approved_digest=..., cancel_event=...)`입니다.

분할 모델은 파일마다 독립된 SHA-256 cache entry를 사용하고, 모든 shard를 검증한 뒤에만 실행합니다. 작업의 private `model/` 아래 원래 상대 경로를 보존하며 첫 shard를 `llama-completion`/`llama-server`의 `--model`에 전달합니다. 나머지 shard도 크기·hash·파일 identity를 검사하고, 단일 추론은 실행 전후, 채팅은 실행 전후와 각 응답 전후 모든 파일 identity를 확인합니다. 한 파일이라도 없거나 변조되면 실행/응답을 성공으로 기록하지 않습니다. 취소·부분 다운로드·재사용은 단일 파일과 같은 검증 경로를 사용합니다.

| 경계 | 동작 |
| --- | --- |
| 승인·revision | 전체 요청을 복사한 뒤 schema/digest 검증. 잘못된 승인·변경된 요청은 네트워크/파일 생성 전에 거부 |
| 캐시 키 | 승인된 model artifact 전체의 SHA-256. ID·revision·source·checksum 등의 변경은 별도 경로 |
| 다운로드 | HTTPS만 허용, redirect 최대 5회. 환경 proxy·인증·cookie를 상속하지 않으며 signed redirect URL이나 응답 본문을 오류에 노출하지 않음 |
| 파일 검증 | size/layout checksum의 일관성, 실제 크기·SHA-256 확인. 부분 HTTP 응답·인코딩된 응답·잘못된 bytes는 공개하지 않음 |
| 재시도 | 연결 단절(선언된 Content-Length보다 짧게 끝난 응답 포함)·408/429/5xx 등 일시 오류만 최대 3회. 다음 시도는 아래 이어받기 규칙으로 남은 bytes만 요청 |
| 이어받기(resume) | 일시 오류·기한 초과·취소로 끝난 다운로드는 받은 앞부분을 소유자 전용(0600) 일반 파일 `<cache>/.<cache key>.partial`로 남깁니다. 완성 파일로 제공하지 않으며, 다음 시도(같은 호출이든 다음 작업이든)가 이를 자신의 private staging으로 원자적으로 가져와 다시 hash한 뒤 `Range: bytes=<n>-`를 요청합니다. 정확히 `Content-Range: bytes n-(size-1)/size`인 206만 이어 붙이고, 200이면 처음부터 다시 받습니다. 416이나 다른 범위를 주장하는 206이면 partial을 버리고 처음부터 재시도합니다. 크기 초과 partial, 크기는 같지만 hash가 다른 partial, 소유자 전용이 아닌 파일·symlink는 채택하지 않습니다(마지막 것은 건드리지도 않음). 최종 크기·SHA-256은 새 다운로드와 똑같이 검증하고 불일치하면 partial을 삭제합니다. 무결성·I/O·디스크 부족 실패는 partial을 남기지 않습니다. runtime archive·GGUF·MLX 파일 모두 같은 경로입니다 |
| 취소·기한 | Ctrl+C → 130, SIGTERM → 143. 대기 중인 네트워크 소켓도 중단하고 자신의 staging 제거(받은 앞부분은 위 partial로 보존). 전체 취득 기한 기본 60초(큰 파일은 `download_budget`: 최소 512 KiB/s 기준 시간까지 연장) |
| 캐시 재사용 | 파일 존재만으로 신뢰하지 않고 매번 크기·hash 재검증. 정상 hit는 network attempts=0 |
| 공개·동시성 | 검증·fsync 후 hard link로 완성 파일만 원자적으로 공개하고 기존 파일을 덮어쓰지 않음. 동시에 먼저 공개된 파일도 재검증 |
| 작업 간 분리 | 실행기는 캐시 파일을 같은 filesystem이면 작업 디렉터리에 hard link하고(추가 bytes 없음), 아니면 복사합니다. 어느 쪽이든 작업 시작 전에 전체 SHA-256을 다시 계산합니다. 실행 cleanup은 작업의 link만 지우고 공통 캐시를 삭제하지 않음 |

- 캐시 filesystem은 **동일 volume hard link를 지원**해야 합니다. POSIX는 소유자 및 디렉터리 0700/파일 0600 경계를 검사합니다. Windows 캐시는 사용자 home 아래여야 하며 배포 시 별도 사용자 ACL 설정이 필요합니다. `chmod`를 Windows 개인정보 보호 보장으로 설명하지 않습니다.
- 사용자 소유의 정상 캐시를 전제로 하며 같은 사용자 권한의 악성 프로세스를 격리하는 sandbox가 아닙니다. 손상·symlink·불완전한 기존 entry는 거부하고 자동 삭제/교체하지 않습니다. 운영자가 원인을 확인한 뒤 해당 entry를 별도로 보관하거나 제거하고 다시 시도해야 합니다.
- SIGKILL·전원 종료는 cleanup을 실행할 수 없어 `.partial-*` staging 디렉터리 또는 빈 entry가 남을 수 있습니다. 이것은 이어받기 대상이 아니며(이어받기는 위 `.<cache key>.partial`만 사용) 완성 모델로 재사용하거나 다른 작업의 부분 파일을 자동 청소하지 않습니다. 완료 파일의 공개는 원자적이지만 entry 디렉터리는 잠시 비어 있을 수 있어 동시 호출이 실패 후 재시도를 요구할 수 있습니다. 같은 artifact를 동시에 받는 호출 중 partial을 가져가는 것은 하나뿐이고 나머지는 처음부터 받습니다.
- blocking OS DNS·filesystem 호출 자체는 강제 중단할 수 없습니다. 취소/기한에 맞춰 활성 네트워크 소켓은 중단하고, 위 OS 호출은 반환 직후 상태를 검사합니다. checksum은 publisher 신뢰·모델 안전성·라이선스 승인을 대신하지 않습니다.
- 취소 시 POSIX는 `shutdown`으로 읽기를 깨우고 읽기 소유자가 descriptor를 닫습니다. 별도 스레드의 강제 close가 대기 중인 `select`와 경합하지 않게 합니다. Windows는 `shutdown`만으로 대기가 끝나지 않는 경로 때문에 detach 후 native close도 수행합니다. 실제 TCP·buffered read 취소 회귀로 플랫폼별 동작을 검사합니다.

#### 크기 상한과 디스크 여유 공간

| 경계 | 값·동작 | 실행기 오류 / 작업 failure_code |
| --- | --- | --- |
| 크기 상한 | runtime archive·dependency는 `download_bytes`/`installed_bytes` ≤ **48 GiB**(`MAX_ARTIFACT_BYTES`), 모델은 전체 합계 ≤ **256 GiB**(`MAX_MODEL_BYTES`), 모델 파일 최대 **512개**. 장비 디스크·메모리와 별개의 보안 경계 | `artifact_size_limit` / 작업 모델은 `MODEL_TOO_LARGE` |
| 다운로드 전 여유 공간 | 매 다운로드 시도 직전 캐시 디렉터리가 있는 volume의 사용자 기록 가능 공간(`shutil.disk_usage(...).free`)이 `남은 크기 + max(1 GiB, 남은 크기의 10%)` 미만이면 네트워크 요청 없이 거부(남은 크기 = 전체 크기 − 보존된 partial 크기). 이때 partial은 보존 | `artifact_insufficient_storage` / `ARTIFACT_INSUFFICIENT_STORAGE` |
| 이미 완성된 캐시 | 크기·SHA-256 재검증에 통과한 entry는 새 공간이 필요 없으므로 여유 공간을 확인하지 않음 | — |
| 받는 중 디스크 부족 | 쓰기·fsync의 `ENOSPC`/`EDQUOT`도 같은 코드로 보고하고 재시도하지 않음. 자신의 `.partial-*` staging과 이어받던 partial을 삭제 | `artifact_insufficient_storage` / `ARTIFACT_INSUFFICIENT_STORAGE` |
| 메모리 | 다운로드·hash·캐시 재검증·작업 snapshot 모두 1 MiB 단위 스트리밍. 파일 전체를 메모리에 올리지 않음 | — |
| 작업 디렉터리 | `LlamaRunner.start()`는 snapshot·추출 전에 `runtime(+추가 압축 파일) download+installed bytes + 로그 한도 + 1 MiB`를 확인. 모델은 hard link면 새 공간이 필요 없음. link가 불가능해 복사할 때만(EXDEV·EPERM·EACCES·EMLINK·미지원) 복사 직전 작업 volume에 `모델 크기 + max(1 GiB, 10%)`를 다시 확인하고, 복사 중 `ENOSPC`도 같은 코드 | `insufficient_workspace` / `INSUFFICIENT_WORKSPACE` |
| 작업용 모델 공간(작업 경로 사전 확인) | `connect --job-workspace`는 `jobs/`가 `cache/`와 다른 filesystem이면 복사가 확실하므로 다운로드 전에 `jobs/` volume의 `모델 크기 + max(1 GiB, 10%)`를 확인. 같은 filesystem은 캐시 공개가 이미 hard link를 요구하므로 link를 전제로 캐시 공간만 확인 | `insufficient_workspace` / `INSUFFICIENT_WORKSPACE` |

- 모델 상한과 runtime archive 상한은 독립적입니다. native snapshot 읽기 budget은 대상·초안 모델 각각 최대 256 GiB와 runtime archive/추가 archive의 검사·추출 패스에 비례하여 계산하므로 과거 128 GiB budget으로 큰 모델을 잘못 거부하지 않습니다. 이 상한은 장비에서 실행 가능하다는 뜻이 아니며 메모리 적합성은 추천 단계에서 판단합니다.
- 여유 공간은 측정 시점 값이며 예약이 아닙니다. 다른 프로세스가 그 사이 공간을 쓰면 다운로드 중 `ENOSPC`로 실패할 수 있고, 그때도 부분 파일은 남기지 않습니다. 측정값·경로는 결과나 로그에 기록하지 않고 비교 결과 코드만 남깁니다.
- runtime archive(`acquire_runtime`)는 독립된 48 GiB 상한과 같은 여유 공간 규칙을 따릅니다. 작업 경로는 runtime → 모델의 모든 파일 순서로 확인합니다.
- M5 Max(2026-11-13) 실측: `Qwen3-1.7B-Q4_K_M.gguf`(ggml-org/Qwen3-1.7B-GGUF @ `daeb8e2d`, 1,282,439,264 bytes, Apache-2.0)를 임시 캐시에 `fetch-model`로 1회 시도에 받아 SHA-256 일치(최대 RSS 약 41 MB, 33초). 같은 요청에서 여유 공간을 512 MiB로 강제하면 필요량 2,356,181,088 bytes 미만이라 exit 2 `artifact_insufficient_storage`, 캐시 디렉터리는 비어 있었습니다. 받은 뒤 여유 공간을 0으로 강제해도 cache hit(attempts 0)였습니다. b12110 runtime은 `acquire_runtime`으로 받았고 `run`(context 2048, max_tokens 32, threads 8)은 exit 0 `succeeded`, 실제 context 2048로 문장을 생성했습니다. 1회 실행 값이며 다른 장비의 다운로드·실행이나 성능 benchmark를 뜻하지 않습니다. 검증 후 임시 디렉터리는 삭제했습니다.
- 같은 날 M5 Max에서 모델 staging을 다시 실측했습니다(1회씩, 다른 쓰기가 있는 volume이라 여유 공간 차이는 근사값). hard link: staging 0.695초(1.28 GB 전체 재해시와 runtime 추출 포함), 캐시 파일과 작업 파일이 같은 inode·`st_nlink=2`, staging 전후 여유 공간 감소 40.4 MiB(runtime 추출분), `run` exit 0 `succeeded`·context 2048. `os.link`를 EXDEV로 강제한 복사 fallback: 1.016초, 다른 inode·`st_nlink=1`, 감소 1,263.3 MiB, 같은 결과. 두 경우 모두 `cleanup` 후 캐시 파일 `st_nlink=1`로 남았습니다.

[M5 취득 증적](../docs/evidence/hw04/MODEL_CACHE_M5.json): 테스트 **55 passed**, Ruff 통과, upstream 고정 모델 **1,185,376 bytes** 다운로드·재사용, 실제 TLS의 응답 정지 중 SIGINT/SIGTERM 취소·빈 캐시 확인·재다운로드, 503 이후 재시도, 서버 종료 후 cache hit를 확인했습니다. 설치한 wheel에서 캐시 모델을 CPU 실행기에 전달해 실제 문장을 생성하고 cleanup 후 공통 캐시가 남는 것까지 검증했습니다. 이 결과는 다른 장비의 실제 다운로드/모델 실행이나 제품 서버 동의 통합 완료를 뜻하지 않습니다.

### 공통 실행 계약과 파일 경계

| API/상태 | 의미 |
| --- | --- |
| `LlamaRunner.start()` | 한 번만 시작. 승인·host/architecture·디스크 확인 후 runtime(+GPU 추가 압축 파일) private snapshot 검증·추출과 모델 link(또는 복사)·재해시, 실행 직전 모델 identity 확인 후 고정 argv로 실행 |
| `wait()` | `succeeded/failed/timed_out/stopped/cancelled/output_limit` 결과와 manifest 반환. 종료·자식 정리까지 기다림 |
| `stop()` / `cancel()` | 정지/취소 요청. 실행 전 호출하면 프로세스를 시작하지 않음. 완료 후 호출해도 결과를 바꾸지 않음 |
| `logs()` | private stdout/stderr 파일 경로. 사용자 프롬프트·모델 출력·로컬 경로가 있을 수 있어 원문 외부 공유 금지 |
| `close()` | 남은 실행 취소·회수. CLI Ctrl+C는 cancel/130, SIGTERM은 stop/143 |
| `cleanup` | 종료와 정리가 확인된 작업만 runtime/model/home/tmp 제거. 로그·manifest·사용자 추가 파일 보존 |

- 새 `cpu-run-*` 디렉터리를 작업마다 만듭니다. 입력 파일과 전역 Python/driver를 변경하지 않습니다(hard link도 원본의 bytes·권한을 바꾸지 않음). 성공 시 runtime을 보존하고, 실패·취소 시 작업 쪽 사본/link를 정리합니다. 재실행은 새 디렉터리를 사용합니다.
- runtime archive는 private snapshot으로 복사한 후 SHA-256·크기·압축 내용·바이너리 platform을 검사하고 **그 snapshot**만 추출합니다. `extractall`, shell, 임의 명령/추가 argv를 사용하지 않습니다. 내부 라이브러리 alias 외 경로 이탈·특수 파일·링크는 거부합니다.
- 모델은 같은 filesystem이면 hard link, 아니면 0400 private 복사본입니다. link는 원본과 inode를 공유하므로 복사본처럼 이후 원본 변경에서 격리되지 않습니다. 대신 (1) link 직후 (device, inode, size, mtime_ns)를 고정하고 그 파일 전체를 SHA-256으로 재계산하며(읽는 동안의 변경은 기존 `open_regular` identity 검사가 거부), (2) 이름 변경 후·프로세스 시작 직전·종료 후에 같은 identity를 다시 비교합니다. 시작 전 변경은 실행하지 않고 `staged_model_modified`, 종료 후 확인된 변경은 성공을 `failed`/`staged_model_modified`로 바꿉니다. ctime·link 수는 다른 작업의 link/cleanup으로도 바뀌므로 비교하지 않습니다. 크기·mtime을 그대로 둔 같은 사용자의 의도적 덮어쓰기는 이 stat 비교로 잡지 못하며, 이 실행기는 그런 프로세스를 막는 sandbox가 아닙니다.
- 지원 profile은 고정 llama.cpp **b12110 / `llama-completion`**입니다. CPU 요청은 `--device none`, GPU layers 0, op-offload 해제를, GPU 요청은 profile의 device와 GPU layers 999를 강제하고 로그로 전체 offload를 확인합니다. 둘 다 fit 해제, offline 모드입니다. HOME/TMP/cache를 작업 안에 두고 토큰·proxy·loader injection·사용자 LLAMA 옵션 환경 변수를 전달하지 않습니다(Linux GPU의 `LD_LIBRARY_PATH`는 이 작업이 푼 디렉터리만).
- prompt 형식(CPU·GPU 동일): 모델 GGUF에 `tokenizer.chat_template`가 있으면(GGUF metadata를 bounded read) 그 템플릿으로 사용자 한 턴을 만들어 실행합니다(`--conversation --single-turn --jinja`). 템플릿이 thinking 전환(`enable_thinking` 또는 `/no_think`)을 지원하면 `--system-prompt /no_think`로 추론 출력을 끕니다(b12110 `llama-completion`은 `enable_thinking=false`를 템플릿에 넘기지 못하고 `--reasoning off`/`--reasoning-budget 0`도 적용하지 않음을 실측). 템플릿이 없으면 기존처럼 `--no-conversation`으로 원문을 이어 씁니다. 선택한 방식은 manifest `prompt_format`에 기록하고, metadata를 읽을 수 없으면 실행하지 않습니다(`model_metadata_invalid`).
- context는 이 profile에서 256 이상·256 배수로 제한합니다. 요청한 context와 실제 `generate: n_ctx` 로그가 다르거나 확인되지 않으면 성공으로 기록하지 않습니다. batch/ubatch도 context와 512 중 작은 값으로 고정합니다.
- 토큰·thread·context·실행 timeout·합산 로그 크기는 요청에 묶이고 상한이 있습니다. timeout은 모델 subprocess 실행 구간이며 snapshot/추출은 별도 byte budget으로 제한합니다. OS 전체 메모리·CPU quota를 제공하는 sandbox는 아닙니다.
- Linux/macOS의 소유 process group에 TERM 후 KILL을 보내고 leader를 마지막에 회수합니다. 일부러 `setsid/setpgid`로 탈출하는 프로그램, 외부 SIGCHLD reaper, 악성 바이너리는 지원하지 않습니다. 실행 전 checksum 일치는 신뢰할 수 있는 배포 출처·라이선스 확인을 대신하지 않습니다.
- macOS는 zombie-only group에도 EPERM을 반환할 수 있어 bounded `/bin/ps` 상태 조회가 **살아 있는 멤버 없음**을 확인한 경우만 정리 완료로 취급합니다. 실제 권한 오류·불완전 조회는 실패입니다. 정리를 확인하지 못하면 runtime을 보존하고 수동 cleanup도 거부합니다.
- 실행 종료 후 사본 삭제가 실패하면 최초 `wait()`는 `runner_cleanup_failed` 코드의 예외를 발생시키고, 종료 상태·process 결과와 함께 `cleanup_confirmed=false`, `runtime_retained=true`, 종료 시각을 manifest에 저장합니다. 일부 디렉터리만 삭제됐을 수도 있어 잔여 파일 가능성을 보수적으로 표시합니다. 반복 `wait()`·`close()`는 그 결과를 유지하며 자동 삭제 재시도를 하지 않고, 수동 `cleanup`도 거부합니다. 실패·취소·context 불일치의 삭제 실패 회귀를 포함한 parent 테스트 **28 passed**로 확인했습니다.
- 종료 manifest 저장 자체가 실패하면(예: 디스크 부족) `wait()`는 `OSError`를 그대로 올리고, 다음 `wait()`·`close()`가 같은 종료 결과의 저장을 다시 시도합니다. 메모리의 종료 시각을 디스크 증적으로 간주하지 않습니다. 저장이 끝내 실패하면 디스크 manifest는 `running`으로 남고 수동 `cleanup`은 계속 거부되며, CLI는 `runner_io_failed`를 한 번만 보고하고 exit 1로 끝납니다. 재시도 성공·지속 실패 회귀 3건을 포함한 runner 관련 3개 파일은 **129 passed**입니다.
- native Windows는 descendant containment 구현 전 `unsupported_process_platform`으로 실행 전 거부합니다. WSL/Linux는 별도 Linux 경로이며 Windows native 지원과 혼동하지 않습니다. Linux CPU 경로는 아래 Spark·WSL2 실장비에서 실행했고, MLX/CUDA/AMD 가속은 검증에 포함되지 않았습니다.

### M5 실제 검증과 미완료 범위

[정제된 실행 기록](../docs/evidence/hw04/M5_MAX.json)에 입력·소스 hash, 실제 생성 문장, CPU buffer/offload 로그, 종료 결과를 기록했습니다.

- runner 관련 3개 파일 **122 passed** 후 정리 실패 경계 회귀를 추가하고, 영향받은 parent 테스트 **25 passed**를 확인했습니다. 최종 고정 Ruff 0.14.4도 통과했습니다.
- 실제 M5 Max에서 CPU 추론 성공, `offloaded 0/6`, CPU model/KV/compute buffer 확인. 16-token 설정이며 이는 모델 품질/성능 benchmark가 아닙니다.
- 초기 smoke에서 context 128이 실제 256으로 보정되는 현상을 발견해 입력 경계와 실제 context 대조를 추가했습니다. 최종 실행은 요청/관측 모두 256입니다.
- 실제 실행 중 Ctrl+C → cancelled/130, SIGTERM → stopped/143; runtime/model 사본 제거 확인.
- wheel을 별도 venv에 설치해 동일 입력 재실행·동일 생성문, 새 작업 디렉터리 확인. cleanup 후 runtime/model 제거와 manifest/log 보존 확인.
- manifest의 `server_consent_verified=false`, `hardware_report_updated=false`는 유지합니다. 프로세스 성공을 HW-01 전체나 다른 모델·설정의 PASSED로 자동 승격하지 않습니다.

### Linux 실장비 검증 (DGX Spark aarch64 · WSL2 x86_64)

2026-11-13, 소스 `2baee1d`를 두 장비의 임시 디렉터리에 올려 실행한 결과입니다. [정제된 기록](../docs/evidence/hw04/REMOTE_LINUX.json)과 입력 [arm64 요청](examples/cpu-smoke-b12110-linux-arm64.json)·[x64 요청](examples/cpu-smoke-b12110-linux-x64.json)을 함께 보관합니다.

| 항목 | DGX Spark (Linux aarch64, Python 3.13.16) | WSL2 (Linux x86_64, Python 3.10.12) |
| --- | --- | --- |
| `agent/tests tests` | 1,233 passed | 1,233 passed |
| `fetch-model` | 1회 시도로 1,185,376 bytes, SHA-256 일치. 재호출은 cache hit·network attempts 0 | 동일 |
| 잘못된 승인 digest | exit 2 `development_approval_mismatch`, 작업 디렉터리 미생성 | 동일 |
| `run` | exit 0 `succeeded`, context 256, `offloaded 0/6 layers`, CPU backend `armv8.6_2` | exit 0 `succeeded`, context 256, `offloaded 0/6 layers`, CPU backend `zen4` |
| Ctrl+C / SIGTERM | 130 `cancelled` / 143 `stopped`, runtime·model 사본 제거, 잔여 프로세스 없음 | 동일 |
| `cleanup` | runtime·model 제거, manifest·로그·공통 캐시 보존 | 동일 |

- runtime archive는 upstream b12110의 `ubuntu-arm64`·`ubuntu-x64` 배포 파일이며 SHA-256 확인 후 올렸습니다. 모델은 각 장비에서 `fetch-model`이 직접 내려받았습니다.
- 세 장비(M5·Spark·WSL2) 모두 같은 seed에서 같은 16-token 문장을 생성했습니다. CI 전용 260K 모델의 동작 확인이며 품질·성능 benchmark가 아닙니다.
- 의존성은 임시 venv에만 설치했고 검증 후 임시 디렉터리를 삭제했습니다. 드라이버·시스템 패키지·전역 Python은 변경하지 않았습니다.
- 이 결과는 CPU 경로만 해당합니다. Spark의 CUDA, WSL의 AMD ROCm/Vulkan, 학습, gated 모델, 서버 동의 연동은 실행하지 않았고 `server_consent_verified=false`를 유지합니다.

### GPU 실행 (Metal · CUDA · Vulkan)

GPU profile은 `development-gpu-run-v1` 요청(`agent/examples/gpu-smoke-b12110-*.json`, 모델 Qwen3-0.6B Q8_0)으로 같은 개발 CLI에서 실행합니다. CUDA 요청은 `runtime_extras`(cudart·cuBLAS 압축 파일)마다 `--runtime-extra <archive>`를 순서대로 줍니다.

```sh
agent/.venv/bin/llm-compass-runner fetch-model --request agent/examples/gpu-smoke-b12110-macos-arm64-metal.json \
  --cache artifacts/models --approve-development-digest "$REVIEWED_DIGEST" --timeout 900
agent/.venv/bin/llm-compass-runner run --request agent/examples/gpu-smoke-b12110-macos-arm64-metal.json \
  --runtime "$RUNTIME_ARCHIVE" --model "$MODEL_GGUF" --workspace artifacts/runner \
  --approve-development-digest "$REVIEWED_DIGEST"
# CUDA: ... --runtime "$CUDA_ARCHIVE" --runtime-extra "$CUDART_ARCHIVE" ...
```

2026-11-14 M5 Max 실측([정제된 기록](../docs/evidence/hw04/GPU_M5_MAX_METAL.json)): Metal profile 개발 실행과 실제 `JobWorker` 경로(v2 lease → 자체 Metal 재검사 → HTTPS·SHA-256 캐시 취득 → `gpu-run-*` 실행 → 결과 업로드 → 정리) 모두 `using device MTL0 (Apple M5 Max)`, `offloaded 29/29 layers to GPU`, context 1024, exit 0 `succeeded`. 같은 프롬프트·seed·256 token에서 생성 속도는 Metal 394.27 tok/s(job 경로 317.11), CPU runner(18 threads) 57.97 tok/s로 약 6.8배였습니다. CPU 측정 중 다른 장기 CPU 측정이 같은 장비에서 돌고 있었으므로 CPU 값은 경합 상태이며, 각 1회 측정이라 benchmark가 아닙니다. CUDA·Vulkan profile은 이 장비에서 실행할 수 없어 실제 GPU 실행은 미검증이고 `verified`는 비어 있습니다(압축 파일 다운로드·SHA-256·안전 추출·entrypoint·라이브러리 헤더 검사는 실측).

REC-06 catalog/license 정책, 제품 plan/동일 hash·명시적 동의 결합, runtime·분할 모델 다운로드·gated secret·학습 dataset, MLX/CUDA/AMD adapter, native Windows 실행, REC-08 선택 및 HW-05 통합은 남아 있습니다. HW-04 전체 완료 체크와 #15 종료는 하지 않습니다. build source revision은 고정했지만 upstream 사전 빌드의 전체 CMake 옵션은 확인하지 못해 `build.options=null`로 보존합니다.

## 테스트와 실제 검증

```sh
agent/.venv/bin/python -m pip install -r agent/requirements-test.txt -e './agent[test]'
agent/.venv/bin/python -m pytest agent/tests tests -q
agent/.venv/bin/python -m ruff check agent/src agent/tests
agent/.venv/bin/python tools/check_hardware_semantics.py artifacts/hardware/report.json
```

테스트는 플랫폼별 Fastfetch/API fixture와 실제 child extractor 코드의 격리 실행으로 Draft 2020-12 스키마(날짜·URI format 포함), 의미 검사, cgroup 경계, 동명 GPU 매칭 거부, 메모리 타입/단위, runtime 부재와 실패의 구분, 원자적 저장과 개인정보 제외를 검사합니다. 기본 설치의 외부 의존성은 psutil 하나이며 nvidia/plan extra는 별도 선택입니다. pytest·jsonschema·packaging·Ruff는 테스트 의존성으로 `requirements-test.txt`에 Python/OS marker와 함께 고정했습니다.

플랫폼 fixture는 Apple, Linux/Windows NVIDIA, ARM64 Spark, WSL AMD iGPU, Linux AMD dGPU, Intel, CPU-only 입력을 포함합니다. **fixture 성공은 실제 GPU/드라이버 검증이 아닙니다.** [M5 Max 기록](../docs/evidence/hw02/M5_MAX.ko.md)과 [Spark·WSL2 기록](../docs/evidence/hw02/REMOTE.ko.md)에 revision별 결과를 분리했습니다. 2026-11-11 KST에는 두 원격 장비에서 가용 RAM, 실제 CLI 3회, 네 종류 오류 smoke 및 각각 583개 테스트를 확인했습니다. Spark의 NVML 메모리 API는 NotSupported, WSL의 AMD SMI는 미설치였으므로 GPU 메모리 조회 성공으로 기록하지 않습니다.

`agent-test.yml`은 Linux·macOS·Windows의 Python 3.13에서 감지기·HW-01 테스트와 lint를 실행하도록 구성합니다. 실제 GPU나 Fastfetch 설치가 없는 runner에서도 fixture/오류 테스트가 돌아갑니다. 실제 GPU 감지 smoke와 모델 추론/학습 smoke는 별도 증거입니다.

HW-03 변경에서 실제 수행한 검증:

- `agent/tests tests recommendation/tests`: **1,055 passed, 89 subtests passed**. `agent/src agent/tests` Ruff 통과. 대안 대상 충돌, 파일 변조·누락·IO 한도, wheel metadata/marker/RECORD, OCI graph/platform, archive/link 경계 회귀 포함.
- wheel을 빌드해 별도 환경에 설치한 뒤 CPU/MLX/CUDA 합성 입력으로 `plan`→`check-plan` 실행. 변조·만료·placeholder·개행 ID·부정 registry·과대 태그 거부, 4 MiB 초과 출력의 기존 파일 보존, Python 3.12 symlink-loop 오류 비노출 확인.
- 세 preview를 고정 BE 코드의 `PlanCreate` 검증과 `plan_digest`로 비교해 일치 확인. HTTP 등록·서버 동의·실제 설치 검증은 아님.
- 신선한 **실제 M5 보고서 + 합성 추천/카탈로그**에서는 runtime/device binding과 GPU 할당 상한 누락을 `needs_information`으로 반환. 설치 단계는 생성되지 않았고, unknown을 임의의 용량·지원 판정으로 바꾸지 않음.
- 갱신 wheel을 별도 환경에 설치해 합성 파일의 `plan`→검토 digest 결합 `preflight`를 실제 CLI로 실행. 정상 exit 0, 1-byte 검사 한도·변조 exit 2, `--force` artifact 덮어쓰기 거부와 원본 보존 확인.
- **실제 공개 파일:** llama.cpp [b12110](https://github.com/ggml-org/llama.cpp/releases/tag/b12110)의 macOS ARM64·Ubuntu x64·Windows CPU x64 archive를 GitHub asset SHA-256과 대조한 뒤 설치된 검사기로 inventory·payload 크기·binary platform을 확인. macOS/Linux의 정상 라이브러리 alias도 검사. Windows/Linux 파일을 M5에서 검사한 것이지 해당 OS에서 실행한 결과가 아님.
- `ggml-org/models` revision `96f460f9c1e2ca43d0adc1c682b832525a2c0ea3`의 `tinyllamas/stories260K.gguf` 실제 1,185,376 bytes와 SHA-256 `270cba1bd5109f42d03350f60406024560464db173c0e387d91f0426d3bd256d`, header 확인. upstream이 **CI용·production 사용 금지**로 명시한 검사 샘플이며 추천/배포 승인 아님.
- 새 실제 M5 보고서 + 합성 카탈로그의 `preflight`에서도 memory budget/runtime-device binding/allocation limit 누락을 유지하고 `needs_information` 반환. 이번 Spark·WSL SSH는 각각 20초 시간 초과하여 HW-03 원격 실행 검증에 포함하지 않음.
- Windows CI가 드러낸 `stat`/`fstat`의 `ctime` 의미 차이를 수정했습니다([CPython upstream 이슈](https://github.com/python/cpython/issues/157671)). 경로와 descriptor의 inode/size/mtime은 서로 비교하고, ctime은 각각 같은 API의 검사 전후 값으로 비교하여 변경 감지를 유지합니다. 검사 전에 수정된 정상 파일과 검사 중 변조를 구분하는 회귀 검사 포함.
- ZIP 경로 검사는 정규화된 이름뿐 아니라 원본 member 이름에도 적용합니다. Windows ZIP writer가 역슬래시를 자동 변환해 악성 경로 fixture를 정상화하던 문제도 수정하여 동일한 wire 입력을 모든 OS에서 검사합니다.

공개 MLX wheel/실제 전체 model snapshot·CUDA OCI image의 실물 검사는 아직 수행하지 않았으며 해당 파서는 합성 fixture 검증입니다. 위 결과는 설치·GPU 접근·추론·학습·서버 동의 API 통합 성공이 아닙니다. 독립 코드/아키텍처 리뷰 도구가 결과를 반환하지 못했으므로 이를 리뷰 승인으로 기록하지 않으며 PR은 Draft로 유지합니다.

### Windows `WIN32_NT` OS 판정 보정

[#37의 Windows 실장비 제보](https://github.com/eouya2/local-llm-compass/pull/37#issuecomment-6785243898)에 따라 `Kernel.name="WIN32_NT"`를 Windows로 인식합니다. `OS.id="Windows 11"`·`idLike="Windows"`·`name="Windows"` 조합에서도 OS fact의 근거는 `fastfetch-kernel`입니다. 문자열 접두사나 CPU/GPU 제조사로 OS를 추정하지 않으며 알 수 없는 kernel 이름은 계속 unknown으로 남깁니다.

제보된 Ryzen 7 7800X3D + AMD Radeon Graphics + RTX 4080 SUPER는 **한 보고서 안의 CPU와 두 GPU**로 보존합니다. 제보 필드를 재구성한 합성 회귀 입력으로 OS/출처·두 GPU vendor·미확인 allocation limit 보존을 검사했습니다. 이는 해당 Windows 장비의 수정 후 실측이 아니며, VRAM·추론 성공 증거로 사용하지 않습니다.

보정 후 로컬 `agent/tests tests`는 **585 passed, 69 subtests passed**, Ruff 통과했습니다. 재구성 Windows 입력을 실제 `detect --inventory-only` CLI에 전달해 exit 0·`os=windows`를 확인했고, 실제 M5의 같은 명령도 exit 0·`os=macos`였습니다. 두 결과는 HW-01 의미 검사를 통과했습니다. Windows 실장비 재검증은 제보자에게 요청합니다. 별도의 `llama-cli command_unavailable` 오류는 OS 판정과 독립적이며, runtime 설치나 실행 성공으로 바꾸지 않습니다.

### 로컬 온보딩 검증

- M5 Max에서 실제 Fastfetch 2.61.0/psutil 7.2.2로 `doctor`: ready/exit 0. 없는 Fastfetch 경로는 blocked/exit 2이며 경로를 출력하지 않음. GPU/모델 실행 검증은 아님.
- 고정 의존성 Python 3.13/pytest 8.4.2의 agent + HW-01 검사 768개 통과 후, interval 경계 6개를 추가한 session 검사 11개 통과. Ruff 0.14.4 통과.
- 실제 미수정 BE-05 Uvicorn에 CLI로 연결: enrollment 501을 `not_implemented`, exit 2로 보존하며 connected를 출력하지 않음. DB/제품 인증 성공은 아님.
- 실제 loopback HTTP fixture에서 등록/heartbeat/폐기/만료/redirect/비정상 응답/크기·시간 제한을 검증. CLI `--once`와 SIGTERM 종료도 확인했으며 fixture 신원은 제품 신원이 아님.
- `doctor`와 실제 서버 거부 출력의 JSON Schema/date-time format 검사 통과. 최신 native Windows/Spark/WSL의 신규 연결 기능 실측, 실제 HTTPS 배포·인증·재연결/등록 폐기 통합은 미검증입니다.
- 소스 경로 없이 별도 venv에 빌드한 wheel을 설치하여 `doctor` ready와 실제 BE 501 거부를 재확인했습니다. wheel에는 Python/Fastfetch가 포함되지 않으므로 사용자용 통합 설치 파일과는 다릅니다.
- 2026-11-13 진단(D3): BE `feature/9-job-control` `62fbebd`를 임시 디렉터리에 풀어 Python 3.13.13(uv) venv, 일회용 `postgres:17-alpine`(127.0.0.1, 임시 비밀번호), `alembic upgrade head`(`0004_runner_lease_gate`)로 실행했습니다. 주입은 두 가지뿐입니다: `users`에 소유자 1행 SQL 삽입, 그리고 BE `tests/test_runner_lifecycle_database.py`와 같은 `app.dependency_overrides[catalog.verified_principal]`(고정 소유자 Bearer만 테스트 Principal, runner token은 실제 검증기). 정책은 위 로컬 검증값, Fernet 키는 임시값입니다.
  - 실제 CLI `connect`(Fastfetch 2.61.0, 주기 3초): enrollment·heartbeat 200, 진단 생성 202 → 다음 주기 목록 200 → `running` 200 → capabilities 201. DB는 진단 `succeeded`, 보고서 1행(HW-01 0.1.0 `observation`, 업로드한 runner_id, 약 15 KB), host `online`·`latest_report_id` 일치, runner idempotency 기록 2건 `complete`였고 소유자 조회 200입니다.
  - 연결 전에 쌓인 `queued` 진단은 새 runner의 첫 주기에 201로 처리했습니다. 연결 중 소유자 폐기 200 → 다음 heartbeat 401 → `auth_required`, exit 2.
  - version 거부: 같은 client/session 코드에 실제 감지 결과의 `schema_version`만 `0.2.0`으로 바꾼 개발용 driver → capabilities 400 → `failed` 200, DB `failed`/`REPORT_REJECTED`, 보고서 추가 없음. BE vendored HW-01 schema가 `0.1.0` 고정이므로 D7(#53) 병합 시 BE vendor 갱신이 먼저 필요합니다.
  - 로그에서 secret/token 문자열 미검출, 컨테이너·임시 디렉터리 삭제. HTTPS, 제품 사용자 인증, Windows/Linux 실장비 진단은 미검증입니다.
- 2026-11-13: 등록·heartbeat를 구현한 BE #47 `88c1ad2`(로컬 Uvicorn + 일회용 PostgreSQL 16.2)에 이 client를 연결해 등록·heartbeat 성공과 호스트 `online`, 같은 secret 재사용 401, 연결 중 폐기 시 401·`offline`을 확인했습니다. 사용자 신원은 테스트용 주입이었으므로 제품 인증 완료가 아닙니다.

## Linux/WSL NVIDIA 외장 GPU 제품 학습

`pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64`는 `Configuration.backend=pytorch`,
`runtime.name=pytorch`, `runtime.backend=cuda`로 구분합니다. 기존 llama.cpp CUDA 추론이나
Apple MLX 요청을 재사용하는 척하지 않습니다. 검증된 CPython 3.13.18 archive와 전체 wheel을
사용자 작업 디렉터리에 취득하고 해시·RECORD·Linux ABI·ELF 의존성을 검사한 뒤, 해당 인터프리터에
`pip --isolated --no-index --no-deps --require-hashes`로 설치합니다. 시스템 Python·apt·드라이버는 변경하지 않습니다.
PyTorch는 BSD-3-Clause이고 NVIDIA CUDA 라이브러리와 bitsandbytes 등은 각 배포물의 별도 라이선스를 따릅니다.
OS 기본 ABI인 glibc 2.28 이상, `libstdc++.so.6`, `libgcc_s.so.1`, `libz.so.1`은 현재 Linux/WSL에 있어야 합니다. 시스템 패키지를 자동 설치하지 않으며 MPI·RDMA/GPUDirect Storage는 이 단일 GPU 학습 프로필의 범위가 아닙니다.

이 고정 profile은 `cuda-training-runtime-projection-v1` 단일 GPU runtime projection도 동의 대상에 포함합니다.
정확한 CPython archive에서 Tcl/Tk·tkinter 관련 data, headless 학습에서 쓰지 않는 고정 `python/share/terminfo` subtree,
**실물에서 확인한 pip distlib Windows launcher 6개**를
제외하고, setuptools 84.2.1의 확인된 Windows launcher 8개 및 wheel의 사용하지 않는 CUDA/ROCm/XPU variant와
외부 MPI/PMIx/InfiniBand/libfabric/UCX가 필요한 선택 NVSHMEM plugin과 GPUDirect Storage의 `libcufile_rdma.so.1`만 정확한 source/member 소유권으로 제외합니다.
bitsandbytes CUDA130(MIT)·functorch(BSD)의 **두 RUNPATH 슬롯만** private 설치본에서 안전한 `$ORIGIN` 경로로
축소하고 license notice와 전후 파생 해시를 기록합니다. **NVIDIA cuSPARSELt 바이너리는 변경하지 않습니다.**
해당 고정 파일의 `$ORIGIN:` trailing-empty 검색만 metadata view에서 제외하되, 실제 framework child는
소유자 전용의 비어 있는 `0500` 디렉터리에서 실행합니다. 시작 직전에 경로·소유권·권한·빈 상태를 다시 검증하며,
모든 입출력 경로는 절대 경로이고 로그는 별도의 writable job 디렉터리에 보존합니다.
원본 archive/wheel·전체 entry 크기·총 비압축 payload·RECORD 검증은 유지합니다. 수정된 설치본은 원본 RECORD와
같다고 주장하지 않고 별도 전후 파일 해시를 기록합니다. 제외 목록과 재작성 규칙은 공통 bundle checksum에 결합됩니다.
기본 MLX/다른 runtime의 경로 허용 규칙은 바꾸지 않으며 호스트 CUDA toolkit·현재 디렉터리 의존성을 허용하지 않습니다.

지원 범위는 Linux x86_64의 native_host/WSL, NVIDIA 드라이버 580.65.06 이상,
compute capability 8.0 이상 및 실제 BF16 지원입니다. Qwen3-0.6B의 고정 비양자화 safetensors snapshot을
기반으로 LoRA는 BF16, QLoRA는 NF4 이중 양자화/BF16 연산을 사용합니다. profile v1 recipe는
q_proj/v_proj, 마지막 8개 layer, rank 8, alpha 16, dropout 0, AdamW learning rate 5e-4,
batch 2, sequence 512, 120 iterations, seed 1입니다. 같은 non-thinking prompt를 greedy 최대 128 token으로
학습 전후 평가하며, 저장 adapter를 **신선한 동일 정밀도 base**에 다시 로드해 출력 일치를 검증합니다.
평가 데이터는 학습 사실 암기 데모이며 일반화 성능 검증이 아닙니다.

완전한 dataset/model/runtime lease는 별도 CUDA 학습 요청으로 인가하고, dataset 파일은 기존 runner channel의
grant와 SHA-256을 재검증합니다. 오프라인 설치 중에도 취소·lease loss가 동일 process group에 전달됩니다.
설치·학습·평가·reload는 하나의 timeout을 공유하고, 종료 후 전용 runtime/model/data를 정리합니다.
CUDA allocated/reserved peak와 host RSS를 구분하며 파일별 adapter checksum을 결과에 기록합니다.
CUDA의 `TrainingMetrics.peak_memory_bytes`는 `torch.cuda.max_memory_reserved()`이고 측정 JSON의
`memory_metric`은 `pytorch_cuda_max_memory_reserved`입니다. 이는 **Torch allocator reserved peak**이지
비-Torch 할당이나 다른 process까지 포함한 전체 장치 VRAM peak가 아닙니다. 기존 20%/512 MiB headroom은
보수적 admission 정책이며 별도로 측정한 물리 메모리 peak로 표현하지 않습니다.

실제 대상 장비에서 다음 도구가 **제품과 같은 snapshot·recipe 검증·캐시·staging·runner**로 실행합니다.
별도 Torch 수동 설치나 이미지 변경은 필요하지 않습니다. 현재 checkout의 agent와 `plan` 의존성을 설치한 Python(`pip install -e './agent[plan]'`)을 사용합니다.
작업 디렉터리와 출력 상위 디렉터리는 미리 준비해야 하며 출력은 기존 파일을 덮어쓰지 않습니다.
최대 다운로드 bytes(현재 CPython·전체 wheel·모델 합계 약 4.42 GB)를 출력하고 `--yes`로 로컬 실행을
명시적으로 승인해야 취득을 시작합니다. 캐시에 있는 파일도 재검증하므로 실제 네트워크 전송량은 더 적을 수 있습니다.
요청은 `local-cuda-training-measurement-run-v1`, scope는 `local_measurement`이며,
실제 서버 job lease와 별개입니다. 서버 lease를 만들어 가장하지 않고 manifest authorization은
`explicit_local_measurement_approval`, 결과의 `server_consent_verified`는 항상 `false`입니다.

```sh
python tools/measure_cuda_training_product.py --workspace /private/compass-work \
  --workload lora --output /private/evidence/lora.json --yes
python tools/measure_cuda_training_product.py --workspace /private/compass-work \
  --workload qlora --output /private/evidence/qlora.json --yes
```

성공 시 measurement JSON, 같은 이름의 `-hardware.json`, 실제 `-adapters/`를 보존합니다.
measurement는 전체 runtime bundle(주 archive + 모든 wheel + recipe profile ID), 모델·dataset revision/checksum,
정확한 Configuration, CPU/GPU/driver/context, 전용 VRAM에 결합합니다. 그런 실측이 없으면
제품 후보는 `training_not_measured`이며, 추론 성공이나 Spark 공유 메모리/RSS를 대신 사용하지 않습니다.
현재 개발 호스트에서 해당 NVIDIA 학습을 실행했다는 주장은 하지 않습니다. Linux/WSL 실장비에서
두 workload의 학습·평가·reload, 취소·timeout·lease-loss 정리를 확인하는 것이 PR의 남은 실장비 검증 조건입니다.
과거 Spark의 별도 `cuda_training_child.py`와 측정 도구는 역사적 환경 고정을 그대로 보존합니다.

## 이후 연결

HW-01은 #35, HW-02 감지기는 #37, HW-03 로컬 계획은 #44, agent 연결 client는 #46으로 develop에 병합됐습니다. 진단 조회·보고서 업로드는 위 D3 경로로 BE 스택에 실제 연결했지만, #13 전체 완료에는 제품 사용자 인증 위에서의 등록·heartbeat·disconnect/lifecycle 통합이 남습니다. HW-03은 로컬 생성기를 제공하지만 전체 manifest/target을 결합한 서버 동의와 REC-06 실데이터 연결은 미완료입니다. HW-04는 위 개발용 CPU 경로만 실측했으며, 제품 설치·모델 실행·전체 HW-05 완료로 대신하지 않습니다.

## 변환 근거

Fastfetch **2.61.0 tag**의 [고정 stdin 설정 처리](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/fastfetch.c), [CPU JSON](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/modules/cpu/cpu.c), [메모리 JSON](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/modules/memory/memory.c), [GPU 설정](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/modules/gpu/gpu.c)을 기준으로 구현했습니다. [Apple Metal 수집](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/detection/gpu/gpu_apple.m), [Linux GPU 수집](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/detection/gpu/gpu_linux.c), [WSL GPU 수집](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/detection/gpu/gpu_wsl.c)의 값 의미와 부분 실패 때문에 GPU 메모리·완전한 장치 열거를 확정하지 않습니다. [Linux 메모리 수집](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/detection/memory/memory_linux.c)은 cgroup 자원 한도의 별도 측정을 대신하지 않습니다.
