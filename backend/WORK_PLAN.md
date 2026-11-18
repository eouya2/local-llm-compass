# 백엔드 작업 계획과 인계 상태

업데이트: 2026-11-10. 사용자와 합의한 진행 순서의 기록이다. 팀의 승인 기록을 대신하지 않는다.
이후 작업 시작 시 이 문서와 PR의 최신 리뷰/Checks, git status를 함께 확인한다.

## 진행 순서

| 단계 | 우리가 만드는 것 | 착수에 필요한 계약 | 종료 전 연결 |
| --- | --- | --- | --- |
| BE-01 #6 | OpenAPI·인증/인가·오류·작업/동의/데이터셋 계약과 fixture | 없음 | HW-01, frontend/infrastructure 리뷰 |
| BE-02 #7 | DB 관계/제약·migration·index·보존 정책 | BE-01 계약 | HW-01, REC-01, REC-07 |
| BE-03 #8 | 모델/예제 dataset catalog 등록·조회·비활성화 | BE-01/02, REC-01 | REC-06/07 |
| BE-05 #10 | capability·설치 계획/version/hash·동의/철회 API | BE-01/02, HW-01 | HW-03 |
| BE-04 #9 | 추천 adapter/snapshot·인증·job/lease/취소/재시도/로그 | BE-01/02, REC-07 | BE-03/05, HW-04, REC-08 |
| BE-06 #11 | 재현 bundle·manifest·checksum·민감값 제거 | BE-02/04 | BE-03/05, REC-05, HW-05, INF-04 |

BE-03과 BE-05는 같은 단계에서 병행 가능하다. integration_after는 착수 차단과 구분한다.
DB migration/API 구현은 백엔드 책임이고, CI 실행 환경/적용 방식은 인프라와 협의한다.
사용자의 추가 지시: 백엔드 영역만 구현한다. web/프론트, Dockerfile·이미지 패키징·Compose, CI 실행 환경, 하드웨어 수집기·추천 알고리즘은 해당 담당자의 영역으로 남긴다. 공유 통합에는 백엔드 연결 조건·API/DB 테스트를 인계한다.

## 완료한 독립 작업

- [x] feature/6-api-contract에서 FastAPI 계약 초안과 Draft PR #38 작성
- [x] 인증 경계·소유권·오류·idempotency·상태 전이·dataset 계약/예제 작성
- [x] 후속 이슈 대조: catalog 변경, 동의 철회, 재시도, 로그/결과, 진단 실패/취소 경로 추가
- [x] 정확한 실행 configuration을 plan digest에 결합하고 변경 감지 테스트 추가
- [x] JSON Schema/format/Pydantic/HW 의미 검사의 오프라인 진입점과 거부 예제 작성
- [x] BE-02 테이블/제약/검증 준비안 및 사용자 요청에 따른 검토용 DB 구현 (최종 계약 합의 전)
- [x] 실제 PostgreSQL 17에서 migration·제약·두 연결 경쟁·query plan 검증. DATABASE.md/BE02_VERIFICATION.md 참조
- [x] 추천→작업의 dataset ID/revision 보존을 위해 BE-01 training 추천 metadata 계약 보완
- [x] `/health/ready`의 실제 DB/head 확인과 503 실패 경로, 백엔드 연결 인계 문서 보완. 업무 API 저장/조회와 전체 Compose E2E는 후속 범위
- [x] HW-01 PR #35 scope 결함 재현 및 Request changes 게시
- [x] HW-02 e7137c5 코드/테스트 검토, 8종 합성 출력의 BE 검증 확인
- [x] HW-02 PR #37에 Comment 리뷰 게시: 검증 결과·Windows UTF-8 재현 안내·선행 PR #35 및 남은 통합 범위 명시 (승인/병합 아님)

## 외부 답변·수정 대기

- [ ] frontend alswjd0125: COMMENTED 질문 3개에 답변 게시 완료. 전체 DTO 검토·독립 승인은 대기
- [ ] infrastructure jongwoon02: 사용자 인증 발급/보관, catalog:write 부여, enrollment/TTL/lease 검토
- [ ] infrastructure: 팀원이 반영한 계약/DB 단계별 CI 적용 방식의 최종 검토 (계약-only 실제 테스트·명시적 migration 미실행, DB 존재 시 migration 필수)
- [ ] recommendation: REC-07 초안, backend별 config/학습 필수 설정, algorithm/catalog revision 형식 확인
- [x] hardware: HW-01 scope 및 e5af805 고정 model revision 수정의 재검증·pin 반영
- [ ] hardware: 최종 공통 계약 연결과 replay/서명/진단 흐름 합의
- [ ] 다른 역할 승인, 최종 HW-01 연결 검증 뒤 Draft 해제/병합 및 #6 종료 판단

