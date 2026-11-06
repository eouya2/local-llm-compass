# 저장소 초기 설정 결과

기준일: 2026-11-06. 소유자: `eouya2`. 공개 범위: **private**. 기본 브랜치: `main`.

## 생성된 협업 자료

- [저장소](https://github.com/eouya2/local-llm-compass)
- [전체 Issue 28개](https://github.com/eouya2/local-llm-compass/issues)
- 마일스톤 3개: M1 설계 / M2 기능 개발 / M3 통합·평가. 미확정 기한은 지정하지 않았습니다.
- 역할·우선순위·작업 영역·상태 라벨과 실제 선행 Issue 링크
- main/develop 브랜치, Issue별 feature 브랜치 사용 규칙, 타인 1명 리뷰 기준
- 한국어 기능·버그 Issue 폼, PR 템플릿, 팀원 확정 뒤 적용할 CODEOWNERS 예제
- 테스트 Workflow 명세 5개, 3서비스 Compose 구조 예제, 평가 증적 문서

| 역할 | Issue | 개수 |
| --- | --- | --- |
| 프론트엔드·한국어 가이드 | [#1](https://github.com/eouya2/local-llm-compass/issues/1) ~ [#5](https://github.com/eouya2/local-llm-compass/issues/5) | 5 |
| 백엔드·API·DB | [#6](https://github.com/eouya2/local-llm-compass/issues/6) ~ [#11](https://github.com/eouya2/local-llm-compass/issues/11) | 6 |
| 하드웨어·환경·실행 검증 | [#12](https://github.com/eouya2/local-llm-compass/issues/12) ~ [#16](https://github.com/eouya2/local-llm-compass/issues/16) | 5 |
| 추론·LoRA·QLoRA 추천 | [#17](https://github.com/eouya2/local-llm-compass/issues/17) ~ [#22](https://github.com/eouya2/local-llm-compass/issues/22) | 6 |
| Compose·CI/CD·통합 | [#23](https://github.com/eouya2/local-llm-compass/issues/23) ~ [#28](https://github.com/eouya2/local-llm-compass/issues/28) | 6 |

각 Issue에 목적, 범위, 담당·협업·리뷰 역할, 선행 작업, 6개 이상의 완료 조건, 테스트·증적, 제외 범위를 작성했습니다. 팀원 계정이 미정이므로 Assignee 지정과 팀원 초대는 하지 않았습니다.

## 적용되지 않은 설정

| 항목 | 확인된 제한 | 준비된 대안 |
| --- | --- | --- |
| 서버 측 브랜치 보호 | private 저장소 보호 API가 요금제 제한 HTTP 403 반환 | CONTRIBUTING 리뷰 규칙, INF-01 후속 완료 조건 |
| Projects v2 칸반 | CLI 토큰에 Projects 권한 없음. 조회도 `read:project` 부족으로 실패 | Todo/In Progress/In Review/Done 보드 명세, 임시 상태 라벨 |
| 실제 CODEOWNERS·담당자 | 팀원 계정 미정, 초대 추후 진행 요청 | 역할별 라벨·CODEOWNERS.example |

비공개 범위와 현재 요금제를 유지했습니다. 유료 전환, 공개 전환, 토큰 권한 확장은 하지 않았습니다. Projects 생성에는 `gh auth refresh --hostname github.com --scopes project`의 사용자 인증 승인이 필요합니다.

## 검증 범위

Issue 28개의 필수 필드·역할 분배·중복 ID·선행 작업 존재·의존성 비순환과 JSON/문서 일치를 확인했습니다. YAML 8개를 파싱하고 Workflow의 셸 구문을 확인했습니다. Compose 예제는 `docker compose config --quiet` 검증을 통과했습니다. 공식 Actions 4종의 `v7` 태그 존재를 GitHub API로 확인했습니다.

제품 모듈과 테스트 코드는 아직 구현하지 않았습니다. Workflow는 수동 실행 전용으로 등록했으며 실행 성공을 주장하지 않습니다. Compose 예제는 build 대상 구현 전이므로 서비스 기동·통신·볼륨 영속성을 검증한 상태가 아닙니다. 실제 장비 추론·학습 및 평가 통과 여부는 각 기능 Issue 완료 시 검증합니다.
