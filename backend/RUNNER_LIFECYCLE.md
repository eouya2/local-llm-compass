# 호스트·runner 등록 및 연결

Refs #9, #13. BE-04의 host/agent/worker 인증과 heartbeat 범위입니다. 사용자 로그인과 추천·작업 실행 API는 별도 작업입니다.

| 요청 | 인증 및 동작 |
| --- | --- |
| `GET /api/v1/me`, `POST /api/v1/hosts` | 검증된 활성 사용자와 서버가 정하는 소유자 |
| `GET /api/v1/hosts`, `GET /api/v1/hosts/{host_id}` | 소유 host의 연결 상태와 최신 보고서 ID |
| `POST /api/v1/hosts/{host_id}/runners` | 소유자가 agent 또는 worker를 등록하고 만료가 있는 일회용 secret을 받음 |
| `POST /api/v1/runners/{runner_id}/enrollment` | 경로의 runner에 묶인 secret을 한 번 소비해 scoped Bearer 발급 |
| `POST /api/v1/runners/{runner_id}/heartbeat` | 해당 runner의 유효 Bearer로 `last_seen_at`과 현재 access credential 만료를 갱신하고 `credential_expires_at` 반환 |
| `POST /api/v1/runners/{runner_id}/revoke` | 소유자가 runner를 폐기하고 DB trigger로 credential과 lease를 해제 |

설치 계획·진단 API도 발급된 agent Bearer의 소유자와 host 범위를 확인합니다. 토큰은 256비트 난수에 용도별 접두사를 붙여 생성합니다. credential 테이블에는 SHA-256 해시만 보관합니다. 사용자 토큰 검증 위치는 `catalog.verified_principal`이며 사용자 발급자 연동 전까지 미검증 사용자 Bearer에 501을 반환합니다.

등록·heartbeat·폐기는 기존 Idempotency-Key 저장을 사용합니다. 등록 응답은 기존 Fernet 키로 암호화하며, 사용·만료·폐기된 등록 정보는 같은 키로도 반환하지 않습니다. enrollment는 DB transaction 안에서 secret 소비, runner 상태 변경과 access credential 발급을 함께 수행합니다. 다른 runner의 경로, 만료·사용·폐기된 secret은 같은 401 응답을 사용합니다. heartbeat 재생은 이전 응답만 반환하며 마지막 접속 시각이나 credential 만료를 다시 연장하지 않습니다. 새 heartbeat만 현재 유효한 같은 scoped token의 만료를 `max(기존 만료, 서버 현재 시각 + access TTL)`로 연장합니다. 만료·폐기된 토큰은 되살리지 않습니다.

## 설정과 인계

- `RUNNER_LIFECYCLE_POLICY`에 양의 정수인 `enrollment_ttl_seconds`, `access_ttl_seconds`, `offline_after_seconds`를 JSON으로 설정합니다. 설정이 없으면 정책이 필요한 요청은 501, 잘못된 정책은 503을 반환합니다.
- `DATABASE_URL`은 현재 Alembic head의 PostgreSQL을 가리킵니다. 기존 `CATALOG_DATA_KEYS`, `CATALOG_ACTIVE_KEY_VERSION`을 POST 응답 재생에 사용합니다. `0012_credential_renewal`은 유효한 access credential의 단조 만료 연장만 허용하고 enrollment 연장·만료 부활·폐기 취소를 차단합니다.
- 연결 상태는 server DB 기준입니다. 신선한 heartbeat와 유효한 credential을 가진 host agent가 있으면 `online`, heartbeat 이력은 있으나 해당 조건을 충족하지 않으면 `offline`, 이력이 없으면 `never_connected`입니다. worker의 heartbeat는 runner에 저장됩니다. 연결 상태 조회와 작업 중지 확인은 별도입니다.
- 개발 검증에서는 HW #46의 `connect`를 로컬 HTTP 테스트에서 사용합니다. 운영에서는 trusted HTTPS origin, 운영 정책의 heartbeat 주기·만료·재등록 절차, 등록 응답의 암호화 보존 기간과 만료 레코드 정리를 HW·INF와 맞춥니다. 브라우저는 백엔드의 host 상태를 조회합니다. 별도 도구 준비 상태 전달은 FE·HW와 협의합니다.

