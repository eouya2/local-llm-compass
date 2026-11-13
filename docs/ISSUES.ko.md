# GitHub Issue 계획 — 하드웨어 맞춤형 로컬 LLM 실행·학습 지원 서비스

> 대상 저장소: `eouya2/local-llm-compass` (private)
>
> 총 33개 Issue의 canonical 계획은 `docs/issues.json`이며, 이 문서는 같은 데이터를 사람이 읽을 수 있게 생성한 parity 문서다.

## 필드와 순서 의미

- `role_step`: 같은 역할 안의 권장 구현 순서다. 같은 step은 병렬 진행할 수 있고, 숫자만으로 cross-role 의존성이 생기지 않는다.
- `depends_on`: 해당 Issue를 **착수하기 전에** 필요한 계약·fixture 또는 구현이다.
- `integration_after`: 착수를 막지 않지만 해당 Issue를 **닫기 전에** 실제 연결·검증해야 하는 추가 작업이다.
- 전체 DAG 검증은 `depends_on ∪ integration_after`로 수행하며 M1 → M2 → M3 역방향 의존을 허용하지 않는다.
- M1 계약과 고정 fixture를 사용해 실제 상대 모듈이 없어도 M2 구현을 병렬 시작한다.

전체 착수/종료 의존성은 [33개 Issue 의존성 표](ISSUE_DEPENDENCIES.ko.md)에서 확인한다.

## 역할별 권장 순서

- frontend: step 1 `FE-01` → step 2 `FE-02`, `FE-03`, `FE-06` → step 3 `FE-04` → step 4 `FE-05`
- backend: step 1 `BE-01` → step 2 `BE-02` → step 3 `BE-03`, `BE-05` → step 4 `BE-04` → step 5 `BE-06`
- hardware: `HW-01` → `HW-02` → `HW-03` → `HW-04` → `HW-05`
- recommendation: step 1 `REC-01`, `REC-07` → step 2 `REC-06` → step 3 `REC-02`, `REC-03`, `REC-04` → step 4 `REC-08` → step 5 `REC-05`
- infrastructure: step 1 `INF-01` → step 2 `INF-02`, `INF-03`, `INF-04` → step 3 `INF-05`, `INF-06` → step 4 `INF-08` → step 5 optional `INF-07`

## 구성 요약

- frontend: 6개
- backend: 6개
- hardware: 5개
- recommendation: 8개
- infrastructure: 8개

- 제품 파이프라인: 진단 → 목표 → catalog/model/config 추천 → 한국어 가이드/install plan → 정확한 plan/version 동의 → 격리 setup → 실행 → 이력/artifact/재현성
- 플랫폼 기준: [HW-01 하드웨어 계약](HARDWARE_CONTRACT.ko.md)은 CPU·Apple·NVIDIA dGPU/Spark·AMD iGPU/dGPU를 포함한다. 제공된 JSON 3개는 지원 범위의 한계가 아니다. CPU native llama.cpp는 소형 모델 추론 최소 필수 경로다. Apple native MLX·NVIDIA Linux/WSL2 Docker worker·AMD 후보 backend는 정확한 지원 조합과 실제 장비가 있을 때 검증하며, 미보유·미실행은 `NOT_TESTED`로 남기고 `unsupported`와 구분한다.
- INF-04는 M2 fixture/scaffold를 조기 제공하고, 실제 제품의 최종 run·red→green·통신/영속성 증적은 INF-05가 소유한다.
- INF-07은 선택형 서버 보호 작업이며 어떤 제품 Issue도 이를 의존하지 않는다.

---

# FE-01 — 한국어 맞춤 가이드 정보구조와 용어 체계 설계

- 역할: `frontend`
- 역할 step: `1`
- 리뷰어 역할: `recommendation`, `hardware`
- 우선순위: `P0`
- 마일스톤: `M1 설계`
- 라벨: `frontend`, `ux`, `korean`, `design`

## 목적

사용자의 하드웨어와 목표를 한국어 질문 흐름으로 수집하고, 추천 결과까지 이어지는 맞춤 가이드의 공통 정보구조를 확정한다.

## 범위

- 초보자·고급 사용자용 단계형 질문 흐름
- CPU·GPU·메모리·운영체제·추론·학습 목표의 한국어 용어집
- 필수값·선택값·unknown 상태 표시 규칙
- 모바일과 데스크톱의 기본 화면 구조

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `frontend`
- 협업 역할: `recommendation`, `hardware`
- 리뷰 역할: `recommendation`, `hardware` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 1**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- 없음

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `HW-01`
- `REC-07`

## 구체적 완료 조건

- [ ] 질문 단계와 분기 조건이 화면 명세에 문서화된다
- [ ] 모든 하드웨어 필드에 한국어 도움말과 예시가 있다
- [ ] 정보가 없을 때 unknown을 임의 추정값과 구분해 표시한다
- [ ] 추천·하드웨어 역할이 용어와 입력 필드를 리뷰한다
- [ ] 키보드만으로 질문 흐름을 완료할 수 있다
- [ ] 화면 상태별 와이어프레임과 결정 기록이 첨부된다

## 테스트 / 증적

