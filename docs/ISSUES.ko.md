# GitHub Issue 계획 — 하드웨어 맞춤형 로컬 LLM 실행·학습 지원 서비스

> 대상 저장소: `eouya2/local-llm-compass` (private)
>
> 총 33개 Issue 계획. 원격 Issue와 동기화된 기준 문서이며, GitHub 계정 Assignee 대신 담당 역할과 독립 리뷰 역할을 명시한다.

## 구성 요약

- frontend: 6개
- backend: 6개
- hardware: 5개
- recommendation: 8개
- infrastructure: 8개

- 마일스톤: M1 설계 → M2 기능 개발 → M3 통합·평가
- 브랜치 협업: main/develop 변경은 PR과 다른 역할의 리뷰를 거친다. 서버측 강제 보호는 독립 선택사항인 INF-07에서만 다룬다.
- issue 종료: develop 대상 PR의 `Closes`가 자동 종료를 보장한다고 가정하지 않는다. merge 후 연결 issue 상태를 확인하고 필요하면 수동으로 닫는다.
- CI 현황: 5개 workflow에 main/develop PR·push와 모듈별 경로 자동 트리거가 준비되어 있다. 초기 준비에서는 workflow 파일 자체 경로를 제외하고, 각 모듈의 첫 실제 코드+테스트 PR에서 제품·테스트·공통 계약 경로와 해당 `.github/workflows/*.yml` own workflow 파일 자체 경로를 추가해 실행한다.
- CI 증적 경계: 제품·테스트가 없는 현재 준비 상태를 성공 run으로 주장하지 않는다. 최초 실제 실행은 INF-03, M3 최종 red→green·전체 증적은 INF-05에서 검증한다.

---

# FE-01 — 한국어 맞춤 가이드 정보구조와 용어 체계 설계

- 역할: `frontend`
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

## 선행 issue

- 없음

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

## 범위 제외

- 추천 알고리즘 구현
- 사용자 계정 인증 구현

---

# FE-02 — 호스트 진단 및 설치 계획 동의 화면 구현

- 역할: `frontend`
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
- macOS 네이티브 MLX agent와 Linux 호스트 경로 구분

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `frontend`
- 협업 역할: `hardware`, `backend`
- 리뷰 역할: `hardware`, `backend` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `FE-01`
- `HW-01`
- `HW-03`
- `BE-05`

## 구체적 완료 조건

- [ ] 동의 전에는 실행 API를 호출하지 않는다
- [ ] 계획 변경 시 기존 동의를 무효화한다
- [ ] Docker Linux VM의 GPU를 호스트 GPU로 표시하지 않는다
- [ ] 위험·권한·롤백 정보를 한국어로 보여준다
- [ ] 취소 후 재진입해도 실행 상태가 생성되지 않는다
- [ ] 동의 이벤트에 계획 해시와 시간이 포함된다

## 테스트 / 증적

- 동의 전후 네트워크 요청 캡처
- 계획 변경·취소 UI 테스트 결과
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 무인 자동 설치
- 호스트 관리자 권한 우회

---

# FE-03 — 추천 근거·지원 행렬·unknown 비교 화면 구현

- 역할: `frontend`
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

## 선행 issue

### 구현 완료 의존성

- `FE-01`
- `REC-07`

### 통합 검증 의존성

- `REC-02`
- `REC-03`
- `REC-04`
- `REC-05`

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
- 접근성 검사와 실제 추천 API 통합 fixture 렌더링 기록
- 구현 완료 증적과 실제 API 통합 검증 증적을 구분한다
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 추천 점수와 설정 선택 알고리즘 구현
- 모델 라이선스 법률 판단

---

# FE-04 — 추론·학습 작업 제출 및 진행 대시보드 구현

- 역할: `frontend`
- 리뷰어 역할: `backend`, `infrastructure`
- 우선순위: `P1`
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

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `frontend`
- 협업 역할: `backend`, `infrastructure`
- 리뷰 역할: `backend`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

### 구현 완료 의존성

- `BE-01`
- `REC-07`

### 통합 검증 의존성

- `BE-04`
- `FE-03`
- `REC-05`

## 구체적 완료 조건

- [ ] BE-01·REC-07 계약 mock만으로 제출·상태·실패 화면 구현을 완료할 수 있다
- [ ] 중복 제출을 막는 idempotency 상태를 표시한다
- [ ] 다른 사용자의 작업 URL 접근 시 내용을 노출하지 않는다
- [ ] 상태 전이를 실시간 또는 안전한 polling으로 갱신한다
- [ ] 실패 원인과 재시도 가능 여부를 한국어로 표시한다
- [ ] 취소 요청의 접수와 실제 종료를 구분한다
- [ ] 민감 토큰이 로그 화면에 렌더링되지 않는다

## 테스트 / 증적