아래 값은 로컬 검증용이며 운영 배포값은 팀에서 확인해야 합니다.

```json
{"enrollment_ttl_seconds":600,"access_ttl_seconds":3600,"offline_after_seconds":60}
```

`tests/test_runner_lifecycle_database.py`는 실제 PostgreSQL에서 소유권, 등록 경쟁, 만료, 재생, heartbeat와 폐기를 검증합니다. 사용자 로그인 대신 테스트에서만 사용자 Principal을 주입하고, agent 토큰은 등록 API가 발급한 값을 실제 검증기에 전달합니다.

## 한 명령 설치 (C14)

소유자는 `POST /api/v1/hosts/{host_id}/install-command`에 `{}`와 `Idempotency-Key`를 보냅니다. 201 응답의 `install_code`는 10분·1회용이며 `commands.{macos,linux,wsl}`, 상대 경로 `downloads.{macos,linux,wsl}`, `limitations`가 함께 반환됩니다. 명령과 다운로드 파일에는 비밀이 없으며 터미널 숨김 입력으로 코드를 받습니다. 코드를 query에 넣는 설치 URL은 거부합니다. `POST /api/v1/agent/install-exchange` 본문의 코드 소비와 enrollment 발급은 DB transaction 안에서 수행합니다. 다운로드·교환 응답은 no-store이며 코드·토큰을 접근 로그/argv에 넣지 않습니다.

Compose 빌드는 agent 소스 wheel과 고정 의존성 closure를 API 이미지에 포함합니다. `scripts/build-agent-install.py`가 CPython 3.13용 4개 플랫폼 wheel 목록/sha256을 만듭니다. 설치기는 `backend/agent-runtime-pins.json`의 python-build-standalone 3.13.18(20261110) 및 제공 wheel의 SHA-256을 확인하고, `~/.local/share/llm-compass/agent`의 독립 Python·venv·작업 공간만 만듭니다. Apple arm64 Python pin은 MLX runtime profile과 같습니다. 시스템 Python/패키지/드라이버 변경과 관리자 권한은 없습니다. 기존 불완전 디렉터리는 삭제하지 않고 중지하며 설치 실패 때 자신이 새로 만든 root/stage만 정리합니다.

`AGENT_INSTALL_ORIGIN`은 운영자가 고정하는 신뢰 origin입니다(Compose는 `http://127.0.0.1:${WEB_PORT}`). request Host/forwarded header를 신뢰하지 않습니다. HTTP는 literal loopback에만 허용하며 URL 사용자정보·query·fragment·셸문자는 거부합니다. 서버 다운로드/교환은 redirect를 따르지 않습니다. 공식 GitHub 런타임 다운로드만 HTTPS redirect를 허용하고 고정 sha256을 확인합니다.

`llm-compass-agent service --config <private-file>`은 명시적으로 허용한 사용자 전용 0600 credential을 재개합니다. 유효한 heartbeat 응답의 `credential_expires_at`을 적용하며, 저장된 만료가 남은 TTL의 절반 이내로 다가오면 원자적으로 파일을 갱신합니다. 무응답 상태로 만료됐거나 폐기된 토큰은 갱신하지 않으며 소유자가 새 코드로 재연결해야 합니다. API와 agent는 이 heartbeat 계약을 지원하는 같은 revision으로 배포합니다. macOS는 launchd, Linux/WSL은 실행 가능한 systemd --user, 없으면 세션 한정 백그라운드 프로세스를 사용합니다. 로그인/재부팅 이후 지속 연결이나 무기한 자동 재연결을 보장하지 않습니다. 브라우저는 셸을 실행할 수 없고 macOS 다운로드에는 실행 권한/Gatekeeper 승인이 필요할 수 있습니다. Windows native/musl Linux는 지원하지 않습니다.

