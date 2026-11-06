# GitHub Issue 초안 — 하드웨어 맞춤형 로컬 LLM 실행·학습 지원 서비스

> 대상 저장소: `eouya2/local-llm-compass` (private)
>
> 총 28개 초안. 원격 저장소는 생성되었고 팀원은 추후 초대한다. 실제 GitHub Issue 등록은 리더가 별도로 진행하며, 이 문서에서는 GitHub 계정 Assignee를 임의 지정하지 않고 담당 역할만 사용한다.

## 구성 요약

- frontend: 5개
- backend: 6개
- hardware: 5개
- recommendation: 6개
- infrastructure: 6개

- 마일스톤: M1 설계 → M2 기능 개발 → M3 통합·평가
- 브랜치 규칙: main/develop 모두 PR 리뷰를 거친다.
- issue 종료: develop 대상 PR의 `Closes`가 자동 종료를 보장한다고 가정하지 않는다. merge 후 연결 issue 상태를 확인하고 필요하면 수동으로 닫는다.
- CI 현황 표현: 수동 실행 가능한 5개 workflow 명세는 준비 상태이며, 실제 제품 테스트·PR 자동 트리거·성공/실패 run 증적 전에는 평가 완료가 아니다.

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

추론·LoRA·QLoRA 추천을 메모리 계산, 지원 행렬, 근거, 추정, unknown 상태와 함께 비교 가능하게 제공한다.

## 범위

- 후보 모델 비교표
- 메모리 요구량 계산식과 여유 폭 표시
- 확인된 증거와 추정치의 시각적 분리
- revision·license 누락 차단 상태

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `frontend`
- 협업 역할: `recommendation`, `hardware`
- 리뷰 역할: `recommendation`, `hardware` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `FE-01`
- `REC-01`
- `REC-02`
- `REC-03`
- `REC-04`

## 구체적 완료 조건

- [ ] 추론·LoRA·QLoRA 탭마다 메모리 항목이 있다
- [ ] 지원·미지원·unknown 세 상태가 색 외 텍스트로도 구분된다
- [ ] 근거 링크와 수집 시각을 표시한다
- [ ] 추정치에는 가정과 오차 범위를 표시한다
- [ ] revision 또는 license가 없으면 실행 CTA를 비활성화한다
- [ ] 추천 순위 변경 이유를 사용자에게 설명한다

## 테스트 / 증적

- 세 작업 유형의 스냅샷 테스트
- 접근성 검사와 실제 API fixture 렌더링 기록
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 추천 점수 계산
- 모델 라이선스 법률 판단

---

# FE-04 — 추론·학습 작업 제출 및 진행 대시보드 구현

- 역할: `frontend`
- 리뷰어 역할: `backend`, `infrastructure`
- 우선순위: `P1`
- 마일스톤: `M2 기능 개발`
- 라벨: `frontend`, `jobs`, `dashboard`, `auth`

## 목적

인증된 사용자가 추천 구성을 검토해 작업을 제출하고 상태·로그·산출물을 추적할 수 있게 한다.

## 범위

- 작업 생성 폼과 최종 구성 확인
- queued/running/succeeded/failed/cancelled 상태
- 권한이 반영된 로그·산출물 조회
- 재시도와 취소 UX

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `frontend`
- 협업 역할: `backend`, `infrastructure`
- 리뷰 역할: `backend`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `BE-01`
- `BE-04`
- `FE-03`

## 구체적 완료 조건

- [ ] 중복 제출을 막는 idempotency 상태를 표시한다
- [ ] 다른 사용자의 작업 URL 접근 시 내용을 노출하지 않는다
- [ ] 상태 전이를 실시간 또는 안전한 polling으로 갱신한다
- [ ] 실패 원인과 재시도 가능 여부를 한국어로 표시한다
- [ ] 취소 요청의 접수와 실제 종료를 구분한다
- [ ] 민감 토큰이 로그 화면에 렌더링되지 않는다

## 테스트 / 증적

- 작업 상태 전이 컴포넌트 테스트
- 권한 오류·실패·취소 브라우저 테스트 영상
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

하드웨어 입력부터 동의, 추천, 작업 제출, 결과 확인까지 한국어 핵심 여정을 실제 서비스 조합에서 검증한다.