- 계약 fixture 기반 작업 상태 전이 컴포넌트 테스트
- 실제 BE-04·REC-05 연동의 권한 오류·실패·취소 브라우저 테스트 영상
- 구현 완료 증적과 실제 서비스 통합 검증 증적을 구분한다
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 작업 실행기 자체 구현
- 학습 결과 품질 평가

---

# FE-05 — 한국어 사용자 여정 E2E와 접근성 회귀 검증

- 역할: `frontend`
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

## 선행 issue

- `FE-02`
- `FE-03`
- `FE-04`
- `FE-06`
- `HW-05`
- `REC-05`
- `INF-04`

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

## 범위 제외

- 모든 브라우저 조합 지원
- 실제 GPU 성능 판정 대체

---

# BE-01 — 인증·인가 포함 API 계약과 오류 모델 설계

- 역할: `backend`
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

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `backend`
- 협업 역할: `frontend`, `infrastructure`
- 리뷰 역할: `frontend`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- 없음

## 구체적 완료 조건

- [ ] 모든 비공개 엔드포인트에 인증 요구가 명시된다
- [ ] 호스트와 작업의 소유권 검사가 계약에 포함된다
- [ ] 400/401/403/404/409 오류가 구분된다
- [ ] idempotency key 적용 대상이 정의된다
- [ ] frontend·infrastructure 리뷰가 기록된다
- [ ] 계약 lint와 예제 검증이 실제 실패 케이스를 포함한다

## 테스트 / 증적

- OpenAPI lint 결과
- 인가 매트릭스와 계약 테스트 출력
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 특정 외부 IdP 도입 확정
- UI 구현

---

# BE-02 — 사용자·호스트·모델·추천·작업 DB 스키마 설계

- 역할: `backend`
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

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `backend`
- 협업 역할: `recommendation`, `infrastructure`
- 리뷰 역할: `recommendation`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `BE-01`

## 구체적 완료 조건

- [ ] 모델 revision과 license가 nullable하지 않도록 설계된다
- [ ] 추천 입력·알고리즘 버전·증거 snapshot을 보존한다
- [ ] 작업 상태 전이와 이벤트 순서 제약이 있다
- [ ] 사용자 삭제·보존 정책이 정의된다
- [ ] migration up/down 또는 복구 절차가 검증된다
- [ ] 대표 query의 index와 실행 계획이 기록된다

## 테스트 / 증적

- ERD와 migration 테스트
- 제약 위반 테스트 및 query plan
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 분석용 데이터 웨어하우스
- 개인정보 장기 보관 정책의 법률 확정

---

# BE-03 — 모델 카탈로그 API와 revision·license 검증 구현

- 역할: `backend`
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

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `backend`
- 협업 역할: `recommendation`, `frontend`
- 리뷰 역할: `recommendation`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `BE-01`
- `BE-02`
- `REC-01`

## 구체적 완료 조건

- [ ] revision 없는 모델 등록을 거부한다
- [ ] license 없는 모델 등록을 거부한다
- [ ] 동일 모델의 revision별 메타데이터를 분리한다
- [ ] 증거 출처와 확인 시각을 응답에 포함한다
- [ ] 비활성 모델은 새 추천에서 제외하되 과거 기록은 유지한다
- [ ] 권한 없는 카탈로그 변경을 차단한다

## 테스트 / 증적

- API 계약·DB 통합 테스트
- 누락 메타데이터 거부 로그와 fixture
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 라이선스 적법성 최종 자문
- 모델 파일 미러링

---

# BE-04 — 인증된 작업 API와 상태 전이·재시도 구현

- 역할: `backend`
- 리뷰어 역할: `infrastructure`, `frontend`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `backend`, `jobs`, `auth`, `queue`

## 목적

추론·LoRA·QLoRA 작업을 소유권, idempotency, 상태 전이 규칙과 함께 안전하게 생성·조회·취소한다.

## 범위

- 작업 생성·조회·취소·재시도 API
- 구성 snapshot과 artifact 참조
- 상태 전이 transaction
- 로그 조회 권한

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `backend`
- 협업 역할: `infrastructure`, `frontend`
- 리뷰 역할: `infrastructure`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `BE-01`
- `BE-02`
- `BE-03`

## 구체적 완료 조건

- [ ] 동일 idempotency key의 중복 작업을 만들지 않는다
- [ ] 다른 사용자의 작업과 로그를 조회할 수 없다
- [ ] 허용되지 않은 상태 전이를 DB와 서비스 양쪽에서 거부한다
- [ ] 취소 요청과 worker 종료 이벤트를 분리 기록한다
- [ ] 재시도는 원본 revision과 입력 snapshot을 참조한다
- [ ] 민감값을 응답과 로그에서 마스킹한다

## 테스트 / 증적