아직 미합의인 항목은 CONTRACT.md의 제안값으로 관리한다. 독단적으로 팀 합의/장비 실측/제품 동작 완료로 표시하지 않는다.
팀원이 CI의 계약/DB 단계를 구분해 BE-01도 실제 pytest를 실행한다. DB 구현이 전혀 없는 계약 단계의 migration 미실행은 명시적으로 기록하며 DB 성공 증거와 구분한다. 일부 DB 구성만 존재하면 실패하고, DB 브랜치는 migration 왕복을 계속 요구한다.

## 다음 작업 시작점

1. PR #38 리뷰와 위 대기 항목의 답변을 읽는다.
2. 합의에 따라 계약/fixture를 수정하고 테스트·증적·PR을 갱신한다.
3. HW-01 수정이 있으면 PR #35 재검토와 고정 의존성 갱신을 한다.
4. 사용자 요청으로 feature/7-db-schema에서 BE-02 초안 구현을 진행했다. BE-01을 포함하는 의존 브랜치다. 계약 합의 후 DATABASE.md의 미확정 타입/보존/키 정책을 새 migration으로 반영한다.
5. BE-02의 HW-01/REC-01/REC-07 실제 연결과 recommendation/infrastructure 독립 리뷰를 완료한 뒤 종료 여부를 판단한다.

각 후속 이슈는 테스트·한국어 문서·실행 revision/날짜/원문 증적과 독립 리뷰를 포함한다.
이 문서만 보고 승인·병합·이슈 종료가 허가됐다고 해석하지 말고 실제 최신 상태와 사용자 요청을 확인한다.

## 2026-11-09 검토 반영

- HW-01 scope 수정과 정상 control을 재검증하고 고정 의존성을 9f49fb2로 갱신했다.
- 프론트의 인증 전 mock·관측 원본/수동 snapshot·추천 상태 질문에 대한 계약 경계를 FRONTEND_HANDOFF.md에 기록했다.
- REC-01 PR #40 검토에서 우리 SupportEvidence의 conditional 누락을 보완했다. DB 수정은 BE-02의 후속 migration에서 처리한다. REC의 검증 enum/행 식별자 계약 확인은 추천 담당에게 리뷰로 요청한다.
- 다른 역할 소스·Docker/Compose·CI 실행 환경은 변경하지 않는다. 승인·merge·Issue 종료와 계약 합의는 구분한다.

## BE-03 잠정 병렬 개발

사용자가 팀원 답변 대기 중 진행 가능한 범위를 명시적으로 요청했다.
Issue #8의 M1 고정 fixture/계약 병렬 착수 규칙에 따라 최신 develop `894f739`에서
feature/8-model-catalog를 만든 뒤 BE-02 `5e59768` 선행 구현을 fast-forward로 포함했다.
BE-01/02 PR을 develop에 병합한 것은 아니며 REC의 미수정 구현을 임의로 합치지 않았다.

- 모델/데이터셋 카탈로그 8개 HTTP 동작과 실제 PostgreSQL 저장/조회·접근 제어를 작성했다.
- immutable revision, 지원 근거·조건부 상태, 비활성화 후 과거 기록, 원자적 idempotency와 암호화 replay를 검증한다.
- 기존 1행 JSONL의 고정 manifest와 공용 예제의 명시적 operator provisioning을 추가했다.
- 기본 인증 검증기는 미연결이며 임의 토큰 성공 경로는 없다. 테스트에서만 신뢰된 principal을 주입한다.
- CATALOG.md에 구현 경계·key 환경·추천 연결/리뷰 조건을 기록했다. 타 역할 코드는 변경하지 않는다.
- BE-03 리뷰 역할은 recommendation/front-end이며 독립 승인과 REC-06/07 실제 연결 뒤 종료 여부를 판단한다.
- Draft PR #41, 검토 요청 Henrik-404/alswjd0125. 소스 fee0acd의 실제 PostgreSQL 327개(비DB 256 + DB 71)가 통과했다.
- BE03_VERIFICATION.md에 최초 원격 실패/수정과 최신 성공 원문·명령·revision을 구분해 기록했다.

## 2026-11-10 리뷰 수정

