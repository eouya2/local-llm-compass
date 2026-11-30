# API 인가 매트릭스

생성 명령: `python app.py`. 원본: contract.py OPERATIONS.

| Method | 경로 | 호출자 | 소유권 규칙 | 추가 권한 |
| --- | --- | --- | --- | --- |
| GET | /api/v1/me | user | self | - |
| POST | /api/v1/hosts | user | server_owner | - |
| GET | /api/v1/hosts | user | owner_list | - |
| GET | /api/v1/hosts/{host_id} | user | owner | - |
| POST | /api/v1/hosts/{host_id}/runners | user | owner | - |
| POST | /api/v1/hosts/{host_id}/install-command | user | owner | - |
| POST | /api/v1/agent/install-exchange | one-time secret | one_time_secret | - |
| POST | /api/v1/runners/{runner_id}/enrollment | one-time secret | one_time_secret | - |
| POST | /api/v1/runners/{runner_id}/revoke | user | owner | - |
| POST | /api/v1/runners/{runner_id}/heartbeat | agent, worker | runner_scope | - |
| POST | /api/v1/hosts/{host_id}/diagnostics | user | owner | - |
| GET | /api/v1/hosts/{host_id}/diagnostics/{diagnostic_id} | user, agent | owner_or_host_scope | - |
| GET | /api/v1/hosts/{host_id}/diagnostics | agent | host_scope | - |
| POST | /api/v1/hosts/{host_id}/diagnostics/{diagnostic_id}/events | agent | host_scope | - |
| POST | /api/v1/hosts/{host_id}/diagnostics/{diagnostic_id}/cancel | user | owner | - |
| POST | /api/v1/hosts/{host_id}/capabilities | agent | host_scope | - |
| GET | /api/v1/hosts/{host_id}/capabilities/{report_id} | user | owner | - |
| GET | /api/v1/hosts/{host_id}/workload-availability | user | owner_references | - |
| POST | /api/v1/hosts/{host_id}/card-routes/vllm | user | owner_references | - |
| GET | /api/v1/guidebook | user | self | - |
| POST | /api/v1/hardware-snapshots | user | server_owner | - |
| GET | /api/v1/hardware-snapshots/{snapshot_id} | user | owner | - |
| GET | /api/v1/models | user | catalog | - |
| POST | /api/v1/models | user | catalog_write | catalog:write |
| GET | /api/v1/models/{model_id}/revisions/{revision} | user | catalog | - |
| POST | /api/v1/models/{model_id}/revisions/{revision}/deactivate | user | catalog_write | catalog:write |
| GET | /api/v1/datasets | user | catalog | - |
| POST | /api/v1/datasets | user | server_owner | - |
| POST | /api/v1/datasets/upload | user | server_owner | - |
| GET | /api/v1/datasets/{dataset_id}/revisions/{revision} | user | owner_or_public | - |
| POST | /api/v1/datasets/{dataset_id}/revisions/{revision}/deactivate | user | owner | - |
| POST | /api/v1/recommendations | user | owner_references | - |
| GET | /api/v1/recommendations/{recommendation_id} | user | owner | - |
| POST | /api/v1/installation-plans | agent | host_scope_references | - |
| POST | /api/v1/installation-plans/generate | user | owner_references | - |
| GET | /api/v1/installation-plans/{plan_id} | user | owner | - |
| POST | /api/v1/installation-plans/{plan_id}/consents | user | owner | - |
| GET | /api/v1/consents/{consent_id} | user | owner | - |
| POST | /api/v1/consents/{consent_id}/revoke | user | owner | - |
| POST | /api/v1/jobs | user | owner_references | - |
| GET | /api/v1/jobs | user | owner_list | - |
| GET | /api/v1/jobs/{job_id} | user | owner | - |
| POST | /api/v1/jobs/{job_id}/cancel | user | owner | - |
| POST | /api/v1/jobs/{job_id}/retry | user | owner | - |
| GET | /api/v1/jobs/{job_id}/logs | user | owner | - |
| POST | /api/v1/jobs/{job_id}/logs | agent, worker | assigned_runner | - |
| GET | /api/v1/jobs/{job_id}/result | user | owner | - |
| POST | /api/v1/jobs/{job_id}/evidence-bundle | user | owner | - |
| POST | /api/v1/jobs/{job_id}/result | agent, worker | assigned_runner | - |
| POST | /api/v1/runners/{runner_id}/jobs/claim | agent, worker | runner_scope | - |
| POST | /api/v1/jobs/{job_id}/lease | agent, worker | assigned_runner | - |
| POST | /api/v1/jobs/{job_id}/stop-confirmation | agent, worker | assigned_runner | - |
| POST | /api/v1/jobs/{job_id}/events | agent, worker | assigned_runner | - |
| GET | /api/v1/jobs/{job_id}/dataset/files/{name} | agent, worker | assigned_runner | - |
| PUT | /api/v1/jobs/{job_id}/artifacts/{artifact_id} | agent, worker | assigned_runner | - |
| GET | /api/v1/jobs/{job_id}/artifacts/{artifact_id} | user | owner | - |
| GET | /api/v1/jobs/{job_id}/adapter/files/{name} | agent, worker | assigned_runner | - |
| POST | /api/v1/jobs/{job_id}/chat/messages | user | owner | - |
| GET | /api/v1/jobs/{job_id}/chat/messages | user | owner | - |
| POST | /api/v1/jobs/{job_id}/chat/next | agent, worker | assigned_runner | - |
| POST | /api/v1/jobs/{job_id}/chat/messages/{message_id}/reply | agent, worker | assigned_runner | - |
| POST | /api/v1/model-discovery | user | catalog_write | catalog:write |
| POST | /api/v1/model-discovery/{discovery_id}/import | user | catalog_write | catalog:write |

인증 실패 401, 역할/추가 권한/scope 불허 403, 타인/미존재 404.
owner_references: 본문 참조까지 소유권/연결 검사. assigned_runner: 활성 lease와 DB 배정 runner 검사.
owner_or_public: 소유자 또는 명시적 공용 데이터셋. catalog_write: 인증 user와 서버 부여 catalog:write 권한 모두 필요.
이 매트릭스와 정책 함수는 계약이며 실제 인증/DB 접근 제어의 구현 증거가 아니다.