- 동시성·인가 통합 테스트
- 상태 전이 및 재시도 이벤트 로그
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 분산 스케줄러 최적화
- GPU worker 구현

---

# BE-05 — 호스트 capability·설치 계획·동의 API 구현

- 역할: `backend`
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

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `backend`
- 협업 역할: `hardware`, `frontend`
- 리뷰 역할: `hardware`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `BE-01`
- `BE-02`
- `HW-01`

## 구체적 완료 조건

- [ ] 계획 hash가 바뀌면 동의가 자동 무효화된다
- [ ] 동의 없는 실행 요청 생성을 거부한다
- [ ] 오래된 schema와 replay 보고를 탐지한다
- [ ] Docker VM 보고를 호스트 보고로 승격하지 않는다
- [ ] 사용자와 host 소유권을 검증한다
- [ ] 동의·철회·실행 요청을 감사 이벤트로 남긴다

## 테스트 / 증적

- 변조·replay·인가 실패 테스트
- 계획 hash와 동의 감사 로그
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 호스트 명령 직접 실행
- 관리자 권한 자동 획득

---

# BE-06 — 추천·동의·작업 증적 번들 내보내기 구현

- 역할: `backend`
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

## 선행 issue

- `BE-03`
- `BE-04`
- `BE-05`
- `REC-05`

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

## 범위 제외

- 원본 모델 가중치 포함
- 법적 감사 보고서 대체

---

# HW-01 — 호스트 하드웨어 capability 스키마와 감지 규칙 설계

- 역할: `hardware`
- 리뷰어 역할: `backend`, `recommendation`
- 우선순위: `P0`
- 마일스톤: `M1 설계`
- 라벨: `hardware`, `detection`, `schema`, `design`

## 목적

추천과 설치 계획이 신뢰할 수 있도록 물리 호스트의 CPU·메모리·GPU·OS·드라이버를 출처와 함께 표현한다.

## 범위

- capability schema와 schema_version
- macOS·Linux·Windows 감지 필드
- 물리 호스트와 VM/container 경계
- 감지 불가 시 unknown 규칙

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `hardware`
- 협업 역할: `backend`, `recommendation`
- 리뷰 역할: `backend`, `recommendation` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- 없음

## 구체적 완료 조건

- [ ] 총 메모리와 가용 메모리를 구분한다
- [ ] GPU vendor·모델·VRAM·driver를 독립 필드로 둔다
- [ ] Apple Silicon unified memory 특성을 표현한다
- [ ] Docker Linux VM 내부 GPU를 물리 호스트 GPU로 간주하지 않는 규칙이 있다
- [ ] 각 값에 probe 출처와 시간·신뢰도를 기록한다
- [ ] backend·recommendation 역할 리뷰가 완료된다

## 테스트 / 증적

- 플랫폼별 예제 report fixture
- VM/container 오분류 방지 규칙 테스트
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 설치 실행
- 성능 benchmark

---

# HW-02 — 플랫폼별 호스트 감지기와 macOS 네이티브 MLX agent 구현

- 역할: `hardware`
- 리뷰어 역할: `backend`, `infrastructure`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `hardware`, `agent`, `mlx`, `detection`

## 목적

운영체제별 네이티브 probe로 실제 호스트 capability를 수집하고, macOS에서는 MLX 전용 네이티브 agent 경로를 제공한다.

## 범위

- macOS system_profiler/sysctl 기반 probe
- Linux /proc·sysfs·vendor tool probe
- Windows system API 또는 PowerShell probe
- macOS MLX agent 실행 가능성 점검

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `hardware`
- 협업 역할: `backend`, `infrastructure`
- 리뷰 역할: `backend`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `HW-01`
- `BE-05`

## 구체적 완료 조건

- [ ] probe 명령과 parser에 fixture 테스트가 있다
- [ ] 명령 실패를 0 또는 미지원으로 바꾸지 않고 unknown으로 기록한다
- [ ] macOS agent가 Docker를 요구하지 않는다
- [ ] Linux container/VM 신호를 report에 명시한다
- [ ] 민감한 serial·사용자 경로는 수집하지 않는다
- [ ] 동일 호스트 반복 감지의 안정성을 검증한다

## 테스트 / 증적

- 실제 플랫폼 또는 승인된 runner의 원시 probe·정규화 report
- parser 단위 테스트와 privacy field 검사
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 자동 패키지 설치
- Docker VM의 GPU를 호스트 capability로 판정

---

# HW-03 — 검증 가능한 설치 계획 생성기와 사용자 동의 경계 구현

- 역할: `hardware`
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

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `hardware`
- 협업 역할: `frontend`, `backend`
- 리뷰 역할: `frontend`, `backend` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `HW-01`
- `HW-02`

## 구체적 완료 조건

