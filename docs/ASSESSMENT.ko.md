# 평가 항목과 제출 증적

설계나 파일 존재만으로 평가 항목 달성으로 기록하지 않습니다.

| 기준 | 구현 계획 | 완료 증적 | 현재 상태 |
| --- | --- | --- | --- |
| 계층적 Branch | main / develop / Issue별 feature | 분기·PR·병합 이력 및 팀원별 참여 | main/develop 준비, 기능 PR은 후속 |
| PR 리뷰 | develop 기능 PR, main 통합 PR, 타인 승인 1명 | 실제 리뷰·수정·승인 기록 | 규칙·템플릿 준비, 실제 이력 후속 |
| 3종 Container | web + api + PostgreSQL | Compose 설정, `ps`, healthcheck, 이미지/역할 | 구조 예제, 제품 구현 후 검증 |
| 통신 | 브라우저→web→api→db | API를 통한 저장·조회와 내부 서비스 연결 | 통합 Issue에 할당 |
| 볼륨 | DB·실행 산출물 | 생성→down(볼륨 유지)→up→같은 값 조회 | 통합 Issue에 할당 |
| 수업 외 오픈소스 | Fastfetch 공통 감지와 지원 장치별 NVML 래퍼/AMD SMI 보강; llama.cpp 필수 CPU 추론 | 수집→HW-01 변환→API/화면 연동 또는 모델 실행 증거, 버전·라이선스·수업 미사용 확인 | Fastfetch 2.61.0 로컬 변환·M5 Max 수집 검증; API/화면·vendor 보강·수업 미사용 확인 후속 |
| Actions 5개 이상 | frontend/backend/agent/recommendation/integration | 각각 실제 테스트 실행 URL·검사 내용·성공 및 실패 검출 예시 | agent 실제 테스트와 3개 OS matrix 구성; 전체 5종 구현·실행 증적 후속. matrix 3개는 Workflow 3종이 아님 |

CI는 각 모듈의 첫 구현 PR부터 M2에서 운영하고 M3에는 최종 증적을 수집합니다. 배포(CD)는 INF-08의 별도 역할 산출물이며 위 테스트 Workflow 5개를 대체하지 않습니다. 요금제로 제한되는 서버 브랜치 보호는 INF-07 선택 후속 작업으로 분리하여 평가용 기능 구현의 선행조건으로 삼지 않습니다.

## 평가용 실행 순서

1. 팀원별 기능 Issue와 feature PR·리뷰 기록을 제시합니다.
2. `docker compose config`와 `up --build --wait`로 3종 서비스의 준비 완료를 확인합니다.
3. UI에서 환경 등록→추천→가이드 조회를 진행하여 API·DB 통신을 보여줍니다.
4. 임시 평가 데이터를 저장하고 `docker compose down` 후 `up`하여 값이 유지되는지 확인합니다. 이 검증에서는 `down -v`를 사용하지 않습니다.
5. CPU·확보한 Apple Silicon·일반 NVIDIA·DGX Spark·AMD의 실행 로그를 조합별로 제시하고 모의 하드웨어 단위 테스트와 구분합니다. 장비 미확보·미실행은 `NOT_TESTED`로 표시합니다.
6. Fastfetch 등의 정제된 수집 출력→HW-01 보고서→API 저장·화면 표시를 보여주고 도구 부재·누락·공유 메모리 처리도 설명합니다. 감지 성공과 실제 모델 실행 성공을 분리합니다.
7. 사용한 오픈소스의 고정 버전·라이선스·수업 미사용 근거와 각 Workflow의 실제 실행 결과를 제시합니다. Metal 같은 OS API는 별도 오픈소스로 세지 않습니다. [도구별 증적 기준](OPEN_SOURCE.ko.md)을 사용합니다.

## 증적 양식

날짜, commit SHA, 장비/OS, backend 및 모델 revision, 실행 설정, 성공·실패·미실행 상태, 관련 PR/Issue, Actions URL, 개인정보를 제거한 로그 또는 화면을 포함합니다. 실측하지 않은 처리량이나 메모리 값을 채우지 않습니다.
