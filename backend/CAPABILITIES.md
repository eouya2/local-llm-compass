# BE-05 진단·설치 계획·동의 초안

Refs #10. 최신 develop `0e9f9e1`에서 분기하고 BE-03 `e36a544`의 선행 구현을 포함했다.
기존 44개 계약 중 아래 12개 HTTP 동작을 실제 PostgreSQL 저장/조회로 연결한다.
BE-05는 고정 M1 fixture/계약으로 병렬 개발할 수 있지만 HW-03 연결과 독립 리뷰 전 종료하지 않는다.

## 구현 경로

| Method | `/api/v1` 아래 경로 | 역할 |
| --- | --- | --- |
| POST | `/hosts/{host_id}/diagnostics` | 소유 user |
| GET | `/hosts/{host_id}/diagnostics/{diagnostic_id}` | 소유 user / 해당 host agent |
| GET | `/hosts/{host_id}/diagnostics` | 해당 host agent |
| POST | `/hosts/{host_id}/diagnostics/{diagnostic_id}/events` | 해당 host agent |
| POST | `/hosts/{host_id}/diagnostics/{diagnostic_id}/cancel` | 소유 user |
| POST | `/hosts/{host_id}/capabilities` | 해당 host agent |
| GET | `/hosts/{host_id}/capabilities/{report_id}` | 소유 user |
| GET | `/hosts/{host_id}/workload-availability?report_id=...` | 소유 user; 최신·신선 관측의 학습 가용성·연결·도구 지원 사실만 조회 |
| GET | `/guidebook` | 인증 user; 모델·진단 없이 한국어 안내서 조회 |
| POST | `/installation-plans` | 해당 host agent |
| GET | `/installation-plans/{plan_id}` | 소유 user |
| POST | `/installation-plans/{plan_id}/consents` | 소유 user |
| GET | `/consents/{consent_id}` | 소유 user |
| POST | `/consents/{consent_id}/revoke` | 소유 user |

## 인증·저장 경계

기본 `catalog.verified_principal`은 Bearer 누락/형식 오류 401이다. runner 토큰은 DB credential로 검증한다. `LOCAL_OWNER_TOKEN`이 설정된 로컬 단일 사용자 모드(D1)에서는 그 토큰과 상수 시간 비교로 일치할 때만 사용자 `local-owner`(`catalog:write`)를 만들고, 그 외 사용자 토큰은 401이다. 설정이 없으면 501이다.
다중 사용자 인증 발급/검증은 아직 연결하지 않았다. body/header에서 user/runner/host/role을 신뢰하는 우회 경로는 없다.
향후 서버 verifier가 만든 Principal의 user/runner/host/role을 DB의 활성 사용자·활성 runner kind/host/owner와 다시 대조한다.
agent scope 불일치는 403, user의 타인/미존재 리소스는 동일한 404다.
테스트만 FastAPI dependency override로 신뢰된 합성 Principal을 주입한다.

저장은 DATABASE_URL과 CATALOG.md의 외부 공급 `CATALOG_DATA_KEYS`, `CATALOG_ACTIVE_KEY_VERSION`을 요구한다.
이 이름의 기존 키를 backend replay에도 재사용한다. 운영의 key 분리/배포/보존은 인프라와 합의해야 한다.
새 토큰/서명 알고리즘/기본 암호화 키/자동 사용자·runner 생성은 추가하지 않았다.
기존 migration 0001~0004는 변경하지 않았다.

동일 host의 BE-05 변경을 transaction 잠금으로 직렬화한다. 기본 READ COMMITTED에서 계획 생성 후 대기한 동의는 최신 version을 다시 검사한다.
후속 BE-04의 job 생성도 동일 소유권/host serialization 경계 안에서 consent·plan·catalog·report freshness를 재검사해야 한다.
일반 SQL 운영자가 API를 우회하는 동시 쓰기를 제품 API와 동일한 경로로 보장한다고 주장하지 않는다.

## 진단·원본 보고서

queued/running 진단에만 running/failed 이벤트나 observation 보고서를 받는다.
failed는 1~64자 대문자·숫자·underscore error_code를 요구하고 원문 예외는 받지 않는다.
취소/실패/성공 뒤의 새 보고서는 409다. 동일 host 잠금 안에서 보고서 저장과 succeeded 전환이 함께 commit/rollback된다.
소유자 조회는 실패 시 `error_code`를 포함한다. Agent의 기존 응답 형태는 그대로 사용할 수 있고 대기열은 `?status=queued`로 필터링할 수 있다.
서버는 진단 생성 10분 후 새 진행·업로드를 거부한다. 다음 조회·목록·취소 시 만료 상태를 `timed_out`으로 기록한다.
시간 초과나 실패 후 다시 시도하려면 새 진단을 만든다. 시작 이벤트는 같은 idempotency key로 재전송할 수 있다.

HW-01 e5af805의 고정 schema·format·의미 검사를 재사용한다. example은 live 입력에서 400으로 거부한다.
report_id는 API/DB의 128자 identifier 한계도 적용한다. 이전 schema·같은 ID 중복·다른 진단 연결은 거부한다.
원본 report 객체는 그대로 저장한다. unknown/null, GPU inventory 상태, execution context, VM/WSL 출처를 변환하거나 물리 host의 증거로 승격하지 않는다.
조회 응답의 host_id/diagnostic_id/received_at은 서버 envelope다.
Agent는 업로드에 `?response=receipt`를 붙여 보고서 본문 없이 ID와 접수 시각만 받을 수 있다.
기존 Agent는 기본 응답을 그대로 받는다. 같은 idempotency key에서 응답 형식을 바꿀 수 없다.
허용 시각 창을 넘기면 409의 `details[].code`로 `REPORT_CLOCK_AHEAD` 또는 `REPORT_TOO_OLD`가 전달된다.