- [ ] 계획 생성 단계는 호스트를 변경하지 않는다
- [ ] 자동 설치 전에 명시적 사용자 동의가 필요하다
- [ ] 계획 내용이 바뀌면 재동의를 요구한다
- [ ] 각 명령의 목적과 롤백 절차가 있다
- [ ] 지원하지 않는 조합은 unknown 또는 blocked로 반환한다
- [ ] dry-run 결과와 실제 실행 입력을 동일 hash로 연결한다

## 테스트 / 증적

- 동의 없는 실행 거부 테스트
- 계획 golden file·hash 변경·rollback 검토 기록
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 무인 설치 기본값
- 사용자 승인 없는 sudo 실행

---

# HW-04 — llama.cpp·MLX-LM 격리 실행환경 프로비저닝

- 역할: `hardware`
- 리뷰어 역할: `infrastructure`, `recommendation`
- 우선순위: `P1`
- 마일스톤: `M2 기능 개발`
- 라벨: `hardware`, `isolation`, `llama.cpp`, `mlx-lm`

## 목적

하드웨어 역할이 감지·설치·실행 경계를 소유해 프레임워크와 모델 revision별 격리환경 및 runtime adapter를 생성하고 재현 가능한 실행 manifest를 남긴다.

## 범위

- CPU에서 필수 동작하는 llama.cpp build 또는 pinned binary environment와 runtime adapter
- 지원되는 Apple Silicon 장비가 있을 때의 선택적 macOS 네이티브 MLX Python environment와 runtime adapter
- 모델별 cache·artifact 경계
- 설치·실행·삭제·rollback 절차
- REC-06 metadata·license·backend 지원 계약의 소비

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `hardware`
- 협업 역할: `infrastructure`, `recommendation`
- 리뷰 역할: `infrastructure`, `recommendation` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `HW-03`
- `REC-06`

## 구체적 완료 조건

- [ ] CPU llama.cpp 환경과 runtime adapter를 필수 경로로 구현한다
- [ ] 환경별 dependency version을 lock한다
- [ ] 실제 MLX 장비가 있으면 Linux Docker가 아닌 macOS 네이티브 agent로 MLX adapter를 검증한다
- [ ] 실제 MLX 장비가 없으면 MLX를 optional·미검증으로 기록하고 CPU 필수 경로 완료를 막지 않는다
- [ ] llama.cpp binary checksum과 build option을 기록한다
- [ ] 서로 다른 작업의 cache write 경계를 분리한다
- [ ] 부분 설치 실패 후 정리 절차를 검증한다
- [ ] 환경 manifest에 framework·revision·license 참조를 포함한다

## 테스트 / 증적

- CPU llama.cpp adapter의 격리환경 생성·실행·재생성·삭제 로그
- 의존성 lock과 binary checksum
- MLX 장비가 있으면 네이티브 실행 로그, 없으면 optional 미검증 사유와 조건
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 모델·설정 선택 알고리즘
- 모델 라이선스 승인 대행
- 전역 Python 환경 변경

---

# HW-05 — 실제 호스트 추론·학습 smoke 검증과 오분류 평가

- 역할: `hardware`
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

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `hardware`
- 협업 역할: `recommendation`, `infrastructure`
- 리뷰 역할: `recommendation`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `HW-02`
- `HW-04`
- `REC-02`
- `REC-03`
- `REC-04`
- `INF-02`

## 구체적 완료 조건

- [ ] CPU llama.cpp에서 실제 토큰 생성을 필수 smoke로 완료한다
- [ ] 단순 import 성공을 smoke 성공으로 간주하지 않는다
- [ ] MLX 장비가 있으면 실제 토큰 생성 또는 최소 학습 step과 device 사용 증거를 수집한다
- [ ] MLX 장비가 없으면 MLX 결과를 optional·미검증으로 기록하고 전체 계획을 실패 처리하지 않는다
- [ ] Docker Linux VM 결과를 macOS/물리 호스트 GPU 증거로 쓰지 않는다
- [ ] 예측 메모리와 실제 peak 차이를 기록한다
- [ ] 실패 플랫폼도 원시 로그와 unknown/unsupported 판정을 보존한다

## 테스트 / 증적

- CPU 필수 실행 명령·호스트 report·stdout/stderr·peak memory·생성 토큰
- 조건부 MLX 실행 로그 또는 장비 부재와 optional 미검증 기록
- checkpoint checksum과 오분류 표(학습 smoke 수행 시)
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- MLX 장비 확보를 계획 전체의 필수 gate로 강제
- 대규모 성능 benchmark
- 모든 GPU 세대 인증

---

# REC-01 — 추론·LoRA·QLoRA 지원 행렬과 증거 모델 설계

- 역할: `recommendation`
- 리뷰어 역할: `hardware`, `backend`
- 우선순위: `P0`
- 마일스톤: `M1 설계`
- 라벨: `recommendation`, `support-matrix`, `evidence`, `design`

## 목적