- BE-02 #39 숫자 문자열 허용 결함을 회귀 테스트로 재현했다. 기존 migration은 고정하고 0003 CHECK로 보완했다.
- BE-03 #41 활성 목록 조회/상세 조회 경합을 두 연결로 재현하고 metadata/근거를 단일 SQL snapshot으로 읽도록 수정했다.
- 두 수정은 BE-03 의존 브랜치에 모두 반영했다. 코드 c30a5b3의 BE-02 실제 DB 280개, 코드 17770bd의 BE-03 332개가 통과했다.
- REC-01 f22041a는 테스트 8개/현재 실행 상태 DTO 호환성을 확인한 뒤 백엔드 재검토 승인을 게시했다. HW 독립 재검토/freeze는 별도다.
- 실패/성공 원문·명령·revision은 BE02_REVIEW_FIX_20261110.md와 BE03_REVIEW_FIX_20261110.md에 기록한다.
- 우리 PR의 수정에 대한 독립 재검토와 인증/key 운영·HW/REC 최종 통합은 계속 대기한다. Draft·열린 Issue 상태를 유지한다.

## 최신 HW·백엔드 인수 검토

- HW-01 e5af805/HW-02 266f048 재검토: 각각 39 tests/69 subtests, 402 tests/1 Windows 권한 skip/69 subtests 및 Ruff 성공. 8종 합성 agent 출력과 backend 소비 검증도 통과했다.
- 팀원의 0004 runner/lease gate, 이벤트 FK lock 호환성, UTC overflow 400, 계약/DB CI 분기를 검토했다. 원본 collector/CI 코드는 수정하지 않았다.
- 예제 3개의 줄바꿈 변환을 보완해 backend 3개 브랜치의 vendor 5개 파일을 e5af805 Git blob bytes/hash와 정확히 맞췄다.
- 원격 실제 DB 검증은 BE-02 286/BE-03 340개이며, 로컬 DB 실행/제품 인증·실제 장비 성공으로 대신 표시하지 않는다.
- HANDOFF_REVIEW_20261110.md와 각 PR의 최신 head Checks/리뷰 댓글에 범위·명령·원문을 구분해 기록한다. 최종 통합/다른 역할 승인·Draft/Issue gate는 유지한다.

## BE-05 잠정 병렬 개발

- 사용자 요청: 독립적으로 해결 가능한 백엔드 작업을 진행하고 필요한 팀 의견은 카톡 문구로 전달한다.
- 최신 develop 0e9f9e1에서 feature/10-capability-consent를 생성하고 BE-03 e36a544 선행 구현을 일반 merge로 포함했다. GitHub PR/develop 병합은 하지 않았다.
- 진단·보고서·계획·동의 12개 API의 실제 저장/조회·소유권·상태/해시/version/철회/암호화 replay를 작성했다.
- Draft PR #42, Refs #10, 담당 audrnjs9530, 리뷰 요청 eouya2/alswjd0125. Issue #10은 open/in-review다.
- 인증·서명 정책은 미연결/미합의이며 기본401/501을 유지한다. 합성 입력·테스트 신원은 실제 장비/로그인/설치 성공 증거가 아니다.
- CAPABILITIES.md와 BE05_VERIFICATION.md에 잠정 TTL·HW-03/BE-04 인계·실제 실패/수정·원격 DB 결과를 구분한다.
- 소스 4c57a9f는 실제 PostgreSQL 374개(비DB270+DB104, skip 없음), 계약270개가 통과했다. 신규 BE-05 검사는 비DB12+DB22개다.
- frontend/하드웨어/추천/인프라 소유 구현은 변경하지 않는다. 기존 PR #38/#39/#41과 새 #42는 Draft, Issue 종료와 GitHub 병합은 별도다.

## 2026-11-11 연동 회신·재리뷰

- 사용자 요청으로 새4개 작업을 진행했다. BE-05 소스94f9523으로 fast-forward하고 released lease/중지 미확인 경계를 재검증했다.
- 새 hosted PostgreSQL 실행376개(비DB270+DB106) 및 신규 철회/supersede 회귀2개가 모두 통과했다. 로컬DB/제품 신원·stop ACK 검증과 구분한다.
- HW-02 1f99b31은 로컬590passed/1Windows symlink skip/89subtests·Ruff, 원격3OS각577개를 확인하고 scoped 승인했다. 새 원본 report3종과 합성8종의 backend 소비도 검증했다.
- REC-07 3f572ba의13unittest는 통과하지만 BE와 top-level contract import 충돌을 재현했다. 고유 namespace 수정이 필요하며 추천 소스는 직접 수정하지 않는다.
- INTEGRATION_BASELINE.md에 같은commit의OpenAPI/DTO/digest 기준, 구현된 저장과 미구현 인증/등록/lifecycle·서명, M1잠정값, 역할별 후속 작업을 구분했다.
- REC07_MAPPING_PROPOSAL.md는 버전 있는 training/target/dataset/hash·context 매핑의 협의안이다. 실제DTO/DB계약을 변경하거나 rank/dataset을 버리는 adapter를 추가하지 않았다.
- BE-02 d7945d8과 BE-03 e36a544는 각각 최신REC승인을 받았다. BE-01/03/05 frontend, BE-01/02 infrastructure와 최종 운영·연동 조건은 계속 남아 있다.
- 새증적과한계는 REVIEW_HANDOFF_20261111.md를 따른다. HW-01 #35/develop병합·#12종료는 확인했으며 우리PR병합·Issue종료·Draft해제는 하지 않는다.

