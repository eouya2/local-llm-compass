# GitHub Projects 칸반 운영안

## 접근 상태

현재 GitHub CLI 토큰에는 `repo`, `workflow`, `read:org`, `gist`가 있고 Projects 조회에 필요한 `read:project`가 없습니다. 생성·수정에는 `project` 권한이 필요합니다. 2026-11-06 `gh project list --owner eouya2`는 missing required scopes 오류로 실패했습니다. 사용자의 CLI 진행 요청을 따르며, 실제 Projects 보드는 생성되지 않았습니다.

저장소의 `has_projects` 옵션은 켰지만, 이는 Projects v2 보드 생성 완료를 뜻하지 않습니다. 사용자가 GitHub 인증에서 Projects 권한을 부여한 후 아래 명세로 구성합니다. 토큰 권한을 임의로 확장하거나 인증 정보를 파일에 저장하지 않습니다. [GitHub CLI Projects](https://cli.github.com/manual/gh_project)

권한 추가를 승인한 경우 사용하는 명령은 `gh auth refresh --hostname github.com --scopes project`입니다. 이는 터미널의 GitHub CLI 명령이며, GitHub 인증 화면에서 사용자 승인이 필요합니다. 현재 작업에서는 이 인증을 시작하지 않았습니다.

## 보드 명세

- 소유자: `eouya2`
- 이름: `Local LLM Compass — Team Board`
- 공개 범위: private
- 레이아웃: Board, Status로 그룹화
- Status: Todo → In Progress → In Review → Done
- 기본 필드: Title, Assignees, Labels, Milestone, Status
- 추가 필드: Role(single select, 5개 역할), Step(number, 역할 내 권장 단계), Priority(single select, P0/P1/P2), Iteration(일정 확정 후)
- 정렬: Role, Step, Priority. 번호가 늦게 생성된 계약/가이드 작업도 해당 역할의 초기 단계에 배치합니다.
- 항목: 저장소의 모든 기능 Issue, 이후 PR을 필요에 따라 연결

담당 계정이 미정인 동안 Role과 `role:*` 라벨로 책임을 추적합니다. `status:*` 라벨은 Projects 접근 전 임시 칸반 상태이며 한 번에 하나만 적용합니다.

## 이동 기준과 자동화

| 상태 | 진입 기준 | 이동 책임 |
| --- | --- | --- |
| Todo | 범위·완료 조건·선행 작업 확인 | 기능 담당자 |
| In Progress | 담당자·착수 선행 계약 확인, feature 브랜치 생성 | 기능 담당자 |
| In Review | PR 생성, 테스트 결과 기재, 리뷰 요청 | PR 작성자 |
| Done | 완료 전 연결·테스트·인계 자료·리뷰·병합 확인 후 Issue 종료 | 리뷰어와 담당자 |

보드 생성 시 새 Issue는 Todo, 재개는 Todo, Issue 종료는 Done으로 이동하도록 지원되는 기본 Workflow를 설정합니다. PR 생성만으로 연결된 Issue가 자동으로 In Review가 된다고 가정하지 않으며 초기에는 수동 이동합니다. `develop` PR 병합으로 Issue가 자동 종료되지 않으므로 CONTRIBUTING의 수동 종료 기준을 따릅니다.

## 권한 확보 후 확인할 작업

`gh project create --owner eouya2 --title "Local LLM Compass — Team Board" --format json`으로 생성하거나 GitHub 웹에서 Board 템플릿을 선택합니다. CLI로 생성한 경우 Board 레이아웃은 웹에서 확인합니다. private를 확인한 후 저장소에 연결하고 Issue를 항목으로 추가합니다. 팀원에게 저장소를 초대하는 것과 개인 소유 Project 편집 권한을 주는 것은 별도 작업이므로 추후 둘 다 확인합니다. [Projects 접근 관리](https://docs.github.com/en/issues/planning-and-tracking-with-projects/managing-your-project/managing-access-to-your-projects)