프레임워크·OS·가속기·정밀도·작업 유형별 지원 상태를 증거 기반으로 표현하고 추정 및 unknown을 분리한다.

## 범위

- 지원 행렬 dimension과 상태 enum
- 공식 문서·실측·코드 근거의 증거 등급
- 추정치 가정과 만료 규칙
- 모델 revision·license 필수 규칙

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `hardware`, `backend`
- 리뷰 역할: `hardware`, `backend` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `HW-01`

## 구체적 완료 조건

- [ ] 추론·LoRA·QLoRA를 별도 행렬로 관리한다
- [ ] supported/unsupported/unknown을 구분한다
- [ ] 근거와 추정을 별도 필드로 저장한다
- [ ] 근거에 URL 또는 artifact, 수집일, 적용 version이 있다
- [ ] revision 또는 license 없는 모델은 추천 가능 상태가 아니다
- [ ] hardware·backend 역할이 상태 전이 규칙을 리뷰한다

## 테스트 / 증적

- 행렬 schema와 대표 fixture
- 충돌 증거·만료·unknown 판정 테스트
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 개별 모델 성능 순위 확정
- 법률적 라이선스 해석

---

# REC-02 — 추론 메모리 계산기와 호환성 판정 구현

- 역할: `recommendation`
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

## 선행 issue

- `REC-01`
- `BE-03`

## 구체적 완료 조건

- [ ] 계산식과 모든 가정을 결과에 노출한다
- [ ] unknown 하드웨어 값을 0으로 대체하지 않는다
- [ ] Apple unified memory와 discrete VRAM 경로를 구분한다
- [ ] 모델 revision별 parameter·artifact metadata를 사용한다
- [ ] license 누락 모델을 실행 추천하지 않는다
- [ ] 실측 fixture와 오차 범위를 회귀 테스트한다

## 테스트 / 증적

- 계산 단위 테스트와 경계값 표
- 실측 대비 예측 오차 fixture
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 토큰 품질 평가
- 다운로드 자동 승인

---

# REC-03 — LoRA 학습 메모리 계산기와 지원 판정 구현

- 역할: `recommendation`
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

## 선행 issue

- `REC-01`
- `BE-03`

## 구체적 완료 조건

- [ ] 메모리 구성요소별 계산값을 반환한다
- [ ] 학습 지원이 확인되지 않으면 추론 지원으로 대체하지 않는다
- [ ] unknown optimizer/backend 정보는 unknown 판정에 반영한다
- [ ] revision과 license가 결과에 필수 포함된다
- [ ] OOM 여유 폭과 권장 micro-batch를 가정으로 표시한다
- [ ] 최소 실제 학습 smoke fixture로 계산을 검증한다

## 테스트 / 증적

- 계산·지원 판정 단위 테스트
- 실제 LoRA peak memory와 checkpoint 증적
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 학습 품질 보장
- full fine-tuning 계산

---

# REC-04 — QLoRA 학습 메모리 계산기와 backend 지원 판정 구현

- 역할: `recommendation`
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

## 선행 issue

- `REC-01`
- `BE-03`

## 구체적 완료 조건

- [ ] LoRA 계산을 이름만 바꿔 재사용하지 않고 QLoRA 추가 메모리를 반영한다
- [ ] backend 미지원은 메모리가 충분해도 unsupported로 판정한다
- [ ] 정보 부족은 unsupported가 아닌 unknown으로 유지한다
- [ ] 근거와 추정치를 응답에서 분리한다
- [ ] 모델 revision·license를 필수 검증한다
- [ ] 실제 지원 환경 smoke 또는 명시적 미검증 상태로 회귀 테스트한다

## 테스트 / 증적

- backend별 support fixture와 계산 테스트
- 실측 또는 미검증 근거표와 raw log
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 지원되지 않는 macOS 경로의 강제 우회
- 양자화 품질 보장

---

# REC-05 — 근거 기반 추천 랭킹과 설명·unknown 정책 통합

- 역할: `recommendation`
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

## 선행 issue

- `REC-02`
- `REC-03`
- `REC-04`
- `REC-08`
- `HW-05`

## 구체적 완료 조건

- [ ] 응답마다 선택 모델, 실행·학습 설정, 선택 근거를 함께 반환한다
- [ ] 미지원 hard constraint 조합을 상위 추천하지 않는다
- [ ] unknown을 허위 추정으로 채우지 않고 필요한 질문을 반환한다
- [ ] 증거 기반 점수와 추정 기반 점수를 구분한다
- [ ] 각 조합에 revision·license·지원 행렬 snapshot이 있다
- [ ] 동일 입력·catalog revision·알고리즘 버전에서 결과가 재현된다
- [ ] 실제 smoke 결과와 추천의 false-positive/false-negative를 평가한다

## 테스트 / 증적