## BE-04 agent 연결 우선 구현

- BE-05 기반에서 기존 host·runner·credential DB를 사용해 소유자 등록, 일회용 enrollment, scoped Bearer, heartbeat와 폐기 API를 구현했다. 검증·설정은 RUNNER_LIFECYCLE.md에 기록한다.
- 실제 사용자 신원 공급과 HTTPS·TTL·재등록 운영은 팀과 확인한다. 추천 adapter, 작업 상태 전이와 stop ACK는 BE-04 후속 범위다.

## BE-04 작업 제어

- 고정 작업·계획·동의·lease로 작업 조회, 진행 이벤트, 취소 요청, runner 종료 보고, 재시도, 만료 처리를 PostgreSQL에서 검증한다. API 동작과 조건은 JOB_CONTROL.md에 기록한다.
- 실제 추천·작업 생성과 runner 배정·갱신, 만료·폐기 이후 중지 확인은 후속 작업이다.

## 2026-11-18 PR #70 수정 요청 후속 처리

- 작성자 소유의 충돌·수정 요청을 #89 통합 작업에만 맡겨 두지 않고 #70에서 처리한다. 최신 develop `f5cd1ca`를 일반 merge하고 `pyproject.toml`의 추천 adapter와 evidence bundle 모듈을 모두 보존했다. 강제 push·develop 직접 변경은 하지 않는다.
- 팀원 eouya2의 기존 CPU 수정 `ef970b0`를 원저자 그대로 cherry-pick했다. CPU가 직접 참조하는 실행 환경의 shared_system을 허용하고, CPU 모델 pin 생략과 이름 공백 정규화를 지원한다. 실제 M5 보고서 75,493,818,368 bytes, 중복 pool 참조, GPU 전용/physical_host 배제와 관측 실패를 검증했다.
- 모델 revision/checksum·런타임 checksum·플랫폼·CPU 이름·지원 근거 기간·배치 규칙의 거절 사유와 option별 기록을 구분한다. REC-06 CPU 추론 조건 키 오타는 503이며 근거의 날짜는 UTC임을 문서화했다.
- 초기 회귀 테스트는 종전 구현에서 `1 failed, 8 passed`로 잘못된 `exact_cpu_model_evidence` 반환을 검출했다. 후속 대조군에서 플랫폼만 바꾸고 이전 플랫폼의 조건 근거를 유지한 설정은 의도대로 503이었다. 대조군을 해당 플랫폼의 유효한 조건으로 수정해 플랫폼 불일치 경로와 설정 오류 경로를 각각 확인했다.
- 소스 `c2604755fd6230df9a7f9821a19b1ea34f2c0e35`, Windows/Python 3.14/PostgreSQL 17.11, `COMPASS_TEST_BACKEND=rec08-api-integration/backend python verify-runner-lifecycle-postgres.py`: `468 passed, 1 warning in 91.46s`; Alembic upgrade head → downgrade base → upgrade head 포함, exit 0. Starlette/httpx deprecation 경고 1개. 변경 Python 파일 Ruff·패키지 모듈 실재 확인·git diff --check도 통과했다. 전체 원문은 작업공간 `work/pr70-review-fix-full-20261118.log`에 보존했다.
- 이 검증의 보고서·정책·Agent 이벤트는 테스트 입력이며 실제 모델 실행 증거와 구분한다. 이번 수정에서는 REC 알고리즘·HW collector·인프라 구성을 구현하지 않았다.
- 남은 gate: 관측 `runtimes[].id`와 설치용 `profile_id`를 분리하고 미설치 runtime의 planned 상태를 REC-07에서 표현하는 계약 합의. 현재 adapter의 runtime_id 대입을 해결됐다고 표시하지 않는다. Henrik-404/eouya2의 재검토와 후속 #89의 수정 인수가 필요하며 PR 병합·Issue 종료는 별도다.