서비스는 일시적 실패(timeout, 연결 끊김, 5xx — API가 멈춘 동안 web proxy의 502/503/504 포함)에서 종료하지 않고 같은 credential로 1초부터 두 배씩 최대 60초 간격으로 heartbeat를 다시 보냅니다(성공하면 간격을 처음으로 되돌림). 대기 시간은 agent가 가진 credential 만료를 넘지 않으며, 일시적 실패는 credential을 지우거나 연장하지 않습니다. 성공한 heartbeat만 기존 규칙대로 만료를 연장하고 파일을 갱신합니다. 401·`credential_expired`·폐기(`runner_revoked`)·비활성·다른 4xx·redirect·TLS 오류는 재시도하지 않고 서비스를 종료하며, agent는 스스로 다시 등록하지 않습니다(소유자가 새 설치 명령으로 재연결). 서버가 멈춘 동안 host는 `offline_after_seconds` 뒤 `offline`이 되고, 재연결 heartbeat가 수락되면 다시 `online`입니다. 실행 중이던 작업은 재연결 중에도 계속 실행되고 lease를 따로 갱신합니다. 끊김이 lease TTL(`offline_after_seconds`)보다 길면 작업은 `timed_out`이 되고, agent가 실행을 멈춘 뒤 [만료 뒤 중지 확인](JOB_CONTROL.md#만료-뒤-중지-확인-late-stop-confirmation)을 보내 재시도를 열어 줍니다. 실기 검증 기록은 `docs/evidence/hw04/RESILIENCE_M5.json`입니다.

`GET /api/v1/hosts/{host_id}`의 `connection == "online"`만 연결 성공의 서버 근거입니다. 실행 중지는 해당 LaunchAgent plist의 `launchctl bootout gui/$(id -u) <plist>` 또는 해당 사용자 systemd unit만 대상으로 하며 공유 프로세스·캐시는 삭제하지 않습니다. `COMPASS_INSTALL_SERVICE=process`는 임시 HOME smoke에서 서비스 매니저를 건드리지 않는 선택입니다. 재연결 전 기록된 PID가 이미 종료됐으면 PID 파일만 정리합니다. 살아 있거나 유효하지 않은 PID는 보존하고 새 코드 소비 전에 중단하므로, 살아 있는 자기 프로세스는 먼저 명시적으로 중지해야 합니다. PID 재사용 등으로 다른 프로세스가 살아 있어도 임의로 종료하지 않습니다.

기존 설치에 명령을 다시 실행하면 실행 중인 자기 서비스를 먼저 확인하고, 중지가 확인되지 않으면 코드 소비·wheel 교체 전에 보존·거부합니다. 중지된 기존 환경에는 해시로 검증한 wheel을 같은 버전이라도 재설치하여 이전 agent 코드를 남기지 않습니다. 개인 Python·작업/모델 캐시는 유지합니다. `service-mode`는 실제 시작 방식을 기록하며, managed service는 plist/unit 파일이 없어도 manager의 label·상태·PID를 조회합니다. Linux의 activating/deactivating 또는 manager 조회 오류를 중지로 간주하지 않습니다. 과거 설치에 mode 기록이 없고 manager도 확인할 수 없으면 자동으로 추측하지 않습니다. `install.lock`은 설치를 직렬화하며 signal 종료도 EXIT 정리를 한 번만 수행합니다. 비정상 종료로 남은 lock은 이전 설치 상태를 확인한 뒤 소유자가 처리해야 합니다.

실제 임시 HOME 검증은 `AGENT_INSTALL_SMOKE=1`과 `AGENT_INSTALL_ASSETS`를 지정해 `tests/test_agent_install.py::test_real_install_temporary_home_heartbeat_and_cleanup`을 실행합니다. 구버전 wheel 경로를 `AGENT_INSTALL_PREVIOUS_WHEEL`로 제공하면 같은 버전의 이전 코드에서 갱신하는 경우도 실행합니다. 이 검증은 process 모드이며 launchd/systemd 지속 운영이나 NVIDIA 학습 증거가 아닙니다.