- 고정 fixture 모델+설정 ranking 회귀 테스트
- 추천-vs-smoke 혼동행렬과 모델·설정·근거 응답 snapshot
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 사용자 취향 자동 학습
- 라이선스 최종 법률 판단

---

# REC-06 — llama.cpp·MLX-LM metadata·license·backend 지원 계약

- 역할: `recommendation`
- 리뷰어 역할: `hardware`, `infrastructure`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `recommendation`, `open-source`, `license`, `contract`

## 목적

수업에서 사용하지 않은 오픈소스 llama.cpp와 MLX-LM의 metadata·license·backend 지원 계약을 정의하고, runtime adapter 구현은 HW-04의 감지·설치·실행 경계로 분리한다.

## 범위

- upstream 저장소와 pinned revision
- 프로젝트 및 의존 라이선스 기록
- backend별 지원 상태·필수 입력·출력·실행 제약 계약
- CPU 필수 llama.cpp와 장비 조건부 MLX-LM 지원 정책
- 수업 자료 대비 미사용 확인

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `hardware`, `infrastructure`
- 리뷰 역할: `hardware`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `REC-01`

## 구체적 완료 조건

- [ ] llama.cpp의 pinned revision·license·backend 지원 계약을 필수로 기록한다
- [ ] MLX-LM의 pinned revision·license·지원 계약을 기록하되 실제 장비 검증은 optional 조건으로 표시한다
- [ ] backend 지원·미지원·unknown 판정과 근거 필드를 정의한다
- [ ] runtime adapter 구현 소유가 HW-04임을 계약과 인수 기준에 명시한다
- [ ] 실제 MLX 장비 부재가 CPU llama.cpp 기반 계획 전체를 막지 않는다
- [ ] 강의계획서·과제 목록 등 확인 가능한 자료로 수업 미사용을 기록한다
- [ ] 확인 자료가 부족하면 미사용을 단정하지 않고 unknown으로 남긴다

## 테스트 / 증적

- upstream URL·revision·license snapshot과 backend 계약 schema 검증
- CPU required·MLX optional 판정 fixture와 수업 미사용 확인표
- HW-04 adapter가 소비할 계약 예제 검증
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- runtime adapter·설치·실행 구현
- 오픈소스 프로젝트 재배포 정책 확정
- 수업 자료가 없을 때 미사용 단정

---

# INF-01 — 저장소 main/develop 협업·PR 리뷰 규칙 구성

- 역할: `infrastructure`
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

## 선행 issue

- 없음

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

## 범위 제외

- 조건부 서버 branch protection 실제 적용(INF-07)
- GitHub 계정 assignee 지정
- private 저장소 공개 전환
- 승인되지 않은 유료 요금제 전환

---

# INF-02 — web·api·postgres 3서비스 통신과 영속 볼륨 구성

- 역할: `infrastructure`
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

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `backend`, `hardware`
- 리뷰 역할: `backend`, `hardware` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `BE-02`
- `INF-01`

## 구체적 완료 조건

- [ ] web이 api service name으로 통신한다
- [ ] api가 postgres service name으로 연결한다
- [ ] postgres 데이터가 재기동 후 유지된다
- [ ] DB 포트는 필요하지 않으면 host에 공개하지 않는다
- [ ] healthcheck가 단순 process 존재가 아닌 기능 응답을 확인한다
- [ ] 초기화·재기동·볼륨 검증 명령을 문서화한다

## 테스트 / 증적

- 세 서비스 상태와 실제 HTTP/SQL 통신 로그
- 재기동 전후 데이터 checksum
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- Docker VM GPU를 호스트 GPU로 판정
- production HA 구성

---

# INF-03 — 서로 다른 5개 GitHub Actions workflow 구축

- 역할: `infrastructure`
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

## 선행 issue

- `FE-01`
- `BE-01`
- `HW-01`
- `REC-01`
- `INF-01`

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

## 테스트 / 증적

- 각 모듈 첫 코드+테스트 PR의 제품·테스트·공통 계약·own workflow 파일 경로 필터 diff와 해당 workflow run URL·artifact
- backend migration `upgrade head → downgrade base → upgrade head` 원시 로그
- 현재 자동 트리거·경로 필터 준비는 설정 증적이며 제품 테스트 성공 증적이 아님을 명시한다
- 의도적 실패 red와 수정 후 green을 포함한 M3 최종 CI 증적은 INF-05에서 묶는다
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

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
- 리뷰어 역할: `recommendation`, `hardware`
- 우선순위: `P0`
- 마일스톤: `M3 통합·평가`
- 라벨: `infrastructure`, `testing`, `fixtures`, `evidence`

## 목적

각 계층 테스트가 실제 모델·하드웨어·작업 구조를 다루고, 수집된 증적을 재현 가능한 형태로 보존하도록 한다.

## 범위

