# API 인가 매트릭스

생성 근거: contract.py OPERATIONS. 인증 실패 401, 역할 오류 403, 타인/미존재 404, scope 오류 403.

| Method | 경로 | 호출자 | 소유권 규칙 |
| --- | --- | --- | --- |
| GET | /api/v1/me | user | self |
| POST | /api/v1/hosts | user | server_owner |
| GET | /api/v1/hosts | user | owner_list |
| GET | /api/v1/hosts/{host_id} | user | owner |
| POST | /api/v1/hosts/{host_id}/runners | user | owner |
| POST | /api/v1/runners/{runner_id}/enrollment | one-time enrollment secret | one_time_secret |
| POST | /api/v1/runners/{runner_id}/revoke | user | owner |
| POST | /api/v1/runners/{runner_id}/heartbeat | agent, worker | runner_scope |
| POST | /api/v1/hosts/{host_id}/diagnostics | user | owner |
| GET | /api/v1/hosts/{host_id}/diagnostics/{diagnostic_id} | user, agent | owner_or_host_scope |
| GET | /api/v1/hosts/{host_id}/diagnostics | agent | host_scope |
| POST | /api/v1/hosts/{host_id}/capabilities | agent | host_scope |
| GET | /api/v1/hosts/{host_id}/capabilities/{report_id} | user | owner |
| POST | /api/v1/hardware-snapshots | user | server_owner |
| GET | /api/v1/hardware-snapshots/{snapshot_id} | user | owner |
| GET | /api/v1/models | user | catalog |
| GET | /api/v1/datasets | user | catalog |
| POST | /api/v1/datasets | user | server_owner |
| POST | /api/v1/recommendations | user | owner_references |
| GET | /api/v1/recommendations/{recommendation_id} | user | owner |
| POST | /api/v1/installation-plans | agent | host_scope_references |
| GET | /api/v1/installation-plans/{plan_id} | user | owner |
| POST | /api/v1/installation-plans/{plan_id}/consents | user | owner |
| POST | /api/v1/jobs | user | owner_references |
| GET | /api/v1/jobs | user | owner_list |
| GET | /api/v1/jobs/{job_id} | user | owner |
| POST | /api/v1/jobs/{job_id}/cancel | user | owner |
| POST | /api/v1/runners/{runner_id}/jobs/claim | agent, worker | runner_scope |
| POST | /api/v1/jobs/{job_id}/lease | agent, worker | assigned_runner |
| POST | /api/v1/jobs/{job_id}/events | agent, worker | assigned_runner |

owner_references는 본문이 참조하는 모든 리소스의 소유권 및 상호 연결을 검사한다.
host_scope_references는 agent의 host scope에 속한 추천/후보만 허용한다.
assigned_runner는 DB 배정 runner와 활성 lease 일치까지 요구한다.
contract.authorize는 정책 결정 테스트용이며 실제 HTTP 인증/DB 접근 제어의 구현 증거가 아니다.
