# HW·frontend 연동 기준과 남은 백엔드 작업

2026-11-11 KST. Refs #6, #10. PR #38의 [HW 연결 기준 요청](https://github.com/eouya2/local-llm-compass/pull/38#issuecomment-6774472545)에 대한 인계다.
이는 인증·수명 정책의 팀 전체 확정이나 Draft 해제·최종 통합 완료 선언이 아니다.

## 기준 revision과 소스

HW client·HW-03 plan 생성기의 M1 소비 기준은 **BE-05 소스 `94f9523334e7d3911d9bf4177807f8cf882c6829`**다.
같은 commit의 `backend/openapi.json`, `models.py`, `contract.py`의 `plan_digest`, `validation.py`, `capabilities.py`를 함께 고정한다.
BE-01 #38 `f75250c`는 선행 계약 PR의 기준이다. 최신 BE-05와 다른 schema/DTO를 섞어 쓰지 않는다.
94f9523에는 released lease를 stop ACK로 오인하지 않는 수정이 있다. 이후 인계 문서 추가와 제품 소스 변경은 구분한다.

| 항목 | 소스 | 현재 상태 |
| --- | --- | --- |
| DTO·역할·오류·경로 | models.py, contract.py, openapi.json, AUTHORIZATION.md | 검토용 계약; 기본 인증 미연결 |
| report schema/format/의미 | hardware.py, vendor/hw01/manifest.json | HW-01 e5af805 pin; HW-02 1f99b31의 schema/의미 Git blob과 동일 |
| 진단/report/계획/동의 | capabilities.py, CAPABILITIES.md | 실제 HTTP→DB 구현과 테스트 있음 |
| 인가/암호화 replay | catalog.py의 Principal/transaction/replayable | 검증 신원 이후 DB 활성 user/runner/host/owner 재검사 |
| DB·폐기/lease 제약 | migrations/versions/0001~0004, DATABASE.md | 실제 DB 제약; endpoint/스케줄러 전체 구현과 다름 |
| 증적 | BE05_VERIFICATION.md, REVIEW_HANDOFF_20261111.md | 테스트 신원·합성 입력·작성자 실측 구분 |

HW-01 #35는 develop에 병합됐고 #12는 닫혔다. backend #38/#39/#41/#42는 Draft/open이다.
선행 PR open 상태 자체가 고정 fixture 개발을 막지는 않는다. 실제 product-auth 연결과 리뷰·통합은 최종 완료 gate다.

## 인증·등록의 구현/운영 경계

`catalog.verified_principal`은 Bearer 누락/형식 오류 401이다. 사용자 토큰은 `LOCAL_OWNER_TOKEN`(D1 로컬 단일 사용자)이 설정되었을 때만 일치 여부로 401/200이며, 설정이 없으면 501이다.
`app.py`의 계약 전용 경로와 enrollment도 성공 구현이 없다. 임의 token/header/env로 신원을 만드는 우회는 없다.
실제 사용자 인증/토큰 검증, host 생성, runner 등록·enrollment·credential 발급/폐기와 heartbeat는 **백엔드 후속 구현**이다.
users/hosts/runners/credentials 및 DB 폐기 trigger의 존재를 제품 등록 API 완료로 해석하지 않는다.

| 항목 | 담당 | 남은 작업 |
| --- | --- | --- |
| verifier·등록/credential·소유권/lifecycle 코드 | backend | 실제 API·스케줄러·거부/복구 테스트 구현 |
| 로그인 UX·브라우저 보관 요구 | frontend + backend | 현재 Bearer 초안에 대한 UX/보관·실패 처리 합의 |
| 신원 공급·secret 배포/회전/보관·HTTPS 종료 | infrastructure + backend | 운영 공급 위치·TTL·폐기·접근 권한 합의 |
| 최초 credential 전달/로컬 보관·heartbeat·중지 응답 | hardware + backend/infrastructure | 전달·재등록·폐기 후 정리 절차, client 구현 |
| report 자체 서명 | backend + infrastructure + hardware | 서명 요구 수준·canonical bytes/nonce/replay/key 수명 합의 후 구현 |