- 대표 사용자 3종의 화면 흐름 캡처
- 용어 검토 체크리스트와 리뷰 코멘트
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 질문 흐름·한국어 용어집·상태/접근성 화면 계약과 고정 UI fixture
- 다음 issue ID: [FE-02 (#2)](https://github.com/eouya2/local-llm-compass/issues/2), [FE-03 (#3)](https://github.com/eouya2/local-llm-compass/issues/3), [INF-01 (#23)](https://github.com/eouya2/local-llm-compass/issues/23), [INF-03 (#25)](https://github.com/eouya2/local-llm-compass/issues/25), [FE-06 (#29)](https://github.com/eouya2/local-llm-compass/issues/29)

## 범위 제외

- 추천 알고리즘 구현
- 사용자 계정 인증 구현

---

# FE-02 — 호스트 진단 및 설치 계획 동의 화면 구현

- 역할: `frontend`
- 역할 step: `2`
- 리뷰어 역할: `hardware`, `backend`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `frontend`, `hardware`, `consent`, `security`

## 목적

호스트 진단 결과와 설치·변경 계획을 사용자가 검토하고 명시적으로 동의한 뒤에만 실행 요청할 수 있게 한다.

## 범위

- 감지 결과와 unknown 필드 표시
- 설치 예정 패키지·버전·명령·디스크 사용량 요약
- 자동 설치 전 동의 및 취소 흐름
- CPU native llama.cpp·Apple native MLX agent·NVIDIA Linux/WSL2 Docker worker 경로를 대칭 표시
- 동의 대상을 package·image·model revision·backend·config version까지 포함한 정확한 plan hash로 고정

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `frontend`
- 협업 역할: `hardware`, `backend`
- 리뷰 역할: `hardware`, `backend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 2**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `FE-01`
- `HW-01`
- `BE-01`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `HW-03`
- `BE-05`

## 구체적 완료 조건

- [ ] 동의 전에는 실행 API를 호출하지 않는다
- [ ] 진단 일부 실패 시 성공한 필드와 unknown·실패 이유를 함께 표시하고 설치 가능으로 오인시키지 않는다
- [ ] Docker Linux VM의 GPU를 호스트 GPU로 표시하지 않는다
- [ ] 위험·권한·롤백 정보를 한국어로 보여준다
- [ ] 취소 후 재진입해도 실행 상태가 생성되지 않는다
- [ ] 동의 이벤트에 계획 해시와 시간이 포함된다
- [ ] 동의 화면의 plan hash가 package·image·model revision·backend·config version 전체와 일치한다
- [ ] 계획 또는 version 하나라도 바뀌면 기존 동의와 실행 CTA가 무효화된다

## 테스트 / 증적

- 동의 전후 네트워크 요청 캡처
- 계획 변경·취소 UI 테스트 결과
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 진단·정확한 설치 계획/version hash·동의/재동의 UI와 계약 테스트
- 다음 issue ID: [FE-05 (#5)](https://github.com/eouya2/local-llm-compass/issues/5)

## 범위 제외

- 무인 자동 설치
- 호스트 관리자 권한 우회

---

# FE-03 — 추천 근거·지원 행렬·unknown 비교 화면 구현

- 역할: `frontend`
- 역할 step: `2`
- 리뷰어 역할: `recommendation`, `hardware`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `frontend`, `recommendation`, `evidence`, `ux`

## 목적

REC-07의 추천 입출력 계약을 기준으로 추론·LoRA·QLoRA 추천의 모델·선택 설정·근거·unknown 상태를 비교 가능하게 제공한다.

## 범위

- 후보 모델과 선택 설정 비교표
- 메모리 요구량 계산식과 여유 폭 표시
- 확인된 증거와 추정치의 시각적 분리
- revision·license 누락 차단 상태
- REC-07 계약 fixture를 사용하는 mock 화면

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `frontend`
- 협업 역할: `recommendation`, `hardware`
- 리뷰 역할: `recommendation`, `hardware` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 2**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `FE-01`
- `REC-07`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `REC-02`
- `REC-03`
- `REC-04`
- `REC-08`
- `BE-04`

## 구체적 완료 조건

- [ ] REC-07 schema의 mock 응답만으로 화면 구현과 컴포넌트 테스트가 가능하다
- [ ] 추론·LoRA·QLoRA 탭마다 모델과 선택 설정, 메모리 항목이 있다
- [ ] 지원·미지원·unknown 세 상태가 색 외 텍스트로도 구분된다
- [ ] 근거 링크와 수집 시각을 표시한다
- [ ] 추정치에는 가정과 오차 범위를 표시한다
- [ ] revision 또는 license가 없으면 실행 CTA를 비활성화한다
- [ ] 추천 순위와 설정 변경 이유를 사용자에게 설명한다

## 테스트 / 증적

- REC-07 계약 fixture 기반 세 작업 유형 스냅샷 테스트
- 접근성 검사와 BE-04 실제 추천 HTTP endpoint 연결·snapshot 렌더링 기록
- 구현 완료 증적과 실제 API 통합 검증 증적을 구분한다
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 모델+설정+근거·지원 상태 비교 UI와 REC-07 fixture snapshot
- 다음 issue ID: [FE-04 (#4)](https://github.com/eouya2/local-llm-compass/issues/4), [FE-05 (#5)](https://github.com/eouya2/local-llm-compass/issues/5), [INF-03 (#25)](https://github.com/eouya2/local-llm-compass/issues/25)

## 범위 제외

- 추천 점수와 설정 선택 알고리즘 구현
- 모델 라이선스 법률 판단

---

# FE-04 — 추론·학습 작업 제출 및 진행 대시보드 구현

- 역할: `frontend`
- 역할 step: `3`
- 리뷰어 역할: `backend`, `infrastructure`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `frontend`, `jobs`, `dashboard`, `auth`

## 목적

BE-01과 REC-07 계약을 기준으로 인증된 사용자가 추천 모델·선택 설정을 검토해 작업을 제출하고 상태·로그·산출물을 추적할 수 있게 한다.

## 범위

- 작업 생성 폼과 최종 모델·설정 확인
- queued/running/succeeded/failed/cancelled 상태
- 권한이 반영된 로그·산출물 조회
- 재시도와 취소 UX
- 계약 fixture를 사용하는 mock 작업 흐름
- agent/worker 연결 끊김·lease 만료·timeout·취소 접수/완료·안전한 재시도 표시
- 진단→추천→동의→실행→artifact 이력 연결

- training 작업의 versioned example dataset 선택과 format·license·source·split·size 확인
## 담당 / 협업 / 리뷰 역할

- 담당 역할: `frontend`
- 협업 역할: `backend`, `infrastructure`
- 리뷰 역할: `backend`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 3**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `BE-01`
- `REC-07`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `FE-03`
- `BE-04`
- `BE-05`
- `REC-08`
- `HW-04`

## 구체적 완료 조건

- [ ] BE-01·REC-07 계약 mock만으로 제출·상태·실패 화면 구현을 완료할 수 있다
- [ ] 중복 제출을 막는 idempotency 상태를 표시한다
- [ ] 다른 사용자의 작업 URL 접근 시 내용을 노출하지 않는다
- [ ] 상태 전이를 실시간 또는 안전한 polling으로 갱신한다
- [ ] 실패 원인과 재시도 가능 여부를 한국어로 표시한다
- [ ] 취소 요청의 접수와 실제 종료를 구분한다
- [ ] 민감 토큰이 로그 화면에 렌더링되지 않는다
- [ ] 연결 끊김·timeout·취소 요청·실제 종료·재시도 가능 상태를 서로 다른 한국어 상태로 표시한다
- [ ] 이력에서 진단 snapshot·추천 revision·동의 plan hash·artifact checksum을 따라갈 수 있다

- [ ] training 제출 전 dataset_id/revision·JSONL format·license·source·split·size를 표시한다
- [ ] 승인된 예제 dataset만 선택 가능하며 dataset 변경 시 기존 동의·job draft를 무효화한다
## 테스트 / 증적

- 계약 fixture 기반 작업 상태 전이 컴포넌트 테스트
- 실제 BE-04·REC-05 연동의 권한 오류·실패·취소 브라우저 테스트 영상
- 구현 완료 증적과 실제 서비스 통합 검증 증적을 구분한다
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 작업 제출·상태·취소·연결 끊김·재시도·이력 UI 컴포넌트
- 다음 issue ID: [FE-05 (#5)](https://github.com/eouya2/local-llm-compass/issues/5), [INF-05 (#27)](https://github.com/eouya2/local-llm-compass/issues/27)

## 범위 제외

- 임의 사용자 dataset upload·정제 UI
- 작업 실행기 자체 구현
- 학습 결과 품질 평가

---

# FE-05 — 한국어 사용자 여정 E2E와 접근성 회귀 검증

- 역할: `frontend`
- 역할 step: `4`
- 리뷰어 역할: `infrastructure`, `backend`
- 우선순위: `P0`
- 마일스톤: `M3 통합·평가`
- 라벨: `frontend`, `e2e`, `accessibility`, `evidence`

## 목적

하드웨어 입력부터 동의, 추천, 가이드북 확인, 작업 제출, 결과 확인까지 한국어 핵심 여정을 실제 서비스 조합에서 검증한다.

## 범위

- 정상·unknown·미지원 하드웨어 여정
- 설치 동의 거부와 변경된 계획 재동의
- 추천 결과와 FE-06 맞춤 가이드북 연결
- 작업 성공·실패·권한 오류
- 접근성 및 반응형 회귀

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `frontend`
- 협업 역할: `infrastructure`, `backend`
- 리뷰 역할: `infrastructure`, `backend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 4**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `FE-02`
- `FE-03`
- `FE-04`
- `FE-06`
- `INF-04`
- M2 산출물과 고정 fixture로 검증 준비를 시작하고, 아래 통합 대상은 종료 전 실제 연결한다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `HW-05`
- `REC-05`
- `INF-02`

## 구체적 완료 조건

- [ ] 실제 web/api/postgres 환경에서 E2E가 수행된다
- [ ] 추천 결과에 맞는 FE-06 가이드북 콘텐츠가 표시되고 잘못된 조합은 노출되지 않는다
- [ ] mock만 통과하는 테스트를 핵심 성공 증적으로 쓰지 않는다
- [ ] 핵심 여정에 빈 assertion 또는 무조건 성공 단계가 없다
- [ ] 한국어 텍스트 잘림과 초점 순서를 검사한다
- [ ] 실패 시 스크린샷·trace·로그를 보존한다
- [ ] 재실행 명령과 fixture revision을 기록한다

## 테스트 / 증적

- CI E2E 실행 링크와 trace
- FE-06 콘텐츠 포함 접근성 리포트 및 실패 재현 절차
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 전체 한국어 사용자 흐름 E2E·접근성 trace와 실패 재현 자료
- 다음 issue ID: [INF-05 (#27)](https://github.com/eouya2/local-llm-compass/issues/27)

## 범위 제외

- 모든 브라우저 조합 지원
- 실제 GPU 성능 판정 대체

---

# BE-01 — 인증·인가 포함 API 계약과 오류 모델 설계

- 역할: `backend`
- 역할 step: `1`
- 리뷰어 역할: `frontend`, `infrastructure`
- 우선순위: `P0`
- 마일스톤: `M1 설계`
- 라벨: `backend`, `api`, `auth`, `design`

## 목적

사용자·호스트·카탈로그·추천·작업 API의 계약과 소유권 기반 인가 규칙을 먼저 고정한다.

## 범위

- OpenAPI 엔드포인트와 요청·응답 schema
- 세션 또는 토큰 인증 경계
- 리소스 소유권과 역할별 인가
- 일관된 오류 코드·request ID

- 첫 training input의 `dataset_id`, immutable `revision`, `format`, `checksum`, `license`, `source`, `split` metadata 계약
- 초기 지원 format은 각 row의 non-empty `text` 필드를 요구하는 versioned small example JSONL
## 담당 / 협업 / 리뷰 역할

- 담당 역할: `backend`
- 협업 역할: `frontend`, `infrastructure`
- 리뷰 역할: `frontend`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 1**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- 없음

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `HW-01`

## 구체적 완료 조건

- [ ] 모든 비공개 엔드포인트에 인증 요구가 명시된다
- [ ] 호스트와 작업의 소유권 검사가 계약에 포함된다
- [ ] 400/401/403/404/409 오류가 구분된다
- [ ] idempotency key 적용 대상이 정의된다
- [ ] frontend·infrastructure 리뷰가 기록된다
- [ ] 계약 lint와 예제 검증이 실제 실패 케이스를 포함한다

- [ ] dataset metadata 필수 필드와 JSONL `text` schema가 OpenAPI/JSON schema에 정의된다
- [ ] 누락 revision·checksum·license·source·split 또는 빈 text row를 계약 예제가 거부한다
## 테스트 / 증적

- OpenAPI lint 결과
- 인가 매트릭스와 계약 테스트 출력
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: OpenAPI·인증/인가·오류·agent/worker 등록/작업 계약과 fixture
- 다음 issue ID: [FE-02 (#2)](https://github.com/eouya2/local-llm-compass/issues/2), [FE-04 (#4)](https://github.com/eouya2/local-llm-compass/issues/4), [BE-02 (#7)](https://github.com/eouya2/local-llm-compass/issues/7), [BE-03 (#8)](https://github.com/eouya2/local-llm-compass/issues/8), [BE-04 (#9)](https://github.com/eouya2/local-llm-compass/issues/9), [BE-05 (#10)](https://github.com/eouya2/local-llm-compass/issues/10), [HW-02 (#13)](https://github.com/eouya2/local-llm-compass/issues/13), [REC-01 (#17)](https://github.com/eouya2/local-llm-compass/issues/17), [INF-01 (#23)](https://github.com/eouya2/local-llm-compass/issues/23), [INF-02 (#24)](https://github.com/eouya2/local-llm-compass/issues/24), [INF-03 (#25)](https://github.com/eouya2/local-llm-compass/issues/25), [INF-04 (#26)](https://github.com/eouya2/local-llm-compass/issues/26)

## 범위 제외

- 특정 외부 IdP 도입 확정
- UI 구현

---

# BE-02 — 사용자·호스트·모델·추천·작업 DB 스키마 설계

- 역할: `backend`
- 역할 step: `2`
- 리뷰어 역할: `recommendation`, `infrastructure`
- 우선순위: `P0`
- 마일스톤: `M1 설계`
- 라벨: `backend`, `database`, `schema`, `design`

## 목적

추적 가능한 추천과 작업 실행을 위해 핵심 엔터티, 상태, provenance, 감사 필드를 관계형 스키마로 정의한다.

## 범위

- users/hosts/capability_reports
- models/model_revisions/licenses/support_evidence
- recommendations/jobs/job_events
- 동의 기록과 계획 해시

- datasets/dataset_revisions와 source·license·split·checksum manifest 참조
- DB에는 dataset reference·manifest만 저장하고 raw training rows는 저장하지 않음
## 담당 / 협업 / 리뷰 역할

- 담당 역할: `backend`
- 협업 역할: `recommendation`, `infrastructure`
- 리뷰 역할: `recommendation`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 2**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `BE-01`

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `HW-01`
- `REC-01`
- `REC-07`

## 구체적 완료 조건

- [ ] 모델 revision과 license가 nullable하지 않도록 설계된다
- [ ] 추천 입력·알고리즘 버전·증거 snapshot을 보존한다
- [ ] 작업 상태 전이와 이벤트 순서 제약이 있다
- [ ] 사용자 삭제·보존 정책이 정의된다
- [ ] migration up/down 또는 복구 절차가 검증된다
- [ ] 대표 query의 index와 실행 계획이 기록된다

- [ ] dataset revision과 manifest reference가 job/recommendation snapshot에서 immutable FK로 보존된다
- [ ] raw JSONL row나 gated access token이 DB column·migration fixture에 저장되지 않는다
## 테스트 / 증적

- ERD와 migration 테스트
- 제약 위반 테스트 및 query plan
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: DB schema·migration·상태 전이·provenance/동의/실행 이력 모델
- 다음 issue ID: [BE-03 (#8)](https://github.com/eouya2/local-llm-compass/issues/8), [BE-04 (#9)](https://github.com/eouya2/local-llm-compass/issues/9), [BE-05 (#10)](https://github.com/eouya2/local-llm-compass/issues/10), [BE-06 (#11)](https://github.com/eouya2/local-llm-compass/issues/11), [INF-02 (#24)](https://github.com/eouya2/local-llm-compass/issues/24)

## 범위 제외

- 분석용 데이터 웨어하우스
- 개인정보 장기 보관 정책의 법률 확정

---

# BE-03 — 모델 카탈로그 API와 revision·license 검증 구현

- 역할: `backend`
- 역할 step: `3`
- 리뷰어 역할: `recommendation`, `frontend`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `backend`, `catalog`, `metadata`, `license`

## 목적

모델별 immutable revision, license, 파일 크기, 양자화, 프레임워크 지원 증거를 검증된 카탈로그로 제공한다.

## 범위

- 카탈로그 등록·조회·비활성화 API
- revision과 artifact checksum
- SPDX 또는 원문 license 식별자
- 지원 증거와 갱신 시각
- source URL·immutable revision·format·size/checksum·license·gated/access 조건

- versioned small example dataset metadata·manifest의 catalog 등록·조회·비활성화
## 담당 / 협업 / 리뷰 역할

- 담당 역할: `backend`
- 협업 역할: `recommendation`, `frontend`
- 리뷰 역할: `recommendation`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 3**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `BE-01`
- `BE-02`
- `REC-01`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `REC-06`
- `REC-07`

## 구체적 완료 조건

- [ ] revision 없는 모델 등록을 거부한다
- [ ] license 없는 모델 등록을 거부한다
- [ ] 동일 모델의 revision별 메타데이터를 분리한다
- [ ] 증거 출처와 확인 시각을 응답에 포함한다
- [ ] 비활성 모델은 새 추천에서 제외하되 과거 기록은 유지한다
- [ ] 권한 없는 카탈로그 변경을 차단한다
- [ ] catalog 응답에 source URL·immutable revision·format·size/checksum·license·gated 상태가 있다

- [ ] 초기 예제 dataset이 dataset_id·revision·JSONL format·checksum·license·source·split과 함께 catalog/fixture에 등록된다
## 테스트 / 증적

- API 계약·DB 통합 테스트
- 누락 메타데이터 거부 로그와 fixture
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 출처·revision·형식·크기·license·gated 상태를 검증하는 catalog API
- 다음 issue ID: [BE-04 (#9)](https://github.com/eouya2/local-llm-compass/issues/9), [BE-06 (#11)](https://github.com/eouya2/local-llm-compass/issues/11), [REC-02 (#18)](https://github.com/eouya2/local-llm-compass/issues/18), [REC-03 (#19)](https://github.com/eouya2/local-llm-compass/issues/19), [REC-04 (#20)](https://github.com/eouya2/local-llm-compass/issues/20), [REC-05 (#21)](https://github.com/eouya2/local-llm-compass/issues/21), [INF-02 (#24)](https://github.com/eouya2/local-llm-compass/issues/24), [INF-03 (#25)](https://github.com/eouya2/local-llm-compass/issues/25), [INF-04 (#26)](https://github.com/eouya2/local-llm-compass/issues/26), [REC-08 (#31)](https://github.com/eouya2/local-llm-compass/issues/31)

## 범위 제외

- 라이선스 적법성 최종 자문
- 모델 파일 미러링

---

# BE-04 — 추천 조회·snapshot 및 인증된 작업 제어 API 구현

- 역할: `backend`
- 역할 step: `4`
- 리뷰어 역할: `infrastructure`, `frontend`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `backend`, `jobs`, `auth`, `queue`

## 목적

REC-07 계약을 받는 얇은 추천 HTTP adapter와 저장된 추천 snapshot을 제공하고, 추론·LoRA·QLoRA 작업을 소유권·idempotency·상태 전이 규칙과 함께 안전하게 제어한다.

## 범위

- REC-07 입력/출력 계약을 노출하는 thin recommendation adapter·HTTP endpoint
- REC-08 알고리즘 호출 결과와 catalog/algorithm revision을 고정한 recommendation snapshot 저장
- 작업 생성·조회·취소·재시도 API
- 구성 snapshot과 artifact 참조
- 상태 전이 transaction
- 로그 조회 권한
- host agent·CUDA worker 등록/인증·lease·heartbeat·lifecycle과 허용 runner 선택
- disconnect·timeout·cancel·retry의 단일 실행 보장

- training job의 approved dataset reference·JSONL format 검증과 immutable job snapshot
## 담당 / 협업 / 리뷰 역할

- 담당 역할: `backend`
- 협업 역할: `infrastructure`, `frontend`
- 리뷰 역할: `infrastructure`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 4**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `BE-01`
- `BE-02`
- `REC-07`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `BE-03`
- `BE-05`
- `HW-04`
- `REC-08`

## 구체적 완료 조건

- [ ] REC-07 요청을 검증하고 REC-08 결과의 model·runner·config·근거·catalog/algorithm revision snapshot을 저장·조회한다
- [ ] 추천 알고리즘·점수 계산은 recommendation 모듈 소유이며 backend adapter가 재구현하지 않는다
- [ ] 동일 idempotency key의 중복 작업을 만들지 않는다
- [ ] 다른 사용자의 작업과 로그를 조회할 수 없다
- [ ] 허용되지 않은 상태 전이를 DB와 서비스 양쪽에서 거부한다
- [ ] 취소 요청과 worker 종료 이벤트를 분리 기록한다
- [ ] 재시도는 원본 revision과 입력 snapshot을 참조한다
- [ ] 민감값을 응답과 로그에서 마스킹한다
- [ ] agent와 worker는 장비·runner 유형별 최소 권한 credential로 자기 작업만 lease한다
- [ ] heartbeat 단절·lease 만료·timeout·취소·retry에서 한 작업이 동시에 두 번 실행되지 않는다

- [ ] training job은 활성 catalog dataset_id/revision과 허용 JSONL format만 수락한다
- [ ] dataset revision·checksum·split을 job snapshot에 고정하고 재시도에도 동일 reference를 사용한다
## 테스트 / 증적

- REC-07 계약 검증·REC-08 adapter integration·recommendation snapshot DB 테스트
- agent/worker lease 경쟁, heartbeat 단절, timeout, cancel/retry 상태 전이 테스트
- 동시성·인가 통합 테스트
- 상태 전이 및 재시도 이벤트 로그
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: thin recommendation HTTP adapter·stored snapshot과 agent/worker 작업 할당·lease·취소·retry API
- 다음 issue ID: [FE-03 (#3)](https://github.com/eouya2/local-llm-compass/issues/3), [FE-04 (#4)](https://github.com/eouya2/local-llm-compass/issues/4), [BE-06 (#11)](https://github.com/eouya2/local-llm-compass/issues/11), [HW-05 (#16)](https://github.com/eouya2/local-llm-compass/issues/16), [INF-02 (#24)](https://github.com/eouya2/local-llm-compass/issues/24), [INF-04 (#26)](https://github.com/eouya2/local-llm-compass/issues/26), [INF-05 (#27)](https://github.com/eouya2/local-llm-compass/issues/27), [INF-06 (#28)](https://github.com/eouya2/local-llm-compass/issues/28)

## 범위 제외

- 임의 사용자 dataset upload·정제·라벨링
- 분산 스케줄러 최적화
- GPU worker 구현

---

# BE-05 — 호스트 capability·설치 계획·동의 API 구현

- 역할: `backend`
- 역할 step: `3`
- 리뷰어 역할: `hardware`, `frontend`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `backend`, `hardware`, `consent`, `api`

## 목적

호스트 agent의 서명된 capability 보고와 설치 계획, 사용자 동의, 실행 요청을 변조 방지 가능한 흐름으로 관리한다.

## 범위

- capability report 수집·버전 검증
- 설치 계획 저장과 hash
- 동의 생성·철회·만료
- agent 실행 요청 조회
- package·image·model·backend·config version 전체를 plan hash와 동의에 결합

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `backend`
- 협업 역할: `hardware`, `frontend`
- 리뷰 역할: `hardware`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 3**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `BE-01`
- `BE-02`
- `HW-01`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `HW-03`

## 구체적 완료 조건

- [ ] 계획 hash가 바뀌면 동의가 자동 무효화된다
- [ ] 동의 없는 실행 요청 생성을 거부한다
- [ ] 오래된 schema와 replay 보고를 탐지한다
- [ ] Docker VM 보고를 호스트 보고로 승격하지 않는다
- [ ] 사용자와 host 소유권을 검증한다
- [ ] 동의·철회·실행 요청을 감사 이벤트로 남긴다
- [ ] 동의는 package·image·model·backend·config의 정확한 version 집합과 plan hash에 결합된다

## 테스트 / 증적

- 변조·replay·인가 실패 테스트
- 계획 hash와 동의 감사 로그
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: capability·정확한 plan/version hash·동의 binding·실행 요청 API
- 다음 issue ID: [FE-02 (#2)](https://github.com/eouya2/local-llm-compass/issues/2), [FE-04 (#4)](https://github.com/eouya2/local-llm-compass/issues/4), [BE-04 (#9)](https://github.com/eouya2/local-llm-compass/issues/9), [BE-06 (#11)](https://github.com/eouya2/local-llm-compass/issues/11), [INF-02 (#24)](https://github.com/eouya2/local-llm-compass/issues/24), [INF-04 (#26)](https://github.com/eouya2/local-llm-compass/issues/26)

## 범위 제외

- 호스트 명령 직접 실행
- 관리자 권한 자동 획득

---

# BE-06 — 추천·동의·작업 증적 번들 내보내기 구현

- 역할: `backend`
- 역할 step: `5`
- 리뷰어 역할: `recommendation`, `infrastructure`
- 우선순위: `P1`
- 마일스톤: `M3 통합·평가`
- 라벨: `backend`, `audit`, `evidence`, `export`

## 목적

평가와 재현을 위해 입력, unknown, 근거, 추정, 동의, 실행 결과를 한 번에 검증 가능한 증적 번들로 내보낸다.

## 범위

- JSON manifest와 schema version
- 추천·모델 revision·license·증거 snapshot
- 설치 동의와 작업 이벤트
- checksum과 redaction

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `backend`
- 협업 역할: `recommendation`, `infrastructure`
- 리뷰 역할: `recommendation`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 5**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `BE-02`
- `BE-04`
- M2 산출물과 고정 fixture로 검증 준비를 시작하고, 아래 통합 대상은 종료 전 실제 연결한다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `BE-03`
- `BE-05`
- `REC-05`
- `HW-05`
- `INF-04`

## 구체적 완료 조건

- [ ] 번들에 사용자 비밀과 인증 토큰이 포함되지 않는다
- [ ] 모든 artifact에 checksum 또는 명시적 absent 사유가 있다
- [ ] 근거와 추정 항목이 별도 필드로 유지된다
- [ ] unknown 입력이 누락값과 구분된다
- [ ] 재현 명령과 서비스 version이 포함된다
- [ ] 내보내기 권한과 감사 이벤트를 검증한다

## 테스트 / 증적

- golden manifest schema 테스트
- redaction 검사와 checksum 검증 결과
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 진단→추천→동의→실행→artifact 재현 bundle과 무결성 manifest
- 다음 issue ID: [INF-05 (#27)](https://github.com/eouya2/local-llm-compass/issues/27), [INF-06 (#28)](https://github.com/eouya2/local-llm-compass/issues/28)

## 범위 제외

- 원본 모델 가중치 포함
- 법적 감사 보고서 대체

---

# HW-01 — 호스트 하드웨어 capability 스키마와 감지 규칙 설계

- 역할: `hardware`
- 역할 step: `1`
- 리뷰어 역할: `backend`, `recommendation`
- 우선순위: `P0`
- 마일스톤: `M1 설계`
- 라벨: `hardware`, `detection`, `schema`, `design`

## 목적

추천과 설치 계획이 신뢰할 수 있도록 관찰 환경과 물리 호스트를 구분하여 CPU·메모리·GPU·OS·드라이버를 출처와 함께 표현한다.

## 범위

- capability schema와 schema_version
- macOS·Linux·Windows 감지 필드
- 물리 호스트와 VM/container 경계
- 감지 불가 시 unknown 규칙
- CPU 전용, Apple Silicon, 일반 NVIDIA dGPU, ARM64 DGX Spark, AMD iGPU/dGPU를 같은 계약으로 표현
- CPU 아키텍처·GPU vendor·메모리 pool·runtime backend를 독립 표현; WSL/VM/container 관찰 범위 보존
- 실행 검증 상태 NOT_TESTED를 unsupported와 분리

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `hardware`
- 협업 역할: `backend`, `recommendation`
- 리뷰 역할: `backend`, `recommendation` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 1**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- 없음

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- 없음

## 구체적 완료 조건

- [x] 총 메모리와 가용 메모리를 구분한다
- [x] GPU vendor·모델·VRAM·driver를 독립 필드로 둔다
- [x] Apple Silicon·DGX Spark 공유 메모리 및 AMD iGPU/dGPU 메모리 관계를 표현하고 중복 합산을 막는다
- [x] Docker Linux VM 내부 GPU를 물리 호스트 GPU로 간주하지 않는 규칙이 있다
- [x] 각 값에 probe 출처와 시간·신뢰도를 기록한다
- [ ] backend·recommendation 역할 리뷰가 완료된다
- [x] M5 Max·WSL AMD iGPU·DGX Spark JSON 3개와 CPU-only·NVIDIA dGPU/WSL2·AMD iGPU/dGPU·복수 GPU 합성 fixture를 같은 schema로 검증한다
- [x] 장비 부재 또는 미실행은 NOT_TESTED이며 unsupported로 변환하지 않는다

## 테스트 / 증적

- 플랫폼별 예제 report fixture
- VM/container 오분류 방지 규칙 테스트
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: CPU·Apple·NVIDIA·AMD 공통 capability schema와 플랫폼 fixture
- 다음 issue ID: [FE-01 (#1)](https://github.com/eouya2/local-llm-compass/issues/1), [FE-02 (#2)](https://github.com/eouya2/local-llm-compass/issues/2), [BE-01 (#6)](https://github.com/eouya2/local-llm-compass/issues/6), [BE-02 (#7)](https://github.com/eouya2/local-llm-compass/issues/7), [BE-05 (#10)](https://github.com/eouya2/local-llm-compass/issues/10), [HW-02 (#13)](https://github.com/eouya2/local-llm-compass/issues/13), [HW-03 (#14)](https://github.com/eouya2/local-llm-compass/issues/14), [REC-01 (#17)](https://github.com/eouya2/local-llm-compass/issues/17), [INF-03 (#25)](https://github.com/eouya2/local-llm-compass/issues/25), [INF-04 (#26)](https://github.com/eouya2/local-llm-compass/issues/26), [REC-07 (#30)](https://github.com/eouya2/local-llm-compass/issues/30)

## 범위 제외

- 설치 실행
- 성능 benchmark

## HW-01 산출물과 검토 상태

- 작업 브랜치: `feature/12-hardware-contract`
- [하드웨어 계약·실패 처리 규칙](https://github.com/eouya2/local-llm-compass/blob/feature/12-hardware-contract/docs/HARDWARE_CONTRACT.ko.md) / [JSON Schema](https://github.com/eouya2/local-llm-compass/blob/feature/12-hardware-contract/contracts/hardware-capability.schema.json)
- [환경별 예제 JSON 3개](https://github.com/eouya2/local-llm-compass/tree/feature/12-hardware-contract/contracts/examples/hardware) / [전체 Issue 의존성 표](https://github.com/eouya2/local-llm-compass/blob/feature/12-hardware-contract/docs/ISSUE_DEPENDENCIES.ko.md)
- 검증: JSON Schema Draft 2020-12 구조·타입·조건, 교차 필드/타임스탬프/플랫폼 fixture 단위 테스트, 의존성 DAG·생성 문서 최신성 검사
- M5 Max는 선택한 로컬 probe 정보만 observed. WSL/AMD는 reported, DGX Spark 사양은 reference이며 원격 실측과 구분한다.
- 실제 감지기·설치·모델 실행은 HW-02 이후 범위다. 모든 예제의 실행 결과는 NOT_TESTED다.
- backend·recommendation 담당자의 계약 검토가 남아 있으므로 Issue는 열린 상태로 유지한다.

---

# HW-02 — 플랫폼별 호스트 감지기와 agent/worker 경계 구현

- 역할: `hardware`
- 역할 step: `2`
- 리뷰어 역할: `backend`, `infrastructure`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `hardware`, `agent`, `mlx`, `detection`

## 목적

운영체제별 네이티브 probe로 CPU·Apple Silicon·NVIDIA·AMD capability를 수집하고, CPU/MLX host agent와 Linux/WSL2 CUDA worker의 실행·인증·lifecycle 경계를 구현한다.

## 범위

- Fastfetch 2.61.0 기준 로컬 수집·HW-01 정규화·JSON 파일 저장 (첫 구현)
- macOS system_profiler/sysctl 기반 probe
- Linux /proc·sysfs·vendor tool probe
- Windows system API 또는 PowerShell probe
- macOS MLX agent 실행 가능성 점검
- NVIDIA x86_64 dGPU/ARM64 Spark와 AMD iGPU/dGPU 구분; 정확한 장치·OS·driver·runtime 근거 수집
- AMD ROCm/HIP/Vulkan 후보의 설치·접근 여부와 작업별 호환성 분리; vendor만으로 지원/미지원 판단 금지

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `hardware`
- 협업 역할: `backend`, `infrastructure`
- 리뷰 역할: `backend`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 2**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `HW-01`
- `BE-01`
- 로컬 수집·정규화·파일 저장은 HW-01 계약만으로 먼저 구현한다. BE-01 의존성은 등록·인증·heartbeat 등 API 연결 부분에 적용한다.
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- 없음

## 구체적 완료 조건

- [x] probe 명령과 parser에 fixture 테스트가 있다
- [x] HW-01의 메모리 pool·unknown·출처 규칙을 지키고 AMD를 포함한 미구현 probe는 probe_not_implemented로 구분한다
- [x] 명령 실패를 0 또는 미지원으로 바꾸지 않고 unknown으로 기록한다
- [x] macOS agent가 Docker를 요구하지 않는다
- [x] Linux container/VM 신호를 report에 명시한다
- [x] 민감한 serial·사용자 경로는 수집하지 않는다
- [x] 동일 호스트 반복 감지의 안정성을 검증한다
- [ ] CPU/MLX는 host agent, CUDA는 Linux/WSL2 Docker worker가 실행한다는 ownership과 lifecycle을 코드 경계로 검증한다
- [ ] agent/worker 등록·인증·heartbeat·disconnect 상태가 BE-01 계약과 일치한다

## 2026-11-07 로컬 부분 구현 증적

- 브랜치: `feature/13-local-hardware-detector` (HW-01 기능 브랜치 기반, main/develop 미병합).
- Fastfetch 고정 stdin 설정·timeout·출력 크기 제한·HW-01 JSON 저장·오류/개인정보 처리 구현.
- Apple, Linux/Windows NVIDIA, ARM64 Spark, WSL AMD iGPU, Linux AMD dGPU, Intel, CPU-only 합성 fixture와 계약 검증. 원격 장비 실측과 구분한다.
- M5 Max에서 3회 수집·동일 값·스키마/의미 검사·선택 Fastfetch 필드 및 sysctl 대조 완료. Python 3.9/3.12 CLI 실행 확인.
- Linux container/VM은 양성 신호와 fixture로 확인. DGX Spark·WSL2+AMD의 실제 감지는 아래 2026-11-08 검증으로 확인; 일반 NVIDIA dGPU·AMD dGPU·Intel 실측은 후속이다.
- 가용 RAM·GPU VRAM/공유 pool·할당 한도·runtime 보강, 등록·인증·lifecycle은 후속이다. 이 Issue 전체를 닫지 않는다.
- [GitHub Actions](https://github.com/eouya2/local-llm-compass/actions/runs/42383788972): 구현 커밋 `2283a4f`, Ubuntu/macOS/Windows 각각 286 tests + Ruff 성공; JUnit artifact 3개.
- [로컬 실행법](https://github.com/eouya2/local-llm-compass/blob/feature/13-local-hardware-detector/agent/README.ko.md) / [M5 Max 실측](https://github.com/eouya2/local-llm-compass/blob/feature/13-local-hardware-detector/docs/evidence/hw02/M5_MAX.ko.md)

## 2026-11-08 DGX Spark·WSL2 실기기 검증

- 두 장비에서 Fastfetch 2.61.0 → HW-01 JSON 3회 저장, 값 안정성, 출처·scope·schema/format·의미 검사 통과.
- 각 장비에서 전체 292 tests + Ruff 통과. 명령 없음·실행 권한 거부·timeout·잘못된 JSON 실제 오류 smoke 모두 통과.
- Spark: aarch64, 20 physical/logical cores, NVIDIA GB10. WSL2: x86_64, Ryzen 7 8745HS 8/16 cores, Radeon 780M. OS가 조회한 RAM과 GPU/driver를 별도 시스템 조회로 대조했다.
- 제품 코드 수정 없이 검증했으며, 공식 binary digest·소스 hash·실측 보고서를 보존하고 원격 임시 환경을 제거했다.
- [실측·재현·한계 기록](https://github.com/eouya2/local-llm-compass/blob/feature/13-local-hardware-detector/docs/evidence/hw02/REMOTE.ko.md)
- GPU 가용량·공유 pool 보강, runtime/모델 실행, 등록·인증·lifecycle은 이번 검증 범위가 아니며 Issue는 열린 상태로 유지한다.

## 테스트 / 증적

- CPU·Apple·NVIDIA dGPU/WSL2·ARM64 Spark·AMD iGPU/dGPU fixture와 agent/worker lifecycle 계약 테스트
- 실제 플랫폼 또는 승인된 runner의 민감정보를 제거한 probe·정규화 report
- parser 단위 테스트와 privacy field 검사
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 플랫폼 probe, host agent 및 CUDA worker 경계·인증/lifecycle 계약 구현
- 다음 issue ID: [HW-03 (#14)](https://github.com/eouya2/local-llm-compass/issues/14), [HW-05 (#16)](https://github.com/eouya2/local-llm-compass/issues/16), [REC-02 (#18)](https://github.com/eouya2/local-llm-compass/issues/18), [REC-03 (#19)](https://github.com/eouya2/local-llm-compass/issues/19), [REC-04 (#20)](https://github.com/eouya2/local-llm-compass/issues/20), [REC-06 (#22)](https://github.com/eouya2/local-llm-compass/issues/22), [INF-02 (#24)](https://github.com/eouya2/local-llm-compass/issues/24), [INF-03 (#25)](https://github.com/eouya2/local-llm-compass/issues/25)

## 범위 제외

- 자동 패키지 설치
- Docker VM의 GPU를 호스트 capability로 판정

---

# HW-03 — 검증 가능한 설치 계획 생성기와 사용자 동의 경계 구현

- 역할: `hardware`
- 역할 step: `3`
- 리뷰어 역할: `frontend`, `backend`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `hardware`, `installer`, `consent`, `planning`

## 목적

환경을 변경하기 전에 필요한 패키지·버전·명령·권한·롤백을 고정된 계획으로 생성하고 사용자 동의를 강제한다.

## 범위

- 플랫폼·프레임워크별 install plan
- 명령 allowlist와 checksum
- 예상 디스크·권한·재시작 영향
- plan hash와 만료
- CPU native·Apple native·NVIDIA Linux/WSL2 worker별 설치 항목과 version 고정

- pinned model source/revision·download size·license·gated access·expected checksum과 approved dataset reference
## 담당 / 협업 / 리뷰 역할

- 담당 역할: `hardware`
- 협업 역할: `frontend`, `backend`
- 리뷰 역할: `frontend`, `backend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 3**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `HW-01`
- `HW-02`
- `REC-07`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `REC-06`

## 구체적 완료 조건

- [ ] 계획 생성 단계는 호스트를 변경하지 않는다
- [ ] 자동 설치 전에 명시적 사용자 동의가 필요하다
- [ ] 계획 내용이 바뀌면 재동의를 요구한다
- [ ] 각 명령의 목적과 롤백 절차가 있다
- [ ] 지원하지 않는 조합은 unknown 또는 blocked로 반환한다
- [ ] dry-run 결과와 실제 실행 입력을 동일 hash로 연결한다
- [ ] 동의 대상 plan에 package·image·model revision·runner/backend·config version과 checksum이 모두 고정된다

- [ ] install plan이 model source/revision·download size·license/access·checksum과 dataset_id/revision을 고정한다
- [ ] model 또는 dataset reference가 바뀌면 plan hash와 사용자 동의를 다시 요구한다
## 테스트 / 증적

- 동의 없는 실행 거부 테스트
- 계획 golden file·hash 변경·rollback 검토 기록
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 정확한 패키지·이미지·모델·version이 고정된 install plan과 rollback
- 다음 issue ID: [FE-02 (#2)](https://github.com/eouya2/local-llm-compass/issues/2), [BE-05 (#10)](https://github.com/eouya2/local-llm-compass/issues/10), [HW-04 (#15)](https://github.com/eouya2/local-llm-compass/issues/15), [HW-05 (#16)](https://github.com/eouya2/local-llm-compass/issues/16), [FE-06 (#29)](https://github.com/eouya2/local-llm-compass/issues/29)

## 범위 제외

- 무인 설치 기본값
- 사용자 승인 없는 sudo 실행

---

# HW-04 — 플랫폼별 격리 실행환경·runtime runner 구현

- 역할: `hardware`
- 역할 step: `4`
- 리뷰어 역할: `infrastructure`, `recommendation`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `hardware`, `isolation`, `llama.cpp`, `mlx-lm`

## 목적

추천된 runner와 동의된 정확한 계획에 따라 CPU llama.cpp, Apple MLX, NVIDIA Linux/WSL2 CUDA worker 격리환경과 runtime adapter를 생성하고 재현 가능한 실행 manifest를 남긴다.

## 범위

- CPU에서 필수 동작하는 llama.cpp build 또는 pinned binary environment와 runtime adapter
- 지원되는 Apple Silicon 장비가 있을 때의 선택적 macOS 네이티브 MLX Python environment와 runtime adapter
- 지원되는 NVIDIA 장비가 있을 때의 Linux/WSL2 Docker CUDA worker environment와 runtime adapter
- CPU/MLX native 격리 directory와 CUDA worker model_cache/worker_outputs volume 경계
- AMD는 정확한 GPU·OS·driver 지원 조합을 확인한 ROCm/HIP 또는 Vulkan adapter 후보로 검토하며 미검증 실행은 NOT_TESTED로 유지
- NVIDIA x86_64 dGPU와 ARM64 Spark의 패키지·메모리 구조를 구분
- runner 공통 start·stop·cancel·log 수집과 설치·실행·삭제·rollback 절차
- REC-06 metadata·license·backend 지원 계약의 소비

- 동의된 immutable model file 취득·checksum 검증·model별 분리 cache·부분 download cleanup/retry
- local gated-token 처리(repo/log/API plaintext 금지)와 approved dataset ref 해석
- training 전 JSONL non-empty text·malformed row·empty dataset·길이 제한 검증
## 담당 / 협업 / 리뷰 역할

- 담당 역할: `hardware`
- 협업 역할: `infrastructure`, `recommendation`
- 리뷰 역할: `infrastructure`, `recommendation` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 4**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `HW-03`
- `REC-06`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `REC-08`

## 구체적 완료 조건

- [ ] CPU llama.cpp 환경과 runtime adapter를 필수 경로로 구현한다
- [ ] 환경별 dependency version을 lock한다
- [ ] 실제 MLX 장비가 있으면 Linux Docker가 아닌 macOS 네이티브 agent로 MLX adapter를 검증한다
- [ ] 실제 MLX 장비가 없으면 MLX를 optional·미검증으로 기록하고 CPU 필수 경로 완료를 막지 않는다
- [ ] llama.cpp binary checksum과 build option을 기록한다
- [ ] 서로 다른 작업의 cache write 경계를 분리한다
- [ ] 부분 설치 실패 후 정리 절차를 검증한다
- [ ] 환경 manifest에 framework·revision·license 참조를 포함한다
- [ ] runner selector가 추천 결과와 capability로 CPU agent·MLX agent·CUDA worker 및 검증된 AMD adapter 중 허용된 실행기만 선택하고 미구현 경로는 이유를 반환한다
- [ ] NVIDIA 장비가 있으면 Linux/WSL2 CUDA worker를 검증하고 없으면 NOT_TESTED로 남긴다
- [ ] CPU/MLX native directory와 CUDA worker volume 사이에 cache·artifact 쓰기 경계를 강제한다
- [ ] 구현된 모든 runner가 동일한 start·stop·cancel·log 계약을 따르고 중단 후 잔류 process/container를 정리한다

- [ ] 동의된 model revision만 분리 cache에 내려받고 expected checksum 불일치를 실행 전에 거부한다
- [ ] 중단된 download의 partial file을 정리한 뒤 안전하게 retry하며 완성 artifact와 혼동하지 않는다
- [ ] gated token은 local secret source에서만 읽고 repo·log·API request/response plaintext에 남기지 않는다
- [ ] approved dataset ref를 resolve하고 JSONL empty·malformed·blank text·길이 초과 row를 training 전에 거부한다
## 테스트 / 증적

- runner selector table test와 가용 장비별 native/worker 실행 증적
- CPU llama.cpp adapter의 격리환경 생성·실행·재생성·삭제 로그
- 의존성 lock과 binary checksum
- MLX 장비가 있으면 네이티브 실행 로그, 없으면 optional 미검증 사유와 조건
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: runner selector와 CPU/MLX/CUDA 격리 runtime adapter·manifest
- 다음 issue ID: [FE-04 (#4)](https://github.com/eouya2/local-llm-compass/issues/4), [BE-04 (#9)](https://github.com/eouya2/local-llm-compass/issues/9), [HW-05 (#16)](https://github.com/eouya2/local-llm-compass/issues/16), [INF-02 (#24)](https://github.com/eouya2/local-llm-compass/issues/24), [INF-04 (#26)](https://github.com/eouya2/local-llm-compass/issues/26), [INF-05 (#27)](https://github.com/eouya2/local-llm-compass/issues/27), [INF-06 (#28)](https://github.com/eouya2/local-llm-compass/issues/28)

## 범위 제외

- 모델·설정 선택 알고리즘
- 임의 사용자 dataset upload·정제
- 모델 라이선스 승인 대행
- 전역 Python 환경 변경

---

# HW-05 — 실제 호스트 추론·학습 smoke 검증과 오분류 평가

- 역할: `hardware`
- 역할 step: `5`
- 리뷰어 역할: `recommendation`, `infrastructure`
- 우선순위: `P0`
- 마일스톤: `M3 통합·평가`
- 라벨: `hardware`, `smoke-test`, `gpu`, `evidence`

## 목적

실제 지원 호스트에서 감지값, 설치 계획, 격리환경, runtime adapter, 추론·학습 최소 작업이 일치하는지 검증하되 CPU 필수 경로와 MLX 선택 경로를 분리한다.

## 범위

- CPU llama.cpp 최소 추론 smoke 필수 검증
- 지원되는 실제 Apple Silicon 장비가 있을 때만 macOS MLX-LM 추론 및 가능한 최소 LoRA smoke
- CPU·GPU·가속기 실제 사용 확인
- 메모리 예측 대비 peak 측정
- NVIDIA Linux 또는 WSL2 Docker worker의 CUDA 추론과 가능한 LoRA/QLoRA 조건부 smoke

- versioned fixed small example dataset을 사용한 조건부 짧은 training과 adapter reload 검증
## 담당 / 협업 / 리뷰 역할

- 담당 역할: `hardware`
- 협업 역할: `recommendation`, `infrastructure`
- 리뷰 역할: `recommendation`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 5**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `HW-02`
- `HW-03`
- `HW-04`
- `REC-02`
- `REC-03`
- `REC-04`
- `INF-02`
- M2 산출물과 고정 fixture로 검증 준비를 시작하고, 아래 통합 대상은 종료 전 실제 연결한다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `BE-04`
- `INF-04`

## 구체적 완료 조건

- [ ] CPU llama.cpp에서 실제 토큰 생성을 필수 smoke로 완료한다
- [ ] 단순 import 성공을 smoke 성공으로 간주하지 않는다
- [ ] MLX 장비가 있으면 실제 토큰 생성 또는 최소 학습 step과 device 사용 증거를 수집한다
- [ ] MLX 장비가 없으면 MLX 결과를 optional·미검증으로 기록하고 전체 계획을 실패 처리하지 않는다
- [ ] Docker Linux VM 결과를 macOS/물리 호스트 GPU 증거로 쓰지 않는다
- [ ] 예측 메모리와 실제 peak 차이를 기록한다
- [ ] 실패 플랫폼도 원시 로그와 unknown/unsupported 판정을 보존한다
- [ ] CPU 소형 모델 추론은 장비 선택과 무관한 최소 필수 DoD다
- [ ] 가용 NVIDIA 장비에서는 CUDA worker 추론과 선택한 짧은 학습을 각각 검증하고 미보유 시 NOT_TESTED로 남긴다

- [ ] 실제 training을 수행하는 가용 장비에서는 고정 example dataset revision/hash를 기록한다
- [ ] 생성된 adapter를 새 process에서 reload해 최소 inference를 검증하며 미실행 플랫폼은 NOT_TESTED로 남긴다
## 테스트 / 증적

- 미보유 플랫폼 NOT_TESTED 기록과 unsupported 오분류 방지표
- CPU 필수 실행 명령·호스트 report·stdout/stderr·peak memory·생성 토큰
- 조건부 MLX 실행 로그 또는 장비 부재와 optional 미검증 기록
- checkpoint checksum과 오분류 표(학습 smoke 수행 시)
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: CPU 필수 및 가용 장비 조건부 MLX/CUDA 실제 실행·오분류 증적
- 다음 issue ID: [FE-05 (#5)](https://github.com/eouya2/local-llm-compass/issues/5), [BE-06 (#11)](https://github.com/eouya2/local-llm-compass/issues/11), [REC-05 (#21)](https://github.com/eouya2/local-llm-compass/issues/21), [INF-05 (#27)](https://github.com/eouya2/local-llm-compass/issues/27), [INF-06 (#28)](https://github.com/eouya2/local-llm-compass/issues/28)

## 범위 제외

- MLX 장비 확보를 계획 전체의 필수 gate로 강제
- 대규모 성능 benchmark
- 모든 GPU 세대 인증

---

# REC-01 — 추론·LoRA·QLoRA 지원 행렬과 증거 모델 설계

- 역할: `recommendation`
- 역할 step: `1`
- 리뷰어 역할: `hardware`, `backend`
- 우선순위: `P0`
- 마일스톤: `M1 설계`
- 라벨: `recommendation`, `support-matrix`, `evidence`, `design`

## 목적

첫날부터 placeholder hardware fixture로 지원 행렬 초안을 작성하고, HW-01 capability 계약 합의 후 프레임워크·OS·가속기·정밀도·작업 유형별 상태와 증거 필드를 동결한다.

## 범위

- 지원 행렬 dimension과 상태 enum
- 공식 문서·실측·코드 근거의 증거 등급
- 추정치 가정과 만료 규칙
- 모델 revision·license 필수 규칙
- CPU native llama.cpp·Apple native MLX·NVIDIA Linux/WSL2 CUDA runner dimension
- 호환성 상태와 실제 검증 상태 NOT_TESTED의 분리

- hardware 역할과 병렬 작성하는 day-one draft 및 HW-01 합의 후 freeze 절차
## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `hardware`, `backend`
- 리뷰 역할: `hardware`, `backend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 1**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- 없음

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `BE-01`
- `HW-01`

## 구체적 완료 조건

- [ ] 추론·LoRA·QLoRA를 별도 행렬로 관리한다
- [ ] supported/unsupported/unknown을 구분한다
- [ ] 근거와 추정을 별도 필드로 저장한다
- [ ] 근거에 URL 또는 artifact, 수집일, 적용 version이 있다
- [ ] revision 또는 license 없는 모델은 추천 가능 상태가 아니다
- [ ] hardware·backend 역할이 상태 전이 규칙을 리뷰한다
- [ ] supported/conditional/unsupported/unknown과 실제 검증 상태 NOT_TESTED를 별도 필드로 유지한다

- [ ] HW-01 완료 전에는 명시적 placeholder hardware fixture로 draft schema·예제를 검증한다
- [ ] HW-01 필드·단위·unknown 규칙 합의 후 계약 version을 올리고 frozen fixture를 기록한다
## 테스트 / 증적

- 행렬 schema와 대표 fixture
- 충돌 증거·만료·unknown 판정 테스트
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 작업별 지원/conditional/unknown/NOT_TESTED 상태와 증거 schema
- 다음 issue ID: [BE-02 (#7)](https://github.com/eouya2/local-llm-compass/issues/7), [BE-03 (#8)](https://github.com/eouya2/local-llm-compass/issues/8), [REC-02 (#18)](https://github.com/eouya2/local-llm-compass/issues/18), [REC-03 (#19)](https://github.com/eouya2/local-llm-compass/issues/19), [REC-04 (#20)](https://github.com/eouya2/local-llm-compass/issues/20), [REC-06 (#22)](https://github.com/eouya2/local-llm-compass/issues/22), [INF-03 (#25)](https://github.com/eouya2/local-llm-compass/issues/25), [INF-04 (#26)](https://github.com/eouya2/local-llm-compass/issues/26), [REC-07 (#30)](https://github.com/eouya2/local-llm-compass/issues/30), [REC-08 (#31)](https://github.com/eouya2/local-llm-compass/issues/31)

## 범위 제외

- 개별 모델 성능 순위 확정
- 법률적 라이선스 해석

---

# REC-02 — 추론 메모리 계산기와 호환성 판정 구현

- 역할: `recommendation`
- 역할 step: `3`
- 리뷰어 역할: `hardware`, `frontend`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `recommendation`, `inference`, `memory`, `compatibility`

## 목적

모델 가중치, KV cache, runtime overhead, unified/discrete memory를 반영해 추론 가능성과 여유 폭을 계산한다.

## 범위

- 양자화별 weight memory
- context·batch별 KV cache
- runtime·backend overhead
- 지원 행렬과 host capability 결합

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `hardware`, `frontend`
- 리뷰 역할: `hardware`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 3**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `REC-01`
- `REC-07`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `BE-03`
- `REC-06`
- `HW-02`

## 구체적 완료 조건

- [ ] 계산식과 모든 가정을 결과에 노출한다
- [ ] unknown 하드웨어 값을 0으로 대체하지 않는다
- [ ] Apple unified memory와 discrete VRAM 경로를 구분한다
- [ ] 모델 revision별 parameter·artifact metadata를 사용한다
- [ ] license 누락 모델을 실행 추천하지 않는다
- [ ] 실측 fixture와 오차 범위를 회귀 테스트한다
- [ ] CPU llama.cpp·Apple MLX·NVIDIA CUDA의 runner별 메모리 항목과 여유분을 같은 출력 계약으로 반환한다

## 테스트 / 증적

- 계산 단위 테스트와 경계값 표
- 실측 대비 예측 오차 fixture
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: CPU·MLX·CUDA 추론 메모리/호환성 계산 결과와 경계 fixture
- 다음 issue ID: [FE-03 (#3)](https://github.com/eouya2/local-llm-compass/issues/3), [HW-05 (#16)](https://github.com/eouya2/local-llm-compass/issues/16), [REC-05 (#21)](https://github.com/eouya2/local-llm-compass/issues/21), [INF-03 (#25)](https://github.com/eouya2/local-llm-compass/issues/25), [REC-08 (#31)](https://github.com/eouya2/local-llm-compass/issues/31)

## 범위 제외

- 토큰 품질 평가
- 다운로드 자동 승인

---

# REC-03 — LoRA 학습 메모리 계산기와 지원 판정 구현

- 역할: `recommendation`
- 역할 step: `3`
- 리뷰어 역할: `hardware`, `backend`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `recommendation`, `lora`, `memory`, `training`

## 목적

LoRA 학습의 base weights, adapter, gradients, optimizer, activations를 분해해 호스트별 실행 가능성을 판정한다.

## 범위

- rank·target module별 adapter memory
- optimizer·gradient memory
- sequence·micro-batch·checkpointing 영향
- MLX-LM 등 backend 지원 행렬

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `hardware`, `backend`
- 리뷰 역할: `hardware`, `backend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 3**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `REC-01`
- `REC-07`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `BE-03`
- `REC-06`
- `HW-02`

## 구체적 완료 조건

- [ ] 메모리 구성요소별 계산값을 반환한다
- [ ] 학습 지원이 확인되지 않으면 추론 지원으로 대체하지 않는다
- [ ] unknown optimizer/backend 정보는 unknown 판정에 반영한다
- [ ] revision과 license가 결과에 필수 포함된다
- [ ] OOM 여유 폭과 권장 micro-batch를 가정으로 표시한다
- [ ] 최소 실제 학습 smoke fixture로 계산을 검증한다
- [ ] Apple MLX LoRA와 NVIDIA CUDA PEFT LoRA의 backend·format·설정 제약을 분리한다

## 테스트 / 증적

- 계산·지원 판정 단위 테스트
- 실제 LoRA peak memory와 checkpoint 증적
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: MLX/CUDA LoRA 메모리·설정·지원 판정 결과와 경계 fixture
- 다음 issue ID: [FE-03 (#3)](https://github.com/eouya2/local-llm-compass/issues/3), [HW-05 (#16)](https://github.com/eouya2/local-llm-compass/issues/16), [REC-05 (#21)](https://github.com/eouya2/local-llm-compass/issues/21), [REC-08 (#31)](https://github.com/eouya2/local-llm-compass/issues/31)

## 범위 제외

- 학습 품질 보장
- full fine-tuning 계산

---

# REC-04 — QLoRA 학습 메모리 계산기와 backend 지원 판정 구현

- 역할: `recommendation`
- 역할 step: `3`
- 리뷰어 역할: `hardware`, `backend`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `recommendation`, `qlora`, `memory`, `training`

## 목적

양자화 base model과 adapter 학습의 backend별 실제 지원 여부 및 메모리 요구량을 근거 중심으로 계산한다.

## 범위

- 4/8-bit base weight와 quant metadata
- dequant buffer·optimizer·activation
- bitsandbytes/MLX 등 backend별 지원
- OS·GPU·driver 제약

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `hardware`, `backend`
- 리뷰 역할: `hardware`, `backend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 3**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `REC-01`
- `REC-07`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `BE-03`
- `REC-06`
- `HW-02`

## 구체적 완료 조건

- [ ] LoRA 계산을 이름만 바꿔 재사용하지 않고 QLoRA 추가 메모리를 반영한다
- [ ] backend 미지원은 메모리가 충분해도 unsupported로 판정한다
- [ ] 정보 부족은 unsupported가 아닌 unknown으로 유지한다
- [ ] 근거와 추정치를 응답에서 분리한다
- [ ] 모델 revision·license를 필수 검증한다
- [ ] 실제 지원 환경 smoke 또는 명시적 미검증 상태로 회귀 테스트한다
- [ ] Apple 양자화 LoRA와 NVIDIA bitsandbytes QLoRA를 같은 실행 경로로 취급하지 않는다

## 테스트 / 증적

- backend별 support fixture와 계산 테스트
- 실측 또는 미검증 근거표와 raw log
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: CUDA QLoRA 및 Apple 양자화 LoRA를 분리한 지원 판정 결과
- 다음 issue ID: [FE-03 (#3)](https://github.com/eouya2/local-llm-compass/issues/3), [HW-05 (#16)](https://github.com/eouya2/local-llm-compass/issues/16), [REC-05 (#21)](https://github.com/eouya2/local-llm-compass/issues/21), [REC-08 (#31)](https://github.com/eouya2/local-llm-compass/issues/31)

## 범위 제외

- 지원되지 않는 macOS 경로의 강제 우회
- 양자화 품질 보장

---

# REC-05 — 근거 기반 추천 랭킹과 설명·unknown 정책 통합

- 역할: `recommendation`
- 역할 step: `5`
- 리뷰어 역할: `frontend`, `backend`
- 우선순위: `P0`
- 마일스톤: `M3 통합·평가`
- 라벨: `recommendation`, `ranking`, `explainability`, `evaluation`

## 목적

REC-08 선택 알고리즘을 실제 계산기·지원 행렬·smoke 결과와 통합해 사용자 목표와 하드웨어에 맞는 모델, 선택 설정, 근거를 함께 반환한다.

## 범위

- hard constraint와 soft score 분리
- 추론·LoRA·QLoRA별 모델+설정 조합 랭킹
- unknown penalty와 추가정보 요청
- 선택 근거, 대안 및 불추천 사유

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `frontend`, `backend`
- 리뷰 역할: `frontend`, `backend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 5**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `REC-02`
- `REC-03`
- `REC-04`
- `REC-08`
- M2 산출물과 고정 fixture로 검증 준비를 시작하고, 아래 통합 대상은 종료 전 실제 연결한다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `BE-03`
- `HW-05`
- `INF-04`

## 구체적 완료 조건

- [ ] 응답마다 선택 모델, 실행·학습 설정, 선택 근거를 함께 반환한다
- [ ] 미지원 hard constraint 조합을 상위 추천하지 않는다
- [ ] unknown을 허위 추정으로 채우지 않고 필요한 질문을 반환한다
- [ ] 증거 기반 점수와 추정 기반 점수를 구분한다
- [ ] 각 조합에 revision·license·지원 행렬 snapshot이 있다
- [ ] 동일 입력·catalog revision·알고리즘 버전에서 결과가 재현된다
- [ ] 실제 smoke 결과와 추천의 false-positive/false-negative를 평가한다
- [ ] GPU 결과가 없어도 CPU 소형 모델 추천·설정·근거 경로가 완결된다
- [ ] MLX/CUDA는 실제 장비 증거가 없으면 NOT_TESTED로 반환하고 지원 완료를 주장하지 않는다

## 테스트 / 증적

- 고정 fixture 모델+설정 ranking 회귀 테스트
- 추천-vs-smoke 혼동행렬과 모델·설정·근거 응답 snapshot
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 실제 catalog/smoke와 연결된 모델+설정+근거·대안 최종 추천
- 다음 issue ID: [FE-05 (#5)](https://github.com/eouya2/local-llm-compass/issues/5), [BE-06 (#11)](https://github.com/eouya2/local-llm-compass/issues/11), [INF-05 (#27)](https://github.com/eouya2/local-llm-compass/issues/27)

## 범위 제외

- 사용자 취향 자동 학습
- 라이선스 최종 법률 판단

---

# REC-06 — 플랫폼별 metadata·license·runner 지원 계약

- 역할: `recommendation`
- 역할 step: `2`
- 리뷰어 역할: `hardware`, `infrastructure`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `recommendation`, `open-source`, `license`, `contract`

## 목적

CPU llama.cpp·Apple MLX-LM·NVIDIA CUDA runner의 source·revision·license·format·backend 지원 계약을 대칭 정의하고 runtime 구현은 HW-04 경계로 분리한다.

## 범위

- upstream 저장소와 pinned revision
- 프로젝트 및 의존 라이선스 기록
- backend별 지원 상태·필수 입력·출력·실행 제약 계약
- CPU 필수 llama.cpp와 장비 조건부 MLX-LM 지원 정책
- NVIDIA dGPU/Spark와 AMD iGPU/dGPU를 분리한 OS·아키텍처·driver·runtime·작업별 지원표
- AMD ROCm/HIP/Vulkan은 후보이며 inference/LoRA/QLoRA 각각의 근거·미구현·NOT_TESTED를 구분
- 수업 자료 대비 미사용 확인

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `hardware`, `infrastructure`
- 리뷰 역할: `hardware`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 2**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `REC-01`
- `REC-07`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `HW-02`

## 구체적 완료 조건

- [ ] llama.cpp의 pinned revision·license·backend 지원 계약을 필수로 기록한다
- [ ] MLX-LM의 pinned revision·license·지원 계약을 기록하되 실제 장비 검증은 optional 조건으로 표시한다
- [ ] backend 지원·미지원·unknown 판정과 근거 필드를 정의한다
- [ ] runtime adapter 구현 소유가 HW-04임을 계약과 인수 기준에 명시한다
- [ ] 실제 MLX 장비 부재가 CPU llama.cpp 기반 계획 전체를 막지 않는다
- [ ] 강의계획서·과제 목록 등 확인 가능한 자료로 수업 미사용을 기록한다
- [ ] 확인 자료가 부족하면 미사용을 단정하지 않고 unknown으로 남긴다
- [ ] CPU llama.cpp·Apple MLX-LM·NVIDIA CUDA llama.cpp/PEFT의 source·revision·license·format·runner 계약을 대칭 기록한다
- [ ] 실제 MLX/CUDA 장비가 없으면 계약 검증은 가능하되 실행 상태는 NOT_TESTED다

## 테스트 / 증적

- CPU·Apple·NVIDIA·AMD source/revision/license/runner 계약 matrix 검증
- upstream URL·revision·license snapshot과 backend 계약 schema 검증
- CPU required·MLX optional 판정 fixture와 수업 미사용 확인표
- HW-04 adapter가 소비할 계약 예제 검증
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 플랫폼별 source/revision/license/format/runner 지원 계약
- 다음 issue ID: [BE-03 (#8)](https://github.com/eouya2/local-llm-compass/issues/8), [HW-03 (#14)](https://github.com/eouya2/local-llm-compass/issues/14), [HW-04 (#15)](https://github.com/eouya2/local-llm-compass/issues/15), [REC-02 (#18)](https://github.com/eouya2/local-llm-compass/issues/18), [REC-03 (#19)](https://github.com/eouya2/local-llm-compass/issues/19), [REC-04 (#20)](https://github.com/eouya2/local-llm-compass/issues/20), [INF-04 (#26)](https://github.com/eouya2/local-llm-compass/issues/26), [FE-06 (#29)](https://github.com/eouya2/local-llm-compass/issues/29)

## 범위 제외

- runtime adapter·설치·실행 구현
- 오픈소스 프로젝트 재배포 정책 확정
- 수업 자료가 없을 때 미사용 단정

---

# INF-01 — 저장소 main/develop 협업·PR 리뷰 규칙 구성

- 역할: `infrastructure`
- 역할 step: `1`
- 리뷰어 역할: `backend`, `frontend`
- 우선순위: `P0`
- 마일스톤: `M1 설계`
- 라벨: `infrastructure`, `github`, `collaboration`, `review`

## 목적

5인 팀이 개인별 변경 이력을 남기고 develop 통합 후 main으로 승격하는 검토 가능한 협업·리뷰 규칙과 적용 준비 상태를 확정한다.

## 범위

- main/develop PR 중심 협업 규칙 문서화
- 다른 역할의 필수 리뷰와 status check 준비 기준
- CODEOWNERS 역할 매핑
- issue 연결·종료 절차
- 서버측 보호 적용 전에도 지킬 수 있는 리뷰 운영 절차

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `backend`, `frontend`
- 리뷰 역할: `backend`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 1**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- 없음

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `BE-01`
- `FE-01`

## 구체적 완료 조건

- [ ] main과 develop에 직접 push하지 않는 협업 규칙을 문서화한다
- [ ] 두 branch의 모든 변경을 PR과 다른 역할의 리뷰 기록으로 진행한다
- [ ] 작성자 본인의 승인만으로 merge하지 않는 운영 절차를 기록한다
- [ ] 역할 기반 CODEOWNERS 초안을 둔다
- [ ] 검증된 CI만 required check 후보로 삼는 준비 기준을 기록한다
- [ ] develop 대상 PR의 Closes가 자동 종료를 보장하지 않음을 명시한다
- [ ] merge 후 issue 상태를 확인하고 필요 시 수동 close하는 절차를 둔다
- [ ] 현재 권한과 요금제에서 수행 가능한 규칙·리뷰 준비 항목만 완료 조건으로 판정한다

## 테스트 / 증적

- 협업 규칙·CODEOWNERS·리뷰 준비 체크리스트
- 샘플 PR의 다른 역할 review·status check·merge·수동 close 기록
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: PR·타역할 리뷰·issue 종료·required-check 준비 협업 규칙
- 다음 issue ID: [INF-02 (#24)](https://github.com/eouya2/local-llm-compass/issues/24), [INF-03 (#25)](https://github.com/eouya2/local-llm-compass/issues/25), [INF-04 (#26)](https://github.com/eouya2/local-llm-compass/issues/26), [INF-07 (#32)](https://github.com/eouya2/local-llm-compass/issues/32)

## 범위 제외

- 조건부 서버 branch protection 실제 적용(INF-07)
- GitHub 계정 assignee 지정
- private 저장소 공개 전환
- 승인되지 않은 유료 요금제 전환

---

# INF-02 — web·api·postgres 3서비스 통신과 영속 볼륨 구성

- 역할: `infrastructure`
- 역할 step: `2`
- 리뷰어 역할: `backend`, `hardware`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `infrastructure`, `containers`, `postgres`, `networking`

## 목적

최소 web, api, postgres 세 서비스를 재현 가능하게 기동하고 서비스 간 통신·health·DB 영속성을 검증한다.

## 범위

- compose 또는 동등한 로컬 orchestration
- 서비스 DNS와 최소 공개 포트
- postgres named volume
- healthcheck와 startup dependency
- host agent 인증 연결과 선택형 NVIDIA CUDA worker profile·lifecycle
- run_artifacts·postgres_data·model_cache/worker_outputs 영속 경계

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `backend`, `hardware`
- 리뷰 역할: `backend`, `hardware` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 2**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `BE-01`
- `BE-02`
- `INF-01`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `BE-03`
- `BE-04`
- `BE-05`
- `HW-02`
- `HW-04`

## 구체적 완료 조건

- [ ] web이 api service name으로 통신한다
- [ ] api가 postgres service name으로 연결한다
- [ ] postgres 데이터가 재기동 후 유지된다
- [ ] DB 포트는 필요하지 않으면 host에 공개하지 않는다
- [ ] healthcheck가 단순 process 존재가 아닌 기능 응답을 확인한다
- [ ] 초기화·재기동·볼륨 검증 명령을 문서화한다
- [ ] CPU/MLX 실행에는 CUDA worker를 시작하지 않고 NVIDIA 경로에서만 인증된 worker profile을 기동한다
- [ ] 컨테이너 재생성 후 DB 이력과 완료 artifact checksum이 유지된다

## 테스트 / 증적

- Compose 재생성 전후 DB row·artifact checksum·worker volume 비교
- 세 서비스 상태와 실제 HTTP/SQL 통신 로그
- 재기동 전후 데이터 checksum
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: web/api/db와 선택형 CUDA worker Compose·통신·volume 검증 환경
- 다음 issue ID: [FE-05 (#5)](https://github.com/eouya2/local-llm-compass/issues/5), [HW-05 (#16)](https://github.com/eouya2/local-llm-compass/issues/16), [INF-03 (#25)](https://github.com/eouya2/local-llm-compass/issues/25), [INF-05 (#27)](https://github.com/eouya2/local-llm-compass/issues/27), [INF-06 (#28)](https://github.com/eouya2/local-llm-compass/issues/28)

## 범위 제외

- Docker VM GPU를 호스트 GPU로 판정
- production HA 구성

---

# INF-03 — 서로 다른 5개 GitHub Actions workflow 구축

- 역할: `infrastructure`
- 역할 step: `2`
- 리뷰어 역할: `backend`, `frontend`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `infrastructure`, `github-actions`, `ci`, `evidence`

## 목적

main/develop의 PR·push와 모듈별 제품 경로에 반응하도록 준비된 5개 CI workflow를 각 모듈의 첫 실제 코드+테스트 PR부터 활성 검증한다. 제품이 없는 현재의 자동 트리거 준비 상태나 workflow 파일 존재만으로 성공을 주장하지 않는다.

## 범위

- `frontend-test.yml` — UI lint·test·build
- `backend-test.yml` — API 테스트와 DB migration `upgrade head → downgrade base → upgrade head`
- `agent-test.yml` — host detection·설치·실행 경계 테스트
- `recommendation-test.yml` — 추천 계약·계산·선택 알고리즘 경계값
- `integration-test.yml` — Compose 서비스 통신·볼륨·E2E
- main/develop `pull_request`·`push`와 모듈별 제품 경로 필터
- 각 제품 준비 PR에서 제품·테스트·공통 계약 경로와 해당 `.github/workflows/*.yml` own workflow 파일 자체 경로를 필터에 추가

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `backend`, `frontend`
- 리뷰 역할: `backend`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 2**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `FE-01`
- `BE-01`
- `HW-01`
- `REC-01`
- `REC-07`
- `INF-01`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `FE-03`
- `BE-03`
- `HW-02`
- `REC-02`
- `REC-08`
- `INF-02`

## 구체적 완료 조건

- [ ] 다섯 workflow에 main/develop 대상 `pull_request`·`push`와 모듈별 경로 자동 트리거 준비가 유지된다
- [ ] 초기 준비 상태에서는 workflow 파일 자체 경로만으로 제품 테스트 workflow가 실행되지 않는다
- [ ] 각 모듈의 첫 실제 코드+테스트 PR에서 제품·테스트·공통 계약 경로와 해당 `.github/workflows/*.yml` own workflow 파일 자체 경로를 필터에 추가하고 실제 테스트를 실행한다
- [ ] `frontend-test.yml`이 실제 UI 코드의 lint·test·build를 실행한다
- [ ] `backend-test.yml`이 실제 API 테스트와 DB migration `upgrade head → downgrade base → upgrade head`를 검증한다
- [ ] `agent-test.yml`이 실제 host 감지 parser와 설치·실행 경계 fixture를 검증한다
- [ ] `recommendation-test.yml`이 실제 추천 계약·메모리·지원 행렬·선택 알고리즘 경계값을 검증한다
- [ ] `integration-test.yml`이 제품 통합 코드가 준비된 PR부터 web/api/postgres 통신·볼륨·핵심 E2E를 검증한다
- [ ] 테스트 0개, 빈 assertion, 무조건 성공 명령을 성공으로 처리하지 않는다
- [ ] workflow별 최초 실제 실행의 검사 대상 수·테스트 수·원시 로그를 보존한다
- [ ] integration workflow가 실제 Compose web/api/db 통신과 volume persistence 실패를 검출한다

- [ ] recommendation workflow가 REC-08 실제 선택 알고리즘 테스트를 실행해야 완료된다
- [ ] integration workflow가 INF-02 실제 Compose web/api/db 기동·통신·영속성 검증을 실행해야 완료된다
## 테스트 / 증적

- 각 모듈 첫 코드+테스트 PR의 제품·테스트·공통 계약·own workflow 파일 경로 필터 diff와 해당 workflow run URL·artifact
- backend migration `upgrade head → downgrade base → upgrade head` 원시 로그
- 현재 자동 트리거·경로 필터 준비는 설정 증적이며 제품 테스트 성공 증적이 아님을 명시한다
- 의도적 실패 red와 수정 후 green을 포함한 M3 최종 CI 증적은 INF-05에서 묶는다
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 5개 실제 workflow의 경로·테스트·실패 검출·artifact 계약
- 다음 issue ID: [INF-04 (#26)](https://github.com/eouya2/local-llm-compass/issues/26), [INF-05 (#27)](https://github.com/eouya2/local-llm-compass/issues/27), [INF-07 (#32)](https://github.com/eouya2/local-llm-compass/issues/32)

## 범위 제외

- 제품 모듈·테스트가 없는 현재 상태를 CI 성공으로 처리
- 초기 준비 단계에서 workflow 파일 자체 변경만으로 제품 성공을 주장
- M3 최종 red→green·전체 workflow 증적 취합(INF-05)
- 배포 workflow(INF-08)
- 모델·프레임워크 라이선스 검증(REC-06)
- 형식만 다른 중복 workflow

---

# INF-04 — 실데이터형 fixture와 비어 있지 않은 테스트 증적 체계

- 역할: `infrastructure`
- 역할 step: `2`
- 리뷰어 역할: `recommendation`, `hardware`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `infrastructure`, `testing`, `fixtures`, `evidence`

## 목적

M1 계약을 소비하는 M2 공통 fixture·test scaffold·증적 schema를 조기에 제공해 실제 모듈을 기다리지 않고 병렬 구현하게 한다.

## 범위

- 모델 revision/license fixture
- host capability와 unknown fixture
- 작업 상태·권한 fixture
- 증적 manifest와 retention

- valid·malformed·empty·blank-text·length-limit JSONL dataset fixture와 versioned manifest/license/source/split
## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `recommendation`, `hardware`
- 리뷰 역할: `recommendation`, `hardware` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 2**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `BE-01`
- `HW-01`
- `REC-01`
- `REC-07`
- `INF-01`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `BE-03`
- `BE-04`
- `BE-05`
- `REC-06`
- `HW-04`
- `INF-03`

## 구체적 완료 조건

- [ ] fixture에 출처·revision·생성 스크립트가 있다
- [ ] happy path만 아니라 unknown·unsupported·인가 실패가 포함된다
- [ ] 테스트 수가 0이면 CI가 실패한다
- [ ] skip·xfail 사유와 만료일을 검사한다
- [ ] secret-scrubbed 필수 XML·test report·증적 manifest만 CI artifact로 저장한다
- [ ] 원시 runtime/service 로그를 무차별 업로드하지 않고 실패 재현에 필요한 최소 요약·참조만 보존한다
- [ ] 비밀·개인정보 fixture 사용을 정적 검사한다
- [ ] M1 계약만으로 M2 각 모듈이 사용할 고정 fixture와 scaffold를 제공한다
- [ ] 최종 실제 run URL·red→green 판정은 INF-05 소유이며 이 Issue에서 완료 주장하지 않는다

- [ ] valid example dataset과 malformed·empty·blank-text·length-limit fixture가 고정 revision/checksum으로 제공된다
- [ ] fixture manifest에 license·source·split이 있고 실제 사용자·개인정보 data를 포함하지 않는다
## 테스트 / 증적

- M2 fixture consumer smoke와 schema drift 실패 사례
- fixture manifest와 schema 검증
- 0-test·expired-skip·secret 탐지 실패 사례
- 증적에는 실행 명령, 적용 revision, 날짜, secret-scrubbed XML/report/manifest와 성공·실패 요약을 포함한다. 원시 runtime/service 로그는 무차별 업로드하지 않는다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: M2 공통 fixture/scaffold·0-test 방지·증적 manifest schema
- 다음 issue ID: [FE-05 (#5)](https://github.com/eouya2/local-llm-compass/issues/5), [BE-06 (#11)](https://github.com/eouya2/local-llm-compass/issues/11), [HW-05 (#16)](https://github.com/eouya2/local-llm-compass/issues/16), [REC-05 (#21)](https://github.com/eouya2/local-llm-compass/issues/21), [INF-05 (#27)](https://github.com/eouya2/local-llm-compass/issues/27)

## 범위 제외

- 실사용자 데이터 복제
- 원본 모델 대용량 artifact 영구 보관

---

# INF-05 — 통합 E2E와 5인 개인별 PR 이력 평가

- 역할: `infrastructure`
- 역할 step: `3`
- 리뷰어 역할: `frontend`, `backend`, `hardware`, `recommendation`
- 우선순위: `P0`
- 마일스톤: `M3 통합·평가`
- 라벨: `infrastructure`, `e2e`, `team`, `evaluation`

## 목적

서비스 전체 성공·실패 경로와 5개 CI의 최종 red→green 증적을 검증하고, 5인 팀 각자의 독립 PR·리뷰·기여 이력을 평가 증적으로 묶는다.

## 범위

- 호스트 등록→추천→동의→작업→증적 E2E
- 권한·unknown·미지원 실패 경로
- 5개 workflow의 실제 제품 테스트 최종 증적
- 개인별 PR과 review 매핑
- 최종 평가 manifest
- 깨끗한 로컬 환경의 진단→목적→catalog/model/config 추천→한국어 가이드/install plan→동의→격리 setup→CPU 실행→이력/artifact 재현
- web/api/db 실제 통신과 컨테이너 재생성 후 DB/artifact 영속성

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `frontend`, `backend`, `hardware`, `recommendation`
- 리뷰 역할: `frontend`, `backend`, `hardware`, `recommendation` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 3**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `INF-02`
- `INF-03`
- `INF-04`
- `FE-04`
- `BE-04`
- `HW-04`
- `REC-08`
- M2 산출물과 고정 fixture로 검증 준비를 시작하고, 아래 통합 대상은 종료 전 실제 연결한다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `FE-05`
- `BE-06`
- `HW-05`
- `REC-05`

## 구체적 완료 조건

- [ ] web/api/postgres 실제 조합에서 핵심 E2E가 통과한다
- [ ] 호스트 smoke 증거와 UI E2E 증거를 구분한다
- [ ] 5개 workflow 각각 실제 제품 테스트가 있는 PR 자동 트리거 성공 run을 보존한다
- [ ] 5개 workflow 각각 의도적 실패 red와 수정 후 green의 연결 증적이 있다
- [ ] 현재 제품 없는 준비 workflow의 실행 또는 미실행을 제품 성공 증적으로 사용하지 않는다
- [ ] 팀원 5명 각각 최소 1개 독립 PR 이력이 있다
- [ ] 각 PR에 다른 역할의 리뷰 흔적이 있다
- [ ] develop merge 후 연결 issue의 수동 close 여부를 확인한다
- [ ] commit·PR·workflow run·artifact URL을 manifest에 고정한다
- [ ] 깨끗한 환경에서 설치→진단→목적→추천→가이드/plan→동의→격리 setup→CPU 소형 모델 실행→이력 조회가 이어진다
- [ ] web/api/db 통신과 volume 유지 재생성 후 DB 이력·artifact가 동일 checksum으로 조회된다
- [ ] 5개 workflow가 실제 테스트와 최소 1개 의도적 실패를 검출하고 수정 후 green이 된다

## 테스트 / 증적

- 전체 제품 DoD trace, 실제 Compose persistence 로그, 5 workflow run/artifact URL
- 최종 E2E run과 5개 workflow red→green 증적 manifest
- workflow별 검사 대상 수·테스트 수·artifact·원시 로그
- 개인별 PR/review 표와 issue close audit
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 전체 파이프라인·통신·영속성·5 workflow 최종 red→green 증적
- 다음 issue ID: [INF-06 (#28)](https://github.com/eouya2/local-llm-compass/issues/28), [INF-08 (#33)](https://github.com/eouya2/local-llm-compass/issues/33)

## 범위 제외

- 제품 없는 workflow 준비 상태를 최종 성공으로 간주
- GitHub 계정 미정 상태의 assignee 강제 지정

---

# INF-06 — 로컬 서비스 관측성·복구·최종 운영 가이드 검증

- 역할: `infrastructure`
- 역할 step: `3`
- 리뷰어 역할: `backend`, `hardware`
- 우선순위: `P1`
- 마일스톤: `M3 통합·평가`
- 라벨: `infrastructure`, `observability`, `recovery`, `documentation`

## 목적

5인 팀과 사용자가 로컬 서비스 장애를 진단하고 데이터·격리환경을 안전하게 백업·복구할 수 있게 한다.

## 범위

- 구조화 로그와 request/job correlation
- 서비스 health와 용량 지표
- postgres·artifact 백업/복구
- 한국어 운영·문제해결 가이드

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `backend`, `hardware`
- 리뷰 역할: `backend`, `hardware` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 3**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `INF-02`
- `BE-04`
- `HW-04`
- M2 산출물과 고정 fixture로 검증 준비를 시작하고, 아래 통합 대상은 종료 전 실제 연결한다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `BE-06`
- `HW-05`
- `INF-05`

## 구체적 완료 조건

- [ ] web 요청부터 job event까지 correlation ID를 추적한다
- [ ] 토큰·개인 경로·민감 capability를 로그에서 마스킹한다
- [ ] postgres 백업을 새 볼륨에 실제 복구한다
- [ ] 격리환경은 재생성 가능 정보와 사용자 artifact를 구분한다
- [ ] 디스크 부족·DB 중단·agent offline runbook을 검증한다
- [ ] 운영 가이드의 명령을 깨끗한 환경에서 재실행한다
- [ ] agent/worker offline·DB 중단·디스크 부족·artifact 손상 runbook을 실제 재현한다

## 테스트 / 증적

- 장애 주입 로그와 복구 시간
- 백업/복구 checksum 및 runbook 실행 기록
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 관측성·백업/복구·장애 runbook과 재현 가능한 운영 가이드
- 다음 issue ID: [INF-08 (#33)](https://github.com/eouya2/local-llm-compass/issues/33)

## 범위 제외

- 24시간 운영 SLO
- 클라우드 production 배포

---

# FE-06 — 맞춤 한국어 가이드북 콘텐츠 작성·검수·발행

- 역할: `frontend`
- 역할 step: `2`
- 리뷰어 역할: `recommendation`, `hardware`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `frontend`, `content`, `korean`, `guidebook`

## 목적

사용자의 하드웨어·목표·추천 모델과 선택 설정에 맞는 한국어 가이드북 콘텐츠를 작성·기술 검수·발행해 실행 전후의 판단과 문제 해결을 돕는다.

## 범위

- 초보자·고급 사용자별 설치·실행·학습 안내
- CPU native llama.cpp·Apple native MLX·NVIDIA Linux/WSL2 CUDA worker의 필수/조건부 안내
- 추천 모델·설정·근거와 연결되는 콘텐츠 키
- unknown·unsupported·오류 시 다음 행동
- 콘텐츠 revision·검수·발행·철회 절차
- CPU llama.cpp·Apple MLX·NVIDIA Linux/WSL2 CUDA를 대칭 구성하고 OS/backend/model/config/version별 분기
- verified·estimated·NOT_TESTED·unsupported 표기와 출처/검증일

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `frontend`
- 협업 역할: `recommendation`, `hardware`
- 리뷰 역할: `recommendation`, `hardware` — 작성 담당과 다른 역할이 기술 정확성과 실행 가능성을 승인함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 2**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `FE-01`
- `REC-07`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `REC-06`
- `HW-03`
- `REC-08`

## 구체적 완료 조건

- [ ] 대표 사용자와 추론·LoRA·QLoRA 목적별 한국어 콘텐츠가 있다
- [ ] REC-07 출력의 모델·설정·근거를 안정된 콘텐츠 키에 매핑한다
- [ ] CPU 소형 모델 추론 최소 필수와 Apple/NVIDIA 실제 장비 조건부 검증·NOT_TESTED를 오해 없이 구분한다
- [ ] unknown·unsupported·실패 상태마다 안전한 다음 행동을 제시한다
- [ ] 명령·경로·버전 예제를 hardware 역할이 재현 검수한다
- [ ] 추천 용어와 설정 설명을 recommendation 역할이 검수한다
- [ ] revision·검수자 역할·발행일·철회 사유를 추적한다
- [ ] 모바일·데스크톱에서 읽기 순서와 링크 접근성을 확인한다
- [ ] 각 가이드는 OS·runner/backend·model revision·config version 적용 조건을 표시한다
- [ ] 실측 verified와 정책 기반 estimated, NOT_TESTED, unsupported를 서로 다른 의미로 표시한다

## 테스트 / 증적

- 대표 조합별 콘텐츠 렌더링 snapshot과 링크 검사
- hardware·recommendation 역할의 독립 검수 기록과 수정 이력
- 발행·철회·이전 revision 복구 시연 기록
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: OS/backend/model/config/version별 검수된 한국어 가이드 revision
- 다음 issue ID: [FE-05 (#5)](https://github.com/eouya2/local-llm-compass/issues/5)

## 범위 제외

- 추천 알고리즘 구현
- 모델 라이선스 법률 자문
- 모든 외부 프레임워크의 완전한 매뉴얼 번역

---

# REC-07 — 최적 설정 입출력·목적함수·제약 계약

- 역할: `recommendation`
- 역할 step: `1`
- 리뷰어 역할: `frontend`, `hardware`, `backend`
- 우선순위: `P0`
- 마일스톤: `M1 설계`
- 라벨: `recommendation`, `contract`, `optimization`, `design`

## 목적

첫날부터 placeholder capability fixture로 추천 계약 초안을 작성하고, HW-01 합의 후 하드웨어·목표를 모델+설정 조합으로 변환하는 입력·출력·목적함수·제약 계약을 동결한다.

## 범위

- HW-01 capability 입력과 사용자 목표·선호 입력
- 모델 revision·backend·quantization·context·batch·학습 설정 출력
- 성능·메모리·품질·설치 복잡도 목적함수
- hard constraint·soft preference·unknown 정책
- 선택 근거·대안·계약 버전·오류 schema
- runner 선택(CPU agent·MLX agent·CUDA worker)과 OS/backend/version 출력 계약

- hardware 역할과 병렬 작성하는 day-one draft 및 HW-01 합의 후 freeze 절차
## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `frontend`, `hardware`, `backend`
- 리뷰 역할: `frontend`, `hardware`, `backend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 1**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- 없음

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `REC-01`
- `HW-01`

## 구체적 완료 조건

- [ ] 필수·선택·unknown 입력 필드와 단위가 정의된다
- [ ] 출력에 선택 모델, 실행·학습 설정, 근거, 대안이 포함된다
- [ ] 목적함수의 방향·우선순위·동률 처리 규칙이 명시된다
- [ ] 메모리·backend·license hard constraint와 soft preference를 구분한다
- [ ] 불충분 입력은 허위 기본값 대신 추가 질문 또는 unknown을 반환한다
- [ ] 계약 버전과 재현에 필요한 catalog·algorithm revision 필드를 정의한다
- [ ] frontend mock과 recommendation 알고리즘이 공유할 정상·경계·오류 예제가 있다
- [ ] hardware·frontend·backend 역할의 독립 리뷰를 기록한다
- [ ] 출력에 runner 유형·OS·backend version·model revision·config version이 포함된다

- [ ] HW-01 이전 draft는 placeholder capability임을 표시하고 실제 지원 확정으로 취급하지 않는다
- [ ] HW-01 필드·단위·unknown 규칙 합의 후 계약 version과 frozen mock을 갱신한다
## 테스트 / 증적

- JSON schema/OpenAPI lint와 정상·경계·오류 fixture 검증
- 목적함수·제약·unknown 결정표와 역할별 리뷰 기록
- FE-03·FE-04가 사용할 mock 응답 snapshot
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 추천 입력·목적함수·제약·출력·오류 schema와 공통 fixture
- 다음 issue ID: [FE-01 (#1)](https://github.com/eouya2/local-llm-compass/issues/1), [FE-03 (#3)](https://github.com/eouya2/local-llm-compass/issues/3), [FE-04 (#4)](https://github.com/eouya2/local-llm-compass/issues/4), [BE-02 (#7)](https://github.com/eouya2/local-llm-compass/issues/7), [BE-03 (#8)](https://github.com/eouya2/local-llm-compass/issues/8), [BE-04 (#9)](https://github.com/eouya2/local-llm-compass/issues/9), [HW-03 (#14)](https://github.com/eouya2/local-llm-compass/issues/14), [REC-02 (#18)](https://github.com/eouya2/local-llm-compass/issues/18), [REC-03 (#19)](https://github.com/eouya2/local-llm-compass/issues/19), [REC-04 (#20)](https://github.com/eouya2/local-llm-compass/issues/20), [REC-06 (#22)](https://github.com/eouya2/local-llm-compass/issues/22), [INF-03 (#25)](https://github.com/eouya2/local-llm-compass/issues/25), [INF-04 (#26)](https://github.com/eouya2/local-llm-compass/issues/26), [FE-06 (#29)](https://github.com/eouya2/local-llm-compass/issues/29), [REC-08 (#31)](https://github.com/eouya2/local-llm-compass/issues/31)

## 범위 제외

- 실제 모델 카탈로그 수집
- 선택 알고리즘 구현
- M3 smoke·성능 결과 의존

---

# REC-08 — 규칙 기반 모델+설정 조합 선택 알고리즘

- 역할: `recommendation`
- 역할 step: `4`
- 리뷰어 역할: `hardware`, `frontend`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `recommendation`, `algorithm`, `rules`, `optimization`

## 목적

REC-07 계약과 REC-01 지원 증거 모델을 사용해 하드웨어·목표별 모델+설정 조합을 규칙 기반으로 선택하고 재현 가능한 근거를 반환한다.

## 범위

- hard constraint 필터와 soft score·tie-break
- 추론·LoRA·QLoRA별 모델+backend+설정 조합 생성
- unknown·unsupported·대안 처리
- mock catalog와 실제 catalog adapter 경계
- 알고리즘 version과 결정 trace
- CPU·Apple·NVIDIA 후보를 동일 제약 계약으로 비교하되 CUDA를 유일 GPU 경로로 가정하지 않음

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `hardware`, `frontend`
- 리뷰 역할: `hardware`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 4**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `REC-07`
- `REC-01`
- M1 고정 fixture와 계약으로 병렬 착수할 수 있으며 `integration_after` 구현 완료를 기다리지 않는다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- `REC-02`
- `REC-03`
- `REC-04`
- `BE-03`

## 구체적 완료 조건

- [ ] REC-07 입력·출력 계약을 그대로 만족한다
- [ ] mock catalog만으로 M2 알고리즘 구현과 회귀 테스트가 가능하다
- [ ] M3 Issue나 실제 hardware smoke에 역의존하지 않는다
- [ ] 미지원 hard constraint 조합을 결과에서 제외한다
- [ ] unknown을 임의 지원 또는 임의 수치로 변환하지 않는다
- [ ] 선택 모델·설정·규칙·점수·근거를 결정 trace로 반환한다
- [ ] 동일 입력·catalog revision·algorithm version에서 결과가 결정적이다
- [ ] 감지·설치·실행은 hardware 소유이며 이 Issue는 선택 알고리즘 경계만 소유한다
- [ ] 선택 결과에 model·runner·backend·config와 선택/제외 근거가 함께 있다

## 테스트 / 증적

- mock catalog 기반 정상·경계·unknown·unsupported table test
- 모델+설정 결정 trace와 deterministic replay 결과
- hard constraint 위반 조합 차단 및 tie-break 회귀 테스트
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 결정적 모델+runner+설정 선택 알고리즘과 decision trace
- 다음 issue ID: [FE-03 (#3)](https://github.com/eouya2/local-llm-compass/issues/3), [FE-04 (#4)](https://github.com/eouya2/local-llm-compass/issues/4), [BE-04 (#9)](https://github.com/eouya2/local-llm-compass/issues/9), [HW-04 (#15)](https://github.com/eouya2/local-llm-compass/issues/15), [REC-05 (#21)](https://github.com/eouya2/local-llm-compass/issues/21), [INF-03 (#25)](https://github.com/eouya2/local-llm-compass/issues/25), [INF-05 (#27)](https://github.com/eouya2/local-llm-compass/issues/27), [FE-06 (#29)](https://github.com/eouya2/local-llm-compass/issues/29)

## 범위 제외

- 호스트 감지·설치·runtime adapter 구현
- M3 실측 품질 평가
- 사용자 행동 기반 학습 랭커

---

# INF-07 — 조건부 서버 브랜치 보호 적용

- 역할: `infrastructure`
- 역할 step: `5`
- 리뷰어 역할: `backend`, `frontend`
- 우선순위: `P2`
- 마일스톤: `M3 통합·평가`
- 라벨: `infrastructure`, `github`, `branch-protection`, `optional`

## 목적

저장소 권한·요금제·운영 승인이 허용할 때만 INF-01 협업 규칙과 검증된 CI를 서버측 main/develop 브랜치 보호로 강제한다.

## 범위

- main/develop branch rule 또는 ruleset
- required review·dismiss stale review·직접 push 제한
- 검증된 CI만 required check로 지정
- 설정 export와 우회 권한 감사
- 조건 미충족 시 미적용 사유 기록

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `backend`, `frontend`
- 리뷰 역할: `backend`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 5**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `INF-01`
- `INF-03`
- M2 산출물과 고정 fixture로 검증 준비를 시작하고, 아래 통합 대상은 종료 전 실제 연결한다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- 없음

## 구체적 완료 조건

- [ ] 저장소 권한·요금제·운영 승인을 적용 전에 확인한다
- [ ] 조건이 충족되면 main/develop 직접 push와 작성자 단독 merge를 서버측에서 차단한다
- [ ] 실제 제품 테스트로 검증된 check만 required로 지정한다
- [ ] 조건이 충족되면 stale review 무효화와 최소 승인 수를 검증한다
- [ ] 적용 전후 ruleset 또는 branch rule 설정을 export한다
- [ ] 관리자 우회 권한과 비상 해제 절차를 기록한다
- [ ] 조건이 충족되지 않으면 미적용 사유를 남기고 INF-01 또는 제품 Issue를 미완료 처리하지 않는다
- [ ] 어떤 제품 Issue도 INF-07에 의존하지 않는다

## 테스트 / 증적

- 조건 충족 시 직접 push·무리뷰 merge·required check 실패 차단 로그
- 설정 export와 다른 역할의 독립 리뷰 기록
- 조건 미충족 시 권한·요금제·승인 상태와 미적용 결정 기록
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 조건 충족 시에만 적용한 서버 ruleset 또는 미적용 결정 기록
- 다음 issue ID: 없음 — 제품 terminal/delivery handoff

## 범위 제외

- 유료 요금제 구매 또는 저장소 공개 전환
- 제품 기능 구현·출시 gate
- 승인 없는 서버 설정 변경

---

# INF-08 — 버전 릴리스·배포 패키지·설치·업데이트·롤백 검증 CD

- 역할: `infrastructure`
- 역할 step: `4`
- 리뷰어 역할: `hardware`, `backend`
- 우선순위: `P0`
- 마일스톤: `M3 통합·평가`
- 라벨: `infrastructure`, `release`, `cd`, `supply-chain`

## 목적

INF-05 등 M3 최종 품질 gate를 통과한 revision을 버전 릴리스와 web/api 이미지·host agent 배포 패키지로 만들고 checksum, 설치, 업데이트, 롤백을 검증하는 CD 절차를 확정한다.

## 범위

- semantic version·tag·release note·source revision 연결
- web/api container image와 host agent 배포 패키지
- artifact checksum·manifest·provenance
- 깨끗한 환경 설치, 이전 버전 업데이트, 롤백 검증
- 실제 릴리스 권한 부여 후의 publish 단계
- 검증된 main 기준 로컬 설치형 버전 CD와 CPU/Apple/NVIDIA 지원 manifest

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `hardware`, `backend`
- 리뷰 역할: `hardware`, `backend` — 담당과 다른 역할의 승인이 필요함

## 착수 조건 / 역할 순서

- 역할 내 권장 구현 순서: **step 4**. 같은 step Issue는 병렬 진행할 수 있으며 이 숫자는 추가 cross-role 의존성을 만들지 않는다.
- `depends_on`은 작업 착수 전에 필요한 계약 또는 구현만 뜻한다.
- `INF-05`
- `INF-06`
- M2 산출물과 고정 fixture로 검증 준비를 시작하고, 아래 통합 대상은 종료 전 실제 연결한다.

## 완료 의존성

- `integration_after`는 착수 차단 조건이 아니며, Issue를 닫기 전에 실제 연결·검증해야 하는 추가 작업이다.
- 없음

## 구체적 완료 조건

- [ ] INF-05 최종 E2E·CI 증적이 없는 revision의 릴리스를 차단한다
- [ ] 버전·tag·source revision·이미지 digest·agent checksum을 하나의 manifest에 고정한다
- [ ] web/api 이미지와 지원 플랫폼 agent 패키지를 재현 가능하게 생성한다
- [ ] checksum 불일치 artifact의 설치와 업데이트를 거부한다
- [ ] 깨끗한 환경 설치와 지원되는 이전 버전에서의 업데이트를 검증한다
- [ ] 업데이트 실패 시 데이터와 사용자 artifact를 보존한 롤백을 검증한다
- [ ] release note에 호환성·migration·known limitation을 포함한다
- [ ] 실제 릴리스 publish는 명시적 릴리스 권한을 받은 뒤에만 수행한다
- [ ] 릴리스 manifest가 CPU 필수와 Apple/NVIDIA 조건부 지원·NOT_TESTED 상태를 정확히 구분한다
- [ ] 로컬 설치→version update→DB/artifact 보존→rollback을 검증하며 외부 production 자동배포는 하지 않는다

## 테스트 / 증적

- 로컬 release candidate clean install·upgrade·data preservation·rollback 로그
- release candidate manifest·image digest·package checksum
- clean install·upgrade·checksum 거부·rollback 원시 로그와 데이터 checksum
- 권한 전에는 dry-run 또는 비공개 staging artifact 증적, 권한 후에는 실제 release URL
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 핸드오프 산출물 / 다음 issue

- 핸드오프: 로컬 버전 release manifest·이미지/agent/worker 패키지·update/rollback 증적
- 다음 issue ID: 없음 — 제품 terminal/delivery handoff

## 범위 제외

- 클라우드 외부 production 자동 배포
- 릴리스 권한 없는 외부 registry·release publish
- 운영 환경의 무중단 HA 배포