## 범위

- 정상·unknown·미지원 하드웨어 여정
- 설치 동의 거부와 변경된 계획 재동의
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
- `HW-05`
- `REC-05`
- `INF-04`

## 구체적 완료 조건

- [ ] 실제 web/api/postgres 환경에서 E2E가 수행된다
- [ ] mock만 통과하는 테스트를 핵심 성공 증적으로 쓰지 않는다
- [ ] 핵심 여정에 빈 assertion 또는 무조건 성공 단계가 없다
- [ ] 한국어 텍스트 잘림과 초점 순서를 검사한다
- [ ] 실패 시 스크린샷·trace·로그를 보존한다
- [ ] 재실행 명령과 fixture revision을 기록한다

## 테스트 / 증적

- CI E2E 실행 링크와 trace
- 접근성 리포트 및 실패 재현 절차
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

프레임워크와 모델 revision별 충돌을 막는 격리환경을 생성하고 재현 가능한 실행 manifest를 남긴다.

## 범위

- macOS 네이티브 MLX Python environment
- llama.cpp build 또는 pinned binary environment
- 모델별 cache·artifact 경계
- 삭제·rollback 절차

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `hardware`
- 협업 역할: `infrastructure`, `recommendation`
- 리뷰 역할: `infrastructure`, `recommendation` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `HW-03`
- `REC-06`

## 구체적 완료 조건

- [ ] 환경별 dependency version을 lock한다
- [ ] macOS MLX는 Linux Docker 경로가 아닌 네이티브 agent로 구성한다
- [ ] llama.cpp binary checksum과 build option을 기록한다
- [ ] 서로 다른 작업의 cache write 경계를 분리한다
- [ ] 부분 설치 실패 후 정리 절차를 검증한다
- [ ] 환경 manifest에 framework·revision·license 참조를 포함한다

## 테스트 / 증적

- 격리환경 생성·재생성·삭제 로그
- 의존성 lock과 binary checksum
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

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

실제 지원 호스트에서 감지값, 설치 계획, 격리환경, 추론·학습 최소 작업이 일치하는지 검증한다.

## 범위

- llama.cpp 최소 추론 smoke
- macOS MLX-LM 추론 및 가능한 최소 LoRA smoke
- GPU/가속기 실제 사용 확인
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

- [ ] 단순 import 성공을 smoke 성공으로 간주하지 않는다
- [ ] 실제 토큰 생성 또는 최소 학습 step을 완료한다
- [ ] 가속 backend와 device 사용 증거를 수집한다
- [ ] Docker Linux VM 결과를 macOS/물리 호스트 GPU 증거로 쓰지 않는다
- [ ] 예측 메모리와 실제 peak 차이를 기록한다
- [ ] 실패 플랫폼도 원시 로그와 unknown/unsupported 판정을 보존한다

## 테스트 / 증적

- 실행 명령·호스트 report·stdout/stderr·peak memory
- 생성 토큰 또는 checkpoint checksum과 오분류 표
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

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

사용 목표와 하드웨어에 맞는 후보를 정렬하되, 실측 근거·추정·unknown·라이선스 제약을 보존한 설명을 생성한다.

## 범위

- hard constraint와 soft score 분리
- 추론·LoRA·QLoRA별 후보 랭킹
- unknown penalty와 추가정보 요청
- 대안 및 불추천 사유

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `frontend`, `backend`
- 리뷰 역할: `frontend`, `backend` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `REC-02`
- `REC-03`
- `REC-04`
- `HW-05`

## 구체적 완료 조건

- [ ] 미지원 hard constraint 후보를 상위 추천하지 않는다
- [ ] unknown을 허위 추정으로 채우지 않고 필요한 질문을 반환한다
- [ ] 증거 기반 점수와 추정 기반 점수를 구분한다
- [ ] 각 후보에 revision·license·지원 행렬 snapshot이 있다
- [ ] 동일 입력·catalog revision에서 결과가 재현된다
- [ ] 실제 smoke 결과와 추천의 false-positive/false-negative를 평가한다

## 테스트 / 증적

