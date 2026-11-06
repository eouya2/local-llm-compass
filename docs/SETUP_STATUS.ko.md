# 저장소 초기 설정 결과

기준일: 2026-11-06. 소유자: `eouya2`. 공개 범위: **private**. 기본 브랜치: `main`.

## 생성된 협업 자료

- [저장소](https://github.com/eouya2/local-llm-compass)
- [전체 기능·설정 Issue 33개](https://github.com/eouya2/local-llm-compass/issues)
- 마일스톤 3개: M1 설계 / M2 기능 개발 / M3 통합·평가. 미확정 기한은 지정하지 않았습니다.
- 역할·우선순위·작업 영역·상태 라벨과 실제 선행 Issue 링크
- main/develop 브랜치, Issue별 feature 브랜치 사용 규칙, 타인 1명 리뷰 기준
- 한국어 기능·버그 Issue 폼, PR 템플릿, 팀원 확정 뒤 적용할 CODEOWNERS 예제
- 테스트 Workflow 명세 5개, 3서비스 Compose 구조 예제, 평가 증적 문서

| 역할 | Issue | 개수 |
| --- | --- | --- |
| 프론트엔드·한국어 가이드 | FE-01~06 | 6 |
| 백엔드·API·DB | [#6](https://github.com/eouya2/local-llm-compass/issues/6) ~ [#11](https://github.com/eouya2/local-llm-compass/issues/11) | 6 |
| 하드웨어·환경·실행 검증 | [#12](https://github.com/eouya2/local-llm-compass/issues/12) ~ [#16](https://github.com/eouya2/local-llm-compass/issues/16) | 5 |
| 추론·LoRA·QLoRA 추천·최적 설정 | REC-01~08 | 8 |
| Compose·CI/CD·통합 | INF-01~08 (INF-07은 선택 후속) | 8 |

각 Issue에 목적, 범위, 담당·협업·리뷰 역할, 선행 작업, 6개 이상의 완료 조건, 테스트·증적, 제외 범위를 작성했습니다. 팀원 계정이 미정이므로 Assignee 지정과 팀원 초대는 하지 않았습니다.

## 적용되지 않은 설정

| 항목 | 확인된 제한 | 준비된 대안 |
| --- | --- | --- |
| 서버 측 브랜치 보호·Ruleset | classic 보호 설정과 Ruleset/활성 규칙 조회 모두 private 저장소 요금제 제한 HTTP 403 반환 | INF-01 운영 규칙으로 개발 진행, INF-07에 선택 후속 적용 분리 |
| Projects v2 칸반 | CLI 토큰에 Projects 권한 없음. 조회도 `read:project` 부족으로 실패 | Todo/In Progress/In Review/Done 보드 명세, 임시 상태 라벨 |
| 실제 CODEOWNERS·담당자 | 팀원 계정 미정, 초대 추후 진행 요청 | 역할별 라벨·CODEOWNERS.example |

비공개 범위와 현재 요금제를 유지했습니다. 유료 전환, 공개 전환, 토큰 권한 확장은 하지 않았습니다. Projects 생성에는 `gh auth refresh --hostname github.com --scopes project`의 사용자 인증 승인이 필요합니다.

2026-11-06 재확인에서 저장소 admin 권한은 있지만 `GET /repos/eouya2/local-llm-compass/rulesets`와 `GET /repos/eouya2/local-llm-compass/rules/branches/main`은 모두 `Upgrade to GitHub Pro or make this repository public to enable this feature.`라는 HTTP 403 응답을 반환했습니다. 계정 API에 `plan` 필드가 없어 정확한 플랜 이름은 확인하지 못했습니다. 개인 소유 private 저장소의 branch ruleset은 GitHub Pro 이상에서 제공되므로 Ruleset으로 바꾸어도 현재 제한은 해소되지 않습니다. 생성 요청은 하지 않았습니다. [GitHub Ruleset 지원 범위](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets)

## 검증 범위

초기 Issue 28개에 가이드 콘텐츠(FE-06), 최적 설정 계약·알고리즘(REC-07/08), 선택적 서버 보호(INF-07), 버전 배포(INF-08)를 추가했습니다. 검증은 필수 필드·중복 ID·의존성 비순환·단계 역행·선택 작업에 대한 제품 의존성 부재·JSON/문서 일치와 YAML/셸 구문을 대상으로 합니다. 기존 Compose 예제의 정적 검증과 공식 Actions 태그 확인은 초기 설정에서 수행했습니다.

제품 모듈과 테스트 코드는 아직 구현하지 않았습니다. Workflow는 해당 모듈 경로의 PR/push 자동 실행 및 수동 실행을 정의했지만 실행 성공을 주장하지 않습니다. Compose 예제는 build 대상 구현 전이므로 서비스 기동·통신·볼륨 영속성을 검증한 상태가 아닙니다. 실제 장비 추론·학습 및 평가 통과 여부는 각 기능 Issue 완료 시 검증합니다.