- 모델 revision/license fixture
- host capability와 unknown fixture
- 작업 상태·권한 fixture
- 증적 manifest와 retention

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `recommendation`, `hardware`
- 리뷰 역할: `recommendation`, `hardware` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `BE-03`
- `BE-04`
- `BE-05`
- `REC-06`
- `HW-04`

## 구체적 완료 조건

- [ ] fixture에 출처·revision·생성 스크립트가 있다
- [ ] happy path만 아니라 unknown·unsupported·인가 실패가 포함된다
- [ ] 테스트 수가 0이면 CI가 실패한다
- [ ] skip·xfail 사유와 만료일을 검사한다
- [ ] 원시 로그와 요약 결과를 함께 artifact로 저장한다
- [ ] 비밀·개인정보 fixture 사용을 정적 검사한다

## 테스트 / 증적

- fixture manifest와 schema 검증
- 0-test·expired-skip·secret 탐지 실패 사례
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 실사용자 데이터 복제
- 원본 모델 대용량 artifact 영구 보관

---

# INF-05 — 통합 E2E와 5인 개인별 PR 이력 평가

- 역할: `infrastructure`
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

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `frontend`, `backend`, `hardware`, `recommendation`
- 리뷰 역할: `frontend`, `backend`, `hardware`, `recommendation` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `FE-05`
- `BE-06`
- `HW-05`
- `REC-05`
- `INF-03`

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

## 테스트 / 증적

- 최종 E2E run과 5개 workflow red→green 증적 manifest
- workflow별 검사 대상 수·테스트 수·artifact·원시 로그
- 개인별 PR/review 표와 issue close audit
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 제품 없는 workflow 준비 상태를 최종 성공으로 간주
- GitHub 계정 미정 상태의 assignee 강제 지정

---

# INF-06 — 로컬 서비스 관측성·복구·최종 운영 가이드 검증

- 역할: `infrastructure`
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

## 선행 issue

- `INF-02`
- `BE-06`
- `HW-05`

## 구체적 완료 조건

- [ ] web 요청부터 job event까지 correlation ID를 추적한다
- [ ] 토큰·개인 경로·민감 capability를 로그에서 마스킹한다
- [ ] postgres 백업을 새 볼륨에 실제 복구한다
- [ ] 격리환경은 재생성 가능 정보와 사용자 artifact를 구분한다
- [ ] 디스크 부족·DB 중단·agent offline runbook을 검증한다
- [ ] 운영 가이드의 명령을 깨끗한 환경에서 재실행한다

## 테스트 / 증적

- 장애 주입 로그와 복구 시간
- 백업/복구 checksum 및 runbook 실행 기록
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 24시간 운영 SLO
- 클라우드 production 배포

---

# FE-06 — 맞춤 한국어 가이드북 콘텐츠 작성·검수·발행

- 역할: `frontend`
- 리뷰어 역할: `recommendation`, `hardware`
- 우선순위: `P1`
- 마일스톤: `M2 기능 개발`
- 라벨: `frontend`, `content`, `korean`, `guidebook`

## 목적

사용자의 하드웨어·목표·추천 모델과 선택 설정에 맞는 한국어 가이드북 콘텐츠를 작성·기술 검수·발행해 실행 전후의 판단과 문제 해결을 돕는다.

## 범위

- 초보자·고급 사용자별 설치·실행·학습 안내
- CPU 필수 경로와 MLX 선택 경로의 조건부 안내
- 추천 모델·설정·근거와 연결되는 콘텐츠 키
- unknown·unsupported·오류 시 다음 행동
- 콘텐츠 revision·검수·발행·철회 절차

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `frontend`
- 협업 역할: `recommendation`, `hardware`
- 리뷰 역할: `recommendation`, `hardware` — 작성 담당과 다른 역할이 기술 정확성과 실행 가능성을 승인함

## 선행 issue

- `FE-01`
- `REC-07`

## 구체적 완료 조건

- [ ] 대표 사용자와 추론·LoRA·QLoRA 목적별 한국어 콘텐츠가 있다
- [ ] REC-07 출력의 모델·설정·근거를 안정된 콘텐츠 키에 매핑한다
- [ ] CPU required와 MLX optional 조건을 오해 없이 구분한다
- [ ] unknown·unsupported·실패 상태마다 안전한 다음 행동을 제시한다
- [ ] 명령·경로·버전 예제를 hardware 역할이 재현 검수한다
- [ ] 추천 용어와 설정 설명을 recommendation 역할이 검수한다
- [ ] revision·검수자 역할·발행일·철회 사유를 추적한다
- [ ] 모바일·데스크톱에서 읽기 순서와 링크 접근성을 확인한다

## 테스트 / 증적