- 고정 fixture ranking 회귀 테스트
- 추천-vs-smoke 혼동행렬과 설명 snapshot
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 사용자 취향 자동 학습
- 라이선스 최종 법률 판단

---

# REC-06 — 수업 외 llama.cpp·MLX-LM 실제 연동 및 라이선스 검증

- 역할: `recommendation`
- 리뷰어 역할: `hardware`, `infrastructure`
- 우선순위: `P0`
- 마일스톤: `M2 기능 개발`
- 라벨: `recommendation`, `open-source`, `license`, `integration`

## 목적

수업에서 사용하지 않은 오픈소스 llama.cpp와 MLX-LM을 실제 실행 경로에 연결하고 출처·라이선스·수업 미사용 근거를 남긴다.

## 범위

- upstream 저장소와 pinned revision
- 프로젝트 및 의존 라이선스 기록
- catalog adapter와 실행 명령
- 수업 자료 대비 미사용 확인

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `recommendation`
- 협업 역할: `hardware`, `infrastructure`
- 리뷰 역할: `hardware`, `infrastructure` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `REC-01`
- `INF-01`

## 구체적 완료 조건

- [ ] llama.cpp의 실제 pinned revision과 라이선스를 기록한다
- [ ] MLX-LM의 실제 pinned revision과 라이선스를 기록한다
- [ ] 각 프레임워크로 최소 실행 가능한 adapter가 있다
- [ ] README 언급만이 아니라 smoke 실행 입력을 제공한다
- [ ] 강의계획서·과제 목록 등 확인 가능한 자료로 수업 미사용을 기록한다
- [ ] 확인 자료가 부족하면 미사용을 단정하지 않고 unknown으로 남긴다

## 테스트 / 증적

- upstream URL·revision·license snapshot
- 실행 adapter 테스트와 수업 미사용 확인표
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 오픈소스 프로젝트 재배포 정책 확정
- 수업 자료가 없을 때 미사용 단정

---

# INF-01 — 저장소 main/develop 보호와 PR 리뷰 규칙 구성

- 역할: `infrastructure`
- 리뷰어 역할: `backend`, `frontend`
- 우선순위: `P0`
- 마일스톤: `M1 설계`
- 라벨: `infrastructure`, `github`, `branch-protection`, `review`

## 목적

5인 팀이 개인별 변경 이력을 남기고 develop 통합 후 main으로 승격하는 검토 가능한 협업 규칙을 정한다.

## 현황 메모

- 현재 GitHub private 저장소에서 branch protection API가 요금제 제한으로 HTTP 403을 반환한다.
- 사용자는 저장소를 private로 유지하며 유료 전환은 승인하지 않았다.
- 규칙 문서화와 실제 PR·리뷰 기록은 현재 조건에서도 진행한다.
- 서버측 branch protection 강제 적용은 요금제 조건이 해결되기 전까지 미완료 상태로 유지한다.

## 범위

- main/develop branch protection 규칙 문서화
- PR 필수 리뷰와 status check 운영 기록
- CODEOWNERS 역할 매핑
- issue 연결·종료 절차
- 요금제 조건 해결 후 서버측 보호 규칙 적용 검증

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `backend`, `frontend`
- 리뷰 역할: `backend`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- 없음

## 구체적 완료 조건

- [ ] main과 develop 직접 push 금지 규칙을 문서화한다
- [ ] 두 branch의 모든 변경을 PR과 다른 역할의 리뷰 기록으로 진행한다
- [ ] 작성자 본인의 승인만으로 merge하지 않는 운영 절차를 기록한다
- [ ] 역할 기반 CODEOWNERS 초안을 둔다
- [ ] develop 대상 PR의 Closes가 자동 종료를 보장하지 않음을 명시한다
- [ ] merge 후 issue 상태를 확인하고 필요 시 수동 close하는 절차를 둔다
- [ ] 현재 branch protection API의 HTTP 403 응답과 요금제 제약을 증적으로 보존한다
- [ ] 요금제 조건 해결 후 서버측 branch protection을 실제 적용하고 required check 강제를 검증한다

## 테스트 / 증적

