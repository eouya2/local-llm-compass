# BE-01 프론트·하드웨어 설계 대조

검토일: 2026-11-08 (Asia/Seoul). 상태: 백엔드 검토 초안, 팀 합의/PR 승인 아님.
Refs #6. 이번 작업은 문서 비교이며 기능 실행·HW 테스트·Figma 시각 검토를 수행하지 않았다.

## 확인한 근거

- FE-01: `origin/feature/1-frontend-plan`, commit `9552728013c88d0f2466e432dd5a1c4e3de93fee`.
  - `docs/frontend/user-flow.md`, `input-states.md`, `terminology.md`.
- HW-01: `origin/feature/12-hardware-contract`, commit `43b2fb96ef5affa0a590fc1d2dd11c9421510ebc`.
- HW-02: `origin/feature/13-local-hardware-detector`, commit `e7137c58cbfd6299a6cee6a95ba4169d007d3ee8`.
  - `docs/HARDWARE_CONTRACT.ko.md`, `agent/README.ko.md`, `contracts/hardware-capability.schema.json`、WSL 예제.
  - HW-01과 HW-02 브랜치의 `contracts/` diff는 없음.
- BE-01: 현재 로컬 `backend/README.md` 제안 API와 데이터셋 중심 초기 계약.
- PR 댓글/팀 채팅의 최신 합의 및 REC-07 독립 산출물은 확인하지 못했다. 원격 브랜치 목록에 추천 전용 브랜치는 없지만, 작업이 없다는 뜻은 아니다.

## 공통으로 유지할 규칙

1. unknown을 0, GPU 없음, unsupported로 바꾸지 않는다.
2. 자동 관측과 사용자 입력의 출처를 구분한다.
3. 추천의 호환성 판정과 실제 실행 검증 결과는 별개다.
4. 하드웨어 값은 bytes로 교환하며 공유 메모리는 pool ID 기준으로 중복 합산하지 않는다.
5. HW report_id는 보고서 ID다. 인증된 host_id/runner_id를 대체하지 않는다. GPU ID도 보고서 내부 식별자다.
6. HW-01 스키마를 단순한 cpu/ram/gpu 객체로 축소하지 않고 값·상태·출처·시각·이유를 보존한다.

## 화면에서 API로 연결할 항목

| 화면 동작 | 백엔드에 필요한 계약 | 현재 상태 / 다음 조치 |
| --- | --- | --- |
| 초보자/고급 선택 | 화면 설명 선호 | 하드웨어 권한/지원 여부에 영향 없음. 우선 프론트 상태로 유지 제안 |
| 자동 진단 시작 | 소유 host에 진단 요청 생성, 인증된 agent가 수신 | 현재 BE 목록에는 결과 업로드만 있음. 진단 요청과 진행/실패/취소 계약 추가 필요 |
| agent 연결 확인 | 등록·인증·heartbeat·마지막 접속·offline 판정 | HW-02는 파일 생성까지만 구현. 주기/timeout과 최초 페어링은 합의 필요 |
| 진단 결과 표시 | 특정 host의 보고서 조회와 업로드 | HW-01 v0.1.0을 검증 후 저장. 서버 host/owner/received_at은 API envelope로 분리 제안 |
| 직접 입력 | 허용 필드만 받는 사용자 입력 schema | 전체 report를 브라우저가 임의 작성하게 하지 않음. 서버에서 reported/user_report로 표현; 기존 observed 보고서 덮어쓰기 금지 제안 |
| 지금은 확인 불가 | unknown을 보존한 입력 검토·추천 요청 | 물리 host와 실행 가능한 runner 없이도 추천 미리보기를 허용할지 REC-07과 확인 |
| 목적/우선순위 선택 | inference/lora/qlora, 목표 enum과 선택 제약 | 목적은 문서에 명시. 목표의 정확한 API enum·추가 입력·필수값은 REC-07 합의 전 |
| 추천 결과 표시 | 모델 revision·backend·설정·추정·근거·대안·누락 정보 | 추천 결과 없음과 통신 오류를 별도 표현. 세부 schema는 REC-07 합의 필요 |
| 설치 동의 | plan ID/version/digest + 해당 소유자 동의 | 계획 변경 시 재동의. 미연결/미검증 장비의 추천을 실행 허가로 취급하지 않음 |
| 실행/이력 | job ID·상태·취소·결과 | FE-01 범위 밖인 후속 화면. 전체 계약에는 포함하되 FE-01 구현 완료로 보지 않음 |

위 표는 API 요구 분석이며 URL·요청/응답 필드 확정이나 구현 완료가 아니다.

## 발견한 차이와 제안

### 1. 실행 검증 enum 차이