- 대표 조합별 콘텐츠 렌더링 snapshot과 링크 검사
- hardware·recommendation 역할의 독립 검수 기록과 수정 이력
- 발행·철회·이전 revision 복구 시연 기록
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 추천 알고리즘 구현
- 모델 라이선스 법률 자문
- 모든 외부 프레임워크의 완전한 매뉴얼 번역

---

# REC-07 — 최적 설정 입출력·목적함수·제약 계약

- 역할: `recommendation`
- 리뷰어 역할: `frontend`, `hardware`, `backend`
- 우선순위: `P0`
- 마일스톤: `M1 설계`
- 라벨: `recommendation`, `contract`, `optimization`, `design`

## 목적

하드웨어·사용 목표를 모델+설정 조합으로 변환하는 추천 경계에서 입력, 출력, 목적함수, hard/soft 제약, 근거와 unknown 표현을 M1 계약으로 고정한다.

## 범위

- HW-01 capability 입력과 사용자 목표·선호 입력
- 모델 revision·backend·quantization·context·batch·학습 설정 출력
- 성능·메모리·품질·설치 복잡도 목적함수
- hard constraint·soft preference·unknown 정책
- 선택 근거·대안·계약 버전·오류 schema

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `frontend`, `hardware`, `backend`
- 리뷰 역할: `frontend`, `hardware`, `backend` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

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

## 테스트 / 증적

- JSON schema/OpenAPI lint와 정상·경계·오류 fixture 검증
- 목적함수·제약·unknown 결정표와 역할별 리뷰 기록
- FE-03·FE-04가 사용할 mock 응답 snapshot
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 실제 모델 카탈로그 수집
- 선택 알고리즘 구현
- M3 smoke·성능 결과 의존

---

# REC-08 — 규칙 기반 모델+설정 조합 선택 알고리즘

- 역할: `recommendation`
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

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `hardware`, `frontend`
- 리뷰 역할: `hardware`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `REC-07`
- `REC-01`

## 구체적 완료 조건

- [ ] REC-07 입력·출력 계약을 그대로 만족한다
- [ ] mock catalog만으로 M2 알고리즘 구현과 회귀 테스트가 가능하다
- [ ] M3 Issue나 실제 hardware smoke에 역의존하지 않는다
- [ ] 미지원 hard constraint 조합을 결과에서 제외한다
- [ ] unknown을 임의 지원 또는 임의 수치로 변환하지 않는다
- [ ] 선택 모델·설정·규칙·점수·근거를 결정 trace로 반환한다
- [ ] 동일 입력·catalog revision·algorithm version에서 결과가 결정적이다
- [ ] 감지·설치·실행은 hardware 소유이며 이 Issue는 선택 알고리즘 경계만 소유한다

## 테스트 / 증적

- mock catalog 기반 정상·경계·unknown·unsupported table test
- 모델+설정 결정 trace와 deterministic replay 결과
- hard constraint 위반 조합 차단 및 tie-break 회귀 테스트
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 호스트 감지·설치·runtime adapter 구현
- M3 실측 품질 평가
- 사용자 행동 기반 학습 랭커

---

# INF-07 — 조건부 서버 브랜치 보호 적용

- 역할: `infrastructure`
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

## 선행 issue

- `INF-01`
- `INF-03`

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

## 범위 제외

- 유료 요금제 구매 또는 저장소 공개 전환
- 제품 기능 구현·출시 gate
- 승인 없는 서버 설정 변경

---

# INF-08 — 버전 릴리스·배포 패키지·설치·업데이트·롤백 검증 CD

- 역할: `infrastructure`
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

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `hardware`, `backend`
- 리뷰 역할: `hardware`, `backend` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `INF-05`
- `INF-06`

## 구체적 완료 조건

- [ ] INF-05 최종 E2E·CI 증적이 없는 revision의 릴리스를 차단한다
- [ ] 버전·tag·source revision·이미지 digest·agent checksum을 하나의 manifest에 고정한다
- [ ] web/api 이미지와 지원 플랫폼 agent 패키지를 재현 가능하게 생성한다
- [ ] checksum 불일치 artifact의 설치와 업데이트를 거부한다
- [ ] 깨끗한 환경 설치와 지원되는 이전 버전에서의 업데이트를 검증한다
- [ ] 업데이트 실패 시 데이터와 사용자 artifact를 보존한 롤백을 검증한다
- [ ] release note에 호환성·migration·known limitation을 포함한다
- [ ] 실제 릴리스 publish는 명시적 릴리스 권한을 받은 뒤에만 수행한다

## 테스트 / 증적

- release candidate manifest·image digest·package checksum
- clean install·upgrade·checksum 거부·rollback 원시 로그와 데이터 checksum
- 권한 전에는 dry-run 또는 비공개 staging artifact 증적, 권한 후에는 실제 release URL
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 클라우드 외부 production 자동 배포
- 릴리스 권한 없는 외부 registry·release publish
- 운영 환경의 무중단 HA 배포