현재 제안은 host 소유자가 runner를 만들고 256bit 이상 일회용 enrollment secret을 한 번 소비해 host/runner-scoped credential을 받는 흐름이다.
secret 평문 로그/댓글 게시·자동 재사용은 하지 않는다. endpoint는 아직501이다.
enrollment10분/access1시간, heartbeat20초/offline60초, lease60초/renew20초는 CONTRACT.md의 **미확정 제안**이다.
폐기된 credential의 회신을 검증된 stop ACK로 자동 인정하지 않는다.

## lifecycle·오류

계약의 runner 상태는 pending/active/offline/revoked, host 연결은 never_connected/online/offline이다.
등록→heartbeat→timeout/disconnect→재연결의 endpoint/스케줄러는 미구현이다. 단절/lease 만료만으로 중지를 확정하거나 자동 재배정하지 않는다.
인증 이후의 계약은 역할/agent host scope 불허403, user 타인/미존재404, terminal/만료/version/hash/replay 충돌409다.
입력 오류400, DB/key 불가503과 request ID를 사용한다. 현재501은 **verifier/endpoint 미구현**이며 연결 성공/일시 offline로 바꾸지 않는다.

## 보고서·계획·동의와 소유권

- report fact/provenance/scope/unknown은 보존하고 host/diagnostic/received_at은 서버 envelope다. 진단 succeeded는 저장 완료이며 GPU/모델 PASSED가 아니다.
- report age600초/future skew60초, plan/consent1800초는 HW 검토와 같이 **M1 공동 검증용 잠정값으로 적용**한다. 운영 확정·동적 자원 보장은 아니다.
- PlanCreate 전체(host/recommendation/candidate/configuration/version/changes)를 검증 후 hash한다. UTF-8/key 정렬/공백 없는 JSON/배열 순서 유지/NaN 금지이며 client digest를 신뢰하지 않는다.
- 후보 Configuration과 계획은 정확히 같아야 한다. 같은 host/recommendation/candidate chain의 version은 증가하고 원본은 immutable이다. 새 version은 이전 active 동의를 superseded로 만든다.
- 동의는 소유자와 정확한 plan ID/version/digest/expiry에 결합한다. 이전 version/다른 hash/만료의 새 동의는409다. 실행 직전의 권한·최신 report·catalog·만료 재검사는 BE-04 필수 구현이다.
- 철회/supersede는 cancel_requested를 전파한다. **lease 이력이 전혀 없는** queued만 즉시 cancelled+stopped_at+NOT_TESTED 결과로 확정한다. released_at이 있어도 과거 lease가 있으면 stop ACK 전 상태/결과를 확정하지 않는다.

| 참조 | backend 구현 | 미확정·협업 |
| --- | --- | --- |
| model ID+revision | BE-03 catalog, immutable metadata/활성/소유권 | 지원 근거·algorithm/catalog revision 의미는 REC와 합의 |
| configuration | config-v1 backend/version/model/workload/context/batch/quantization | training/target/context 목표의 버전 있는 매핑은 REC07_MAPPING_PROPOSAL.md 제안; DTO 미변경 |
| dataset | ID/revision/format/checksum/license/source/split과 소유권 | 서버의 원본 dataset에 REC revision을 대조; revision만으로 ID/metadata 추정 금지 |
| package/image/model changes | PlanChange version·권한·크기를 digest에 결합 | HW-03 immutable 버전/식별자·실제 계획 생성과 설치는 HW 범위 |

## 착수와 완료 gate

HW-02/03은 위 고정 DTO/fixture로 오류 처리·plan-only 생성기를 개발할 수 있다. test-only 신원을 제품 인증으로 사용하는 연결은 승인하지 않는다.
제품 agent 연결에는 운영 key 공급, 실제 인증/등록/lifecycle 구현과 정책 합의가 필요하다.
공동 검사는 제품 신원의 owner host/agent 등록→report upload/read/replay→권한·만료·폐기 실패→heartbeat/disconnect/reconnect→계획 변경 후 이전 동의 거부를 포함한다.
BE-04/HW 실행 경로는 동의 없는 생성/claim 거부, 실행 직전 재검사, 검증된 stop ACK/정리·결과·감사와 중지 미확인 재시도 차단을 추가해야 한다.
FE 실제 화면/오류 연결, infrastructure 인증/key/HTTPS 합의, 역할 리뷰와 선행 PR 통합 전 Draft/Issue를 유지한다.
web→API→DB·볼륨 유지·Docker 통합은 해당 frontend/infrastructure와 공동 검증하며 backend가 다른 역할 구현을 대신하지 않는다.
