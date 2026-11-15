# 협업 규칙

## 브랜치와 PR

1. [역할별 개발 순서](docs/DELIVERY_PLAN.ko.md)를 보고 Issue를 선택합니다. `depends_on`의 착수 계약을 먼저 합의하고, `integration_after`의 실제 연결은 Issue를 닫기 전에 검증합니다. 역할·담당자·인계 산출물도 확인합니다.
2. 최신 `develop`에서 `feature/<issue-number>-<slug>`를 만듭니다. 수정은 `fix/`, 문서는 `docs/` 접두어를 사용할 수 있습니다.
3. 작은 단위로 커밋하고 `develop`을 대상으로 PR을 엽니다.
4. 본문에 `Refs #<번호>`와 완료 조건·테스트 결과·스크린샷 또는 실행 증적을 남깁니다. 테스트 결과는 PR head에서 `scripts/test-local.sh`를 실행한 결과 표(suite별 PASS/FAIL, 커밋)를 붙입니다. GitHub Actions 자동 실행은 꺼져 있습니다([CI 운영 가이드](docs/CI.ko.md)).
5. 작성자 외 1명 이상이 리뷰합니다. 담당 역할의 기본 리뷰 파트너를 우선 요청하고, 로컬 테스트 실패·미해결 리뷰가 있으면 수정합니다. 리뷰어는 필요하면 같은 스크립트를 직접 실행해 결과를 확인합니다.
6. 승인 후 병합하고 Issue의 완료 조건·완료 전 연결·다음 담당자 인계를 확인하여 수동으로 닫습니다. 통합 확인이 남았으면 열린 상태와 `status:in-review`를 유지합니다.
7. 검증된 `develop`을 `main`으로 PR하고 전체 테스트·배포 자료를 확인한 뒤 릴리스합니다. `main`과 `develop`에는 일반 개발 중 직접 push하지 않습니다.

기능 PR은 squash merge를 사용할 수 있습니다. 반복되는 `develop → main` 통합은 merge commit을 사용하여 공통 조상을 보존합니다. 보호되지 않은 `develop`이 릴리스 병합 뒤 삭제되지 않도록 저장소의 자동 브랜치 삭제는 꺼 두었습니다. 짧게 사용한 feature 브랜치는 병합 뒤 수동 정리합니다.

기본 브랜치는 `main`입니다. GitHub는 기본 브랜치 대상 PR에서만 `Closes #...` 같은 자동 종료 키워드를 해석합니다. `develop` PR에 키워드를 넣어도 자동 종료되지 않으므로 위 수동 종료 절차를 사용합니다. 릴리스 PR에 자동 종료 키워드를 사용할 때는 실제로 완료된 Issue만 나열합니다. [공식 문서](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/linking-a-pull-request-to-an-issue)

## 브랜치 보호

목표 설정은 PR 필수, 다른 사람 승인 1명 이상, 새 변경 시 기존 승인 무효화, 대화 해결 필수, 강제 push·삭제 금지입니다. 기능과 실제 테스트가 준비된 다음 5개 테스트 job을 필수 검사로 추가합니다. 검사 이름은 `docs/CI.ko.md`와 맞춥니다.

INF-01은 현재 가능한 협업 규칙·리뷰 절차 준비로 완료할 수 있습니다. 요금제에 따른 서버 강제 보호는 선택 후속 작업 INF-07로 분리하며, 제품 개발·오픈소스 연동·Compose·CI의 선행조건으로 두지 않습니다. 경로 필터가 있는 Workflow를 모든 PR의 필수 검사로 그대로 지정하지 않고, INF-07에서 변경 경로를 판단하는 항상 실행되는 통합 검사 또는 필터 없는 구성을 먼저 검증합니다.

이 비공개 저장소에서는 2026-11-06 설정 시도에 GitHub가 `Upgrade to GitHub Pro or make this repository public`이라는 HTTP 403 응답을 반환했습니다. 따라서 서버 측 브랜치 보호는 적용되지 않았습니다. 공개 범위는 비공개로 유지하며, 요금제 변경이나 공개 전환 없이 운영 규칙과 리뷰 기록으로 관리합니다. 보호 미적용 상태에서는 직접 push를 기술적으로 차단할 수 없습니다. [지원 요금제](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches)

Ruleset으로도 같은 보호를 구성할 수 있지만 개인 소유 private 저장소에는 GitHub Pro 이상이 필요합니다. 같은 날 Ruleset 목록과 main 활성 규칙 조회도 동일한 요금제 제한 HTTP 403을 반환했습니다. 현재는 Ruleset 강제 적용도 사용할 수 없습니다. 사용 가능해진 뒤에는 `Active` 여부와 실제 적용된 규칙을 확인하며, 규칙 초안이나 비활성 규칙만 만든 상태를 보호 완료로 기록하지 않습니다. [Ruleset 공식 문서](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets)

## 커밋 메시지

영어로 첫 줄에 변경 의도를 간결하게 쓰고 필요한 결정 근거만 trailer로 남깁니다.

```text
Avoid claiming support when hardware information is incomplete

Constraint: Missing GPU information must not be interpreted as zero VRAM
Rejected: Treat every undetected GPU as CPU-only | May misclassify support
Confidence: high
Scope-risk: narrow
Tested: Unit tests for missing hardware data and memory boundaries
Not-tested: Physical CUDA hardware
```

## 완료 조건

기능 구현·실패 경로·테스트·한국어 문서·리뷰를 함께 완료합니다. 개인정보, 토큰, 원본 개인 학습 데이터, 대용량 모델 가중치를 커밋하지 않습니다. 자동 설치·모델 다운로드는 실행 계획과 예상 크기를 사용자에게 보여주고 동의받는 제품 흐름으로 구현합니다.
