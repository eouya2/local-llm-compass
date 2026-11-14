# 호스트·runner 등록 및 연결

Refs #9, #13. BE-04의 host/agent/worker 인증과 heartbeat 범위입니다. 사용자 로그인과 추천·작업 실행 API는 별도 작업입니다.

| 요청 | 인증 및 동작 |
| --- | --- |
| `GET /api/v1/me`, `POST /api/v1/hosts` | 검증된 활성 사용자와 서버가 정하는 소유자 |
| `GET /api/v1/hosts`, `GET /api/v1/hosts/{host_id}` | 소유 host의 연결 상태와 최신 보고서 ID |
| `POST /api/v1/hosts/{host_id}/runners` | 소유자가 agent 또는 worker를 등록하고 만료가 있는 일회용 secret을 받음 |
| `POST /api/v1/runners/{runner_id}/enrollment` | 경로의 runner에 묶인 secret을 한 번 소비해 scoped Bearer 발급 |
| `POST /api/v1/runners/{runner_id}/heartbeat` | 해당 runner의 유효 Bearer로 `last_seen_at` 저장 |
| `POST /api/v1/runners/{runner_id}/revoke` | 소유자가 runner를 폐기하고 DB trigger로 credential과 lease를 해제 |

설치 계획·진단 API도 발급된 agent Bearer의 소유자와 host 범위를 확인합니다. 토큰은 256비트 난수에 용도별 접두사를 붙여 생성합니다. credential 테이블에는 SHA-256 해시만 보관합니다. 사용자 토큰 검증 위치는 `catalog.verified_principal`이며 사용자 발급자 연동 전까지 미검증 사용자 Bearer에 501을 반환합니다.

등록·heartbeat·폐기는 기존 Idempotency-Key 저장을 사용합니다. 등록 응답은 기존 Fernet 키로 암호화하며, 사용·만료·폐기된 등록 정보는 같은 키로도 반환하지 않습니다. enrollment는 DB transaction 안에서 secret 소비, runner 상태 변경과 access credential 발급을 함께 수행합니다. 다른 runner의 경로, 만료·사용·폐기된 secret은 같은 401 응답을 사용합니다. heartbeat 재생은 이전 응답만 반환하며 마지막 접속 시각을 갱신하지 않습니다.

## 설정과 인계

- `RUNNER_LIFECYCLE_POLICY`에 양의 정수인 `enrollment_ttl_seconds`, `access_ttl_seconds`, `offline_after_seconds`를 JSON으로 설정합니다. 설정이 없으면 정책이 필요한 요청은 501, 잘못된 정책은 503을 반환합니다.
- `DATABASE_URL`은 현재 Alembic head의 PostgreSQL을 가리킵니다. 기존 `CATALOG_DATA_KEYS`, `CATALOG_ACTIVE_KEY_VERSION`을 POST 응답 재생에 사용합니다. 별도 DB migration은 필요하지 않습니다.
- 연결 상태는 server DB 기준입니다. 신선한 heartbeat와 유효한 credential을 가진 host agent가 있으면 `online`, heartbeat 이력은 있으나 해당 조건을 충족하지 않으면 `offline`, 이력이 없으면 `never_connected`입니다. worker의 heartbeat는 runner에 저장됩니다. 연결 상태 조회와 작업 중지 확인은 별도입니다.
- 개발 검증에서는 HW #46의 `connect`를 로컬 HTTP 테스트에서 사용합니다. 운영에서는 trusted HTTPS origin, 운영 정책의 heartbeat 주기·만료·재등록 절차, 등록 응답의 암호화 보존 기간과 만료 레코드 정리를 HW·INF와 맞춥니다. 브라우저는 백엔드의 host 상태를 조회합니다. 별도 도구 준비 상태 전달은 FE·HW와 협의합니다.

아래 값은 로컬 검증용이며 운영 배포값은 팀에서 확인해야 합니다.

```json
{"enrollment_ttl_seconds":600,"access_ttl_seconds":3600,"offline_after_seconds":60}
```

`tests/test_runner_lifecycle_database.py`는 실제 PostgreSQL에서 소유권, 등록 경쟁, 만료, 재생, heartbeat와 폐기를 검증합니다. 사용자 로그인 대신 테스트에서만 사용자 Principal을 주입하고, agent 토큰은 등록 API가 발급한 값을 실제 검증기에 전달합니다.