프론트 `input-states.md`는 succeeded/failed/NOT_TESTED, HW는 PASSED/FAILED/NOT_TESTED를 쓴다.
제안: HW 실행 증거는 원본 enum 유지, 화면 문구로 변환. 작업 진행 상태(job.status)의 succeeded와 실행 증거를 다른 필드로 유지한다.
frontend/HW 리뷰가 필요하며 이 검토에서 기존 문서를 변경하지 않는다.

### 2. 저장 공간 필드 없음

프론트에 사용 가능한 디스크 공간 입력이 있지만 HW-01 최상위 스키마에 storage/disk 필드가 없고 HW-02도 수집하지 않는다.
제안: 이번에는 미수집으로 표시하고 설치 계획 단계에서 HW 담당자와 확장 계약을 결정한다. strict HW 보고서에 백엔드가 임의 필드를 추가하지 않는다.

### 3. 수동 입력과 보고서 출처

HW는 reported + user_report를 표현할 수 있다. 하지만 프론트의 부분 입력을 필수 필드가 많은 완전한 보고서로 변환하는 계약은 없다.
제안: 별도의 수동 입력 DTO를 정의하고 null/미입력 구분과 단위를 합의한다. 관측값의 수정은 출처가 다른 새 snapshot으로 남긴다.
원본 보고서의 report_kind/example/observation 의미도 HW와 맞추고 자동으로 실측 증거를 생성하지 않는다.

### 4. 실제 감지 범위와 화면 기대치

HW-02 문서상 현재 가용 RAM, GPU VRAM/가용량, 공유 pool 연결, runtime 확인은 후속 probe다.
화면에서 RAM이 표시된다는 이유로 가용 메모리까지 확보했다고 판단하지 않는다. GPU 목록 partial/unknown과 runtimes=[]를 정상적으로 전달해야 한다.
FE 시나리오 A/B/C는 가상 화면 예제이며 현재 agent 출력과 정확히 같다고 주장하지 않는다.

### 5. 오류를 입력 필드에 연결할 정보 필요

현재 BE Error 모델은 code/message/request_id만 제공한다. 프론트는 어느 입력이 잘못됐는지 안내해야 한다.
다음 계약 단계에서 `details[]`에 field(JSON Pointer)와 안정된 오류 code를 추가 제안. 원문 입력값·토큰은 반환하지 않는다.
API 오류의 HTTP 400과 유효한 HW 보고서 안의 unknown/errors[]는 구분한다. 부분 관측 보고서 자체를 무조건 실패 처리하지 않는다.

### 6. 연결된 host만 허용하는 추천 초안 보완

현재 BE 제안은 추천에 host 소유권을 전제하지만 FE는 미연결/수동/미확인으로 진행할 수 있다.
추천용 입력 snapshot과 실행 가능한 등록 host를 분리하는 안을 REC-07과 검토한다. 미리보기에서 실제 실행으로 넘어갈 때는 등록 host, 최신 진단, 동의 및 권한을 다시 검사한다.

## 다음 BE-01 작업에 반영할 순서

1. 호스트/agent 등록·페어링·heartbeat·diagnostic request/보고서 조회와 소유권 계약.
2. HW v0.1.0 구조 검증 + 교차 필드 의미 검사 연동 방침. format assertion도 실제 잘못된 날짜/URI로 검증.
3. 수동 입력·unknown·보고서 원본을 구분한 추천 입력 snapshot.
4. REC-07 기준 추천 입력/응답 및 FE A/B/C JSON 예제. REC 미확정 필드는 제안으로 표시.
5. 오류 details, 설치 계획·동의·작업 상태·중복 방지 전체 OpenAPI 작성 및 검증.

## 팀원에게 확인할 질문 초안 (아직 보내지 않음)

- 프론트: 실행 증거 enum은 HW의 PASSED/FAILED/NOT_TESTED를 유지하고 화면 문구로 변환해도 되는가? 디스크 용량은 계약 확장 전 미수집으로 표시해도 되는가?
- 하드웨어: 페어링·heartbeat·진단 요청을 받고 결과를 업로드하는 API 흐름, 수동 입력→reported 변환, 저장 공간 추가 시점에 대한 기존 합의가 있는가?
- 추천: REC-07 초안 위치, 목표 enum, 필수/unknown 규칙, 미연결/수동 정보만으로 추천 미리보기 허용 범위는 무엇인가?
- 인프라: 로컬 설치 초기 사용자 인증/agent credential 발급·폐기 방식에 기존 합의가 있는가?

이 질문은 사용자가 전달할 수 있는 검토 초안이며 팀원에게 게시하거나 리뷰 승인을 남기지 않았다.
