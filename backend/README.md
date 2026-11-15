# 백엔드 API 계약·DB·카탈로그 리뷰 초안

Refs #6, #7, #8, #10. Python/FastAPI 기반 계약·DB·카탈로그·진단/동의 검토 초안이다.
44개 API 동작의 요청·응답, 인증 경계, 소유권, 오류, idempotency, 학습 데이터와 HW-01 연결을 정의한다.

## 실행

Python 3.13 이상, backend 디렉터리에서:

```sh
python -m venv .venv
# Windows: .venv/Scripts/activate / POSIX: source .venv/bin/activate
python -m pip install -e '.[test]'
python app.py
python -m pytest tests -q
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

http://127.0.0.1:8000/docs 에서 요청/응답 예제를 본다.
명세 원본은 models.py + contract.py, 생성물은 openapi.json이다. 변경 후 생성 및 테스트한다.
/health는 프로세스 생존만 확인한다. /health/ready는 실제 DB 연결과 migration head가 일치할 때만 200이며 설정 누락·연결 실패·head 불일치에는 503이다.
업무 API는 토큰 누락 401이다. `LOCAL_OWNER_TOKEN`을 설정하면 로컬 단일 사용자 모드(D1)로 그 토큰만 사용자 `local-owner`로 인정하고(처음 사용 시 생성, 비활성화되면 401), 틀린 토큰은 401, 형식이 잘못된 설정은 503이다. 설정하지 않으면 사용자 토큰은 기존대로 501이다.
성공 schema는 후속 구현용 계약이며 Try it out으로 데이터 저장·설치·작업 실행이 일어나지 않는다.
BE-03의 8개 카탈로그 동작은 DB 구현과 HTTP/실DB 테스트가 있다. 사용자 인증은 D1 로컬 소유자 토큰만 있으며 다중 사용자 로그인은 없다.
BE-05의 진단·capability·설치 계획·동의 12개 동작도 DB 구현이 있다. CAPABILITIES.md에서 서명·인증·HW-03 연결의 남은 경계를 확인한다.
BE-04 작업 API는 llama.cpp·MLX 추론과 실측 설정이 있는 MLX LoRA/QLoRA 학습을 생성·claim한다. claim 응답에 후보가 고른 고정 런타임과 모델 revision(MLX 파일 목록 포함), 학습이면 생성 때 고정한 dataset_manifest를 담는다. runner는 자신의 유효 lease에 묶인 파일만 받는다. 학습 준비·전후 비교 방법과 한계는 [TRAINING.ko.md](TRAINING.ko.md), 작업 제어 규칙은 JOB_CONTROL.md를 참조한다.
신뢰된 서버 principal 연결, 암호화 key 환경·공용 예제 등록과 남은 합의는 CATALOG.md를 참조한다.

## 검토 순서

1. CONTRACT.md: 인증·중복 요청·소유권·HW/추천·동의·lease·학습 데이터 규칙.
2. AUTHORIZATION.md: API별 역할/소유권 매트릭스.
3. openapi.json 및 examples/api.json: 모든 요청 DTO와 응답 DTO의 합성 예제.
4. tests/: 정상/거부 예제, OpenAPI lint, 정책 결정, fail-closed, HW schema/format/의미 검사.
5. VERIFICATION.md: 실행 명령·revision·성공/실패 원문.
6. WORK_PLAN.md: 합의한 전체 백엔드 순서·현재 완료 항목·팀 답변 대기 항목.
7. DATABASE.md: BE-02 실제 스키마·ERD·migration·제약·보존 정책 초안과 남은 합의.
8. BE02_VERIFICATION.md: 실제 PostgreSQL 검증·동시성·query plan 증적. BE02_PREPARATION.md는 착수 전 검토 이력.
9. CONNECTION_HANDOFF.md: 인프라·프론트 담당에게 전달할 백엔드 연결 조건과 현재 미구현 경계.
10. CATALOG.md: BE-03 등록·조회·비활성화, 소유권·중복 요청·암호화·공용 예제와 테스트 경계.
11. BE03_VERIFICATION.md: BE-03 실제 HTTP/DB 검사와 실패 검출·수정 기록.
12. BE02_REVIEW_FIX_20261110.md / BE03_REVIEW_FIX_20261110.md: 숫자 타입·목록 snapshot 리뷰 수정의 재현과 검증.
13. CAPABILITIES.md / BE05_VERIFICATION.md: 진단·보고서·설치 계획·동의 구현과 실제 검사 범위.

`python app.py`는 인가 매트릭스도 함께 갱신한다. `validation.validate_payload`로 schema/format/교차 필드/HW 의미를 오프라인 검증한다.
동의 해시는 `contract.plan_digest`로 계산하며 configuration 변경도 감지한다.

HW-01은 vendor/hw01, HW-04 런타임 프로필 표는 vendor/runtime-profiles, MLX 모델 manifest는 vendor/mlx-model-manifests에 revision을 고정했다. 임시 복사본의 출처·해시는 각 디렉터리 문서에 있다.
DESIGN_REVIEW.md는 초기 FE/HW 비교 이력이며 현재 규칙은 CONTRACT.md를 우선한다.
examples/api.json은 독립 DTO 예제이며 상호 연결된 실행 시나리오가 아니다. 실제 token이나 데이터는 포함하지 않는다.

## 완료 상태

- [x] 전체 OpenAPI 요청/응답, 비공개 API 인증 경계, 소유권·오류·중복 키 정책
- [x] dataset 필수 metadata, non-empty JSONL text, 정상/실패 검증
- [x] HW-01 고정 revision의 schema·format·의미 검사 연결
- [ ] frontend/infrastructure 승인 및 인증/TTL/추천 제안 확정
- [ ] HW-01 리뷰 수정·최종 공통 계약 연결
- [ ] BE-02 DB migration 및 이후 실제 인증/권한/작업 API 구현 (후속 이슈)

BE-02 브랜치에는 실제 Alembic migration이 있다. DATABASE_URL을 설정한 테스트 DB에서
`python -m alembic upgrade head` 후 전체 pytest를 실행한다. 임시 DB에서만 downgrade 왕복을 검사한다.
계약 CI는 DB 테스트를 명시적으로 제외하고 migration CI는 PostgreSQL에서 전체 테스트를 실행한다.
계약 전용 revision에서도 backend 테스트는 실제 실행한다. DB 모듈·migration·Alembic 설정이 모두 없는 단계만 migration을 생략하고 Actions summary에 미실행을 기록한다.
DB 구현이 하나라도 들어오면 `alembic.ini`와 `migrations/versions`를 필수로 검사하고 upgrade → downgrade → upgrade를 수행한다. 일부 파일 누락을 계약 단계로 숨기지 않는다.
카탈로그/진단/계획/동의의 테스트용 HTTP→DB 연동과 제품 인증·작업 실행은 구분한다. 미합의 항목은 Draft로 공유하고 승인·연결 검증 전 이슈를 닫거나 병합하지 않는다.

프론트의 기본 화면 mock·수동 입력 분리·추천 상태 연결은 FRONTEND_HANDOFF.md를 참조한다. HW-01 pin은 고정 model revision 검증을 포함한 e5af805이며 공통 계약 병합/실제 업로드 검증은 남아 있다.