created_at 최대 age 600초/future skew 60초는 CONTRACT.md의 잠정값이다.
정상 credential+HTTPS 경계가 전제이며 별도 메시지 서명의 필요 여부/서명 대상 bytes/nonce/키 수명은 미합의다.
이 구현을 서명 검증 완료라고 표시하지 않는다. 인증·서명 정책 합의와 실제 HW 연결 전 제품 업로드를 활성화하지 않는다.

### 작업 가용성과 로컬 도구 지원

`workload_availability.py`의 조회는 추천과 같은 소유 host/report 결합·최신 보고서·600초 신선도/60초 미래 허용 검사를 재사용한다. 기본 예제 데이터의 활성·실제 제공 revision, 현재 활성 모델, 고정 런타임, 동일 measured-only 학습 선택기·출력 검증으로 LoRA/QLoRA를 각각 판단한다. 관측 부족·현재 런타임 미지원·미실측·실측 메모리 부족을 구별하며 하드웨어의 본질적 불가능으로 단정하지 않는다. 추천 snapshot, 실행 상태, 동의, live HF 요청은 만들지 않는다. 응답 필드와 제외 reason은 [RECOMMENDATIONS.md](RECOMMENDATIONS.md#실행-전-작업-가용성-읽기-전용)에 있다.

`local_agent.connected`는 `/hosts`의 heartbeat 및 유효 access credential 판정과 동일하다. `model_chat`는 연결 상태와 적용 가능한 추론 런타임 유무이지 모델의 현재 로드 여부가 아니다. 현재 에이전트는 모델 실행·진단용이다. LLM이 로컬 파일을 읽거나 명령을 실행하는 도구 루프는 없으며 API의 `local_tools:false`는 이 한계를 명시한다. 안내서 조회는 진단·모델 실행 없이 가능하다.

## 계획·동의

agent의 host/owner에 속한 ready 추천과 후보의 Configuration 전체가 정확히 일치해야 한다.
서버가 ID와 PlanCreate 전체의 canonical SHA-256 digest를 만든다. package/image/model 변경의 version과 backend/model revision/config가 hash에 포함된다.
같은 host/recommendation/candidate chain에서 version은 증가해야 하며, 같은 version 덮어쓰기는 409다.
새 version은 이전 계획을 보존하면서 그 chain의 active 동의를 superseded로 바꾼다.
실제 package/image/model 다운로드의 immutable 식별자 검증·설치 실행은 HW-03/HW-04의 연결 조건이며 문자열을 hash했다는 사실만으로 실행 안전성이 입증되지는 않는다.

계획은 30분 제안값으로 만료된다. 동의는 정확한 plan ID/version/digest와 소유자에 묶이고 계획과 같은 시각에 만료된다.
오래된 version/틀린 digest/만료 계획의 새 동의는 409다. GET은 만료된 active 행을 expired로 표시하고 저장된 감사 이력을 수정하지 않는다.
시간 만료는 DB의 작업 생성·lease 배정 gate에서도 expires_at으로 거부한다. 이미 claim된 lease의 갱신은 동의 만료로 막지 않는다(JOB_CONTROL.md). 계획의 package 변경 `download_bytes`/`installed_bytes`는 주 archive와 모든 `extra_artifacts`(CUDA 런타임, Python wheel)의 합이다. 만료 작업 정리 스케줄러는 후속 작업이다.

동의 생성/철회는 request ID와 함께 audit_events에 남긴다. 반복 철회는 이벤트를 중복 생성하지 않는다.
철회·supersede 시 기존 DB trigger가 queued/running 작업에 cancel_requested를 전파한다.
lease 이력이 전혀 없는 queued 작업만 cancelled+stopped_at+NOT_TESTED 결과를 원자 저장한다.
lease가 한 번이라도 발급됐거나 running이면 실제 중지를 확인하기 전 terminal/정리 완료를 주장하지 않는다. runner 폐기가 기록한 released_at은 중지 ACK가 아니므로, 해제된 lease 이력도 이 보호 조건에 포함한다.
BE-04의 작업 생성·claim·lease 갱신·로그와 생성/배정 감사 이벤트(`job.created`, `job.claimed`)는 JOB_CONTROL.md에 구현·검증 범위가 있다.

## 중복·오류·검증

모든 POST는 Idempotency-Key가 필수다. 기존 catalog의 예약/작업/암호화 응답을 같은 transaction으로 처리하는 helper를 재사용한다.
기존 catalog replay scope는 그대로 보존하며, 새 scope는 principal kind/runner-or-user ID/owner/path/key/payload hash에 묶인다.
다른 runner는 같은 문자열 key를 독립적으로 쓸 수 있다. 현재 활성 신원과 리소스 접근은 replay 전에도 검사한다.
정확한 replay는 원래 응답을 반환하므로 이후 철회/만료 여부의 현재 상태는 GET으로 확인한다. replay가 실행 권한을 새로 부여하지 않는다.
만료·payload 불일치·경합은 409, in-flight 응답은 Retry-After, DB/키 이용 불가는 비밀 원문 없는 503이다.

실제 HTTP→PostgreSQL 테스트와 두 연결 경합, 합성 fixture와 물리 장비의 구분은 BE05_VERIFICATION.md를 참조한다.
외부 인증/서명/TTL/키·보존 정책, HW-03·frontend 실제 연결, 독립 리뷰와 선행 PR 통합 전 Draft를 유지한다.
