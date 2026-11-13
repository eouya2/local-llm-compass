# 작업 상태 전이·취소·재시도

Refs #9. BE-04의 작업 제어 부분입니다. 현재 브랜치는 고정 테스트 데이터로 추천·계획·동의·작업·lease를 준비해 HTTP API와 PostgreSQL을 검증합니다.

| API | 동작 |
| --- | --- |
| `GET /api/v1/jobs`, `GET /api/v1/jobs/{job_id}` | 소유자가 작업 상태와 고정된 설정·데이터셋을 조회 |
| `POST /api/v1/jobs/{job_id}/cancel` | 취소 요청을 기록. lease 이력이 없는 queued 작업은 같은 transaction에서 취소 완료 |
| `POST /api/v1/jobs/{job_id}/events` | 배정된 runner의 유효 lease와 증가하는 sequence로 시작·진행 상태를 기록 |
| `POST /api/v1/jobs/{job_id}/result` | 배정된 runner의 종료 보고에 따라 상태·결과·artifact 메타데이터·lease 해제와 중지 시각을 함께 저장 |
| `GET /api/v1/jobs/{job_id}/result` | 소유자가 완료 결과를 조회. 준비 중이면 409 |
| `POST /api/v1/jobs/{job_id}/retry` | 종료 확인이 있는 재시도 가능 작업을 현재 동의와 입력 조건으로 다시 검증해 새 queued 작업 생성 |

취소 요청에는 `cancel_requested=true`가 표시됩니다. 과거에 해제된 lease도 실행 이력으로 취급합니다. 서버가 배정된 runner의 유효한 종료 보고를 받으면 `stopped_at`과 결과를 저장합니다. 이미 끝난 작업의 취소 요청은 현재 결과를 반환합니다. 상태와 결과를 한 transaction에서 저장하므로 실패한 artifact 저장과 같은 오류는 상태·결과·lease 변경 전체를 롤백합니다.

같은 Idempotency-Key와 본문의 재전송은 저장된 응답을 재생합니다. 새 요청은 lease와 sequence를 확인합니다. 메시지 원문을 진행 이벤트에 저장하지 않습니다. 결과의 실패 코드와 artifact 메타데이터는 입력 스키마에 맞춰 검증합니다.

재시도는 요청에서 현재 `consent_id`만 받습니다. 원본의 호스트·추천·후보·모델 revision·설정·데이터셋을 그대로 참조합니다. 현재 유효한 동의와 계획, 활성 카탈로그 revision, 해당 추천이 참조한 최신 관측을 확인합니다. 재시도 이력 중 실행 중인 작업이나 중지 미확인 작업이 있으면 409입니다. 보고서 저장, 설치 계획·동의 변경과 재시도는 기존 BE-05 호스트 잠금 규칙을 사용합니다.

## 서버 만료 확인

`python -m job_control expire-leases`는 만료된 미해제 lease를 한 번에 최대 25건 처리합니다. 작업 상태와 결과를 `timed_out`으로 저장하고 lease를 해제하며, 중지 시각은 비워 둡니다. 운영에서 실행할 주기와 만료·폐기 이후 runner의 중지 확인 방식은 HW/INF와 연결해야 합니다.

## 검증과 후속 연동

- HW-04의 로컬 `timed_out`, `output_limit`, 서버 취소 없이 끝난 `stopped`는 유효한 lease에서 `failed`로 보내는 안을 검토한다. 제안 코드는 각각 `RUNNER_TIMEOUT`, `OUTPUT_LIMIT`, `RUNNER_STOPPED`다. `cancelled`는 서버 취소 요청 후 중지 확인에 사용한다.
- `execution_validation`은 HW-01과 같은 `PASSED` / `FAILED` / `NOT_TESTED` 값을 사용한다. 요청한 설정과 실제 설정이 다르면 `FAILED`, 검증하지 않은 실행은 `NOT_TESTED`로 보고하는 방향을 HW와 확인한다.
- 만료·폐기 뒤 실제 중지 확인에는 별도 인증과 해당 실행에 묶인 중지 증거가 필요하다. 현재 결과 API는 유효한 lease만 받으며, 중지 확인 전 재시도는 409다.
- PostgreSQL 테스트는 `python -m pytest tests/test_job_control_database.py -q`로 실행합니다. 일회용 테스트 DB를 사용합니다.
- 제품 사용자 인증, 추천 요청·저장 adapter, 최초 작업 생성, 실제 runner 배정·갱신, 만료 이후 중지 확인, 로그 수집은 별도 작업입니다.
- 설치·실행 결과는 합성 fixture입니다. 실제 모델이나 runner 프로세스가 실행된 사례와 구분해 기록합니다.
