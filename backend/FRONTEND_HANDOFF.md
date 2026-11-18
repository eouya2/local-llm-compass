# 프론트 연결 계약 확인 — 검토용

2026-11-18 현재 구현은 README.md와 CONNECTION_HANDOFF.md를 우선한다. 로컬 소유자 인증과 실제 API/DB가 구현됐으며 아래 인증 전 mock 안내는 초기 협의 이력이다. 통합 브랜치와 develop을 구분하고, 실제 대상 revision의 계약으로 연결한다. 이번 후속의 테스트 범위와 남은 runtime 계약은 FINAL_REVIEW_20261118.md에 기록했다.

2026-11-09. BE-01 PR #38의 프론트 질문 3개에 대한 백엔드 경계다. 전체 DTO 검토·인프라 인증 합의·독립 승인 완료를 뜻하지 않는다.

1. 인증 합의 전 mock 데이터로 기본 화면 흐름을 구현할 수 있다. 모의 동작임을 표시하고 실제 비공개 API의 인증을 제거하거나 임의 토큰을 성공으로 처리하지 않는다. 현재 업무 API는 토큰 누락 401, 제공 시에도 미구현 501이다.
2. 자동 관측 report는 불변 원본으로 유지하고 수동 수정은 별도 snapshot으로 관리한다. 수동 snapshot은 provenance=user_report, executable=false다. RecommendationCreate는 host_id+report_id 또는 snapshot_id 중 하나를 사용한다. 원본 연결용 origin 필드는 현재 DTO에 없으며 필요하면 별도 합의한다. 실제 실행은 최신 호스트 observation과 추천·계획·동의를 다시 확인한다. 구현됨: 하드웨어 진단 화면의 '수동으로 사양 입력(미리보기)'과, 에이전트 연결 전 PC 연결 화면의 '에이전트 없이 사양 입력으로 미리보기'(별도 미리보기 화면, `?view=preview`)가 snapshot을 만들고 `snapshot_id` 추천을 미리보기로 보여 준다(`web/src/components/ManualPreview.tsx`). 미리보기에는 진단·설치 계획·동의·실행 버튼이 없고, 기본 여정의 다음 단계는 에이전트 연결과 실제 진단 후에만 열린다.
3. needs_information은 missing_fields를 기준으로 추가 입력을 안내하고, no_candidates는 현재 조건에서 후보가 없음을 표시한다. 둘은 성공 응답 안의 업무 상태이며 인증/통신/서버 오류와 구분한다. 현재 서버에서 정상 추천 동작이 구현되었다는 뜻은 아니다.

코드 원본: models.py의 Snapshot/RecommendationCreate/Recommendation, CONTRACT.md, examples/api.json.