- 현재 branch protection API 요청과 HTTP 403 응답 기록
- 샘플 PR의 다른 역할 review·status check·merge·수동 close 기록
- 요금제 조건 해결 후 branch rule 설정 export와 직접 push 차단 검증
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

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
- 마일스톤: `M3 통합·평가`
- 라벨: `infrastructure`, `github-actions`, `ci`, `evidence`

## 목적

현재 등록된 수동 실행 가능 CI 명세 5개를 각 제품 모듈의 실제 테스트와 연결하고, main/develop 대상 PR 자동 트리거에서 frontend·backend·agent·recommendation·통합 동작을 검증한다. workflow 파일 존재나 수동 실행 가능 상태만으로 평가 완료로 간주하지 않는다.

## 범위

- `frontend-test.yml` — UI lint·test·build
- `backend-test.yml` — API·DB migrations
- `agent-test.yml` — host detection mocks
- `recommendation-test.yml` — 추론·LoRA·QLoRA 경계값
- `integration-test.yml` — Compose 서비스 통신·볼륨·E2E
- 초기 `workflow_dispatch` 명세에서 `pull_request` 자동 검증으로의 전환

## 담당 / 협업 / 리뷰 역할

- 담당 역할: `infrastructure`
- 협업 역할: `backend`, `frontend`
- 리뷰 역할: `backend`, `frontend` — 담당과 다른 역할의 승인이 필요함

## 선행 issue

- `INF-02`
- `INF-04`

## 구체적 완료 조건

- [ ] `frontend-test.yml`이 실제 UI 코드의 lint·test·build를 실행한다
- [ ] `backend-test.yml`이 실제 API 테스트와 DB migration up/down 검증을 실행한다
- [ ] `agent-test.yml`이 실제 host 감지 parser와 플랫폼별 mock fixture를 검증한다
- [ ] `recommendation-test.yml`이 추론·LoRA·QLoRA의 메모리·지원 행렬 경계값을 검증한다
- [ ] `integration-test.yml`이 web/api/postgres Compose 통신·볼륨 영속성·핵심 E2E를 검증한다
- [ ] 다섯 workflow 모두 main/develop 대상 PR의 `pull_request` 자동 트리거가 활성화된다
- [ ] 테스트 0개, 빈 assertion, 무조건 성공 명령을 성공으로 처리하지 않는다
- [ ] 다섯 workflow 각각에 PR 자동 트리거 성공 run 증적이 있다
- [ ] 다섯 workflow 각각에 의도적 실패가 red로 검출된 run과 수정 후 green run 증적이 있다
- [ ] artifact·원시 로그·검사 대상 수·테스트 수를 보존한다
- [ ] 검증된 workflow만 main/develop 보호 규칙의 required check 후보로 문서화한다

## 테스트 / 증적

- 실제 제품 테스트 코드 commit과 이를 실행한 5개 PR-triggered workflow run URL·artifact
- workflow별 의도적 실패 run, 원인, 수정 commit, 복구 성공 run의 연결 기록
- 현재 수동 실행 가능한 CI 명세는 준비 증적일 뿐 기능·평가 완료 증적으로 사용하지 않는다
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

- 제품 모듈·테스트가 없는 상태에서 workflow 파일만으로 완료 처리
- 배포 workflow
- 모델·프레임워크 라이선스 검증(REC-06에서 수행)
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

서비스 전체 성공 경로와 실패 경로를 검증하고, 5인 팀 각자의 독립 PR·리뷰·기여 이력을 평가 증적으로 묶는다.

## 범위

- 호스트 등록→추천→동의→작업→증적 E2E
- 권한·unknown·미지원 실패 경로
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
- [ ] 팀원 5명 각각 최소 1개 독립 PR 이력이 있다
- [ ] 각 PR에 다른 역할의 리뷰 흔적이 있다
- [ ] develop merge 후 연결 issue의 수동 close 여부를 확인한다
- [ ] commit·PR·workflow run·artifact URL을 manifest에 고정한다

## 테스트 / 증적

- 최종 E2E run과 증적 manifest
- 개인별 PR/review 표와 issue close audit
- 증적에는 실행 명령, 적용 revision, 날짜, 성공/실패 원문을 포함하고 추정치는 실측과 분리한다.

## 범위 제외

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
