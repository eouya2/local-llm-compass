# Local LLM Compass

하드웨어 맞춤형 로컬 LLM 실행 및 학습 지원 서비스. CPU·GPU·RAM을 확인하고, 추론·LoRA·QLoRA 실행 가능성을 각각 판단하여 실행 환경 구성과 맞춤형 한국어 가이드를 제공하는 5인 팀 프로젝트입니다.

## 현재 상태

이 저장소는 **팀 개발을 시작하기 위한 기획·협업 설정**입니다. 제품 기능, 실제 모델 실행, 테스트 통과와 평가 항목 달성은 아직 완료되지 않았습니다. 테스트 Workflow 5개는 해당 모듈 경로의 첫 코드 PR부터 자동 실행하도록 설정했습니다. 각 담당자는 첫 코드와 실행 가능한 테스트를 같은 PR에 포함합니다. 문서만 바뀐 PR은 제품 테스트 대상이 아니며, 미실행이나 빈 테스트를 성공으로 기록하지 않습니다.

## 역할

| 역할 | 담당 범위 | 기본 리뷰 파트너 |
| --- | --- | --- |
| frontend | 웹 UI·맞춤형 한국어 가이드북 편집·검수·발행 | backend, hardware |
| backend | API·DB·모델 카탈로그·실행 이력 | frontend, hardware |
| hardware | 호스트 하드웨어 감지·환경 자동 구성·런타임 실행 검증 | recommendation, backend |
| recommendation | 추론·LoRA·QLoRA 모델 추천·최적 실행 설정 선택 알고리즘 | hardware, backend |
| infrastructure | Docker Compose·CI·버전 배포(CD)·통합 테스트 | backend, frontend |

팀원 계정은 추후 확정합니다. Issue의 `role:*` 라벨이 담당 역할을 나타내며 실제 Assignee는 아직 지정하지 않습니다. 각 기능 담당자가 자기 모듈의 테스트를 작성하고, infrastructure 담당자는 실행 환경과 통합 검증을 담당합니다.

하드웨어 담당자는 감지·설치·실행을, 추천 담당자는 모델과 설정 선택을 책임집니다. 가이드북의 설치·오류 해결 원고는 하드웨어 담당자가, 모델·설정 설명은 추천 담당자가 제공하고 프론트엔드 담당자가 한국어 편집과 화면 제공을 책임집니다. [역할별 산출물과 단계](docs/DELIVERY_PLAN.ko.md)를 공통 기준으로 사용합니다.

## 개발 흐름

`main → develop → feature/<issue-number>-<slug>` 순으로 분기하고, 기능 PR은 `develop`, 통합·릴리스 PR은 `main`으로 병합합니다. 다른 팀원 1명 이상의 리뷰 승인과 관련 테스트 통과를 병합 기준으로 삼습니다. 자세한 절차는 [CONTRIBUTING](CONTRIBUTING.md)을 따릅니다.

## 설계·평가 자료

- [아키텍처와 지원 범위](docs/ARCHITECTURE.ko.md)
- [평가 기준별 구현·증적](docs/ASSESSMENT.ko.md)
- [테스트 Workflow 준비·활성화](docs/CI.ko.md)
- [Projects 칸반 운영](docs/PROJECTS.ko.md)
- [오픈소스 사용·라이선스 확인](docs/OPEN_SOURCE.ko.md)
- [기능별 Issue 계획](docs/ISSUES.ko.md)

초기 기술안은 웹 프론트엔드 + Python API + PostgreSQL입니다. 하드웨어 감지·실행은 별도 호스트 agent로 설계합니다. macOS MLX/Metal은 호스트 네이티브 실행을 기준으로 하고 Docker 내부 감지 결과를 Mac 호스트의 GPU 정보로 취급하지 않습니다.

최소 실제 실행 경로는 CPU/llama.cpp이며 Apple Silicon 장비가 확보되면 MLX-LM을 추가합니다. CUDA 학습은 실제 장비와 백엔드 지원을 확보한 경우에만 검증 완료로 표시합니다. 추천 결과의 `supported`, `conditional`, `unsupported`, `unknown`은 작업·백엔드별로 나누고 추정치와 실측치를 함께 구분합니다.
