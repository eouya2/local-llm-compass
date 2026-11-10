# BE-01 API 계약 리뷰 초안

Refs #6. Python/FastAPI 기반 계약 미리보기이며 BE-01 최종 완료/제품 API 구현이 아니다.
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
/health만 성공하며 업무 API는 토큰 누락 401, 토큰 제공 시 501이다. enrollment도 501이다.
성공 schema는 후속 구현용 계약이며 Try it out으로 데이터 저장·설치·작업 실행이 일어나지 않는다.

## 검토 순서

1. CONTRACT.md: 인증·중복 요청·소유권·HW/추천·동의·lease·학습 데이터 규칙.
2. AUTHORIZATION.md: API별 역할/소유권 매트릭스.
3. openapi.json 및 examples/api.json: 모든 요청 DTO와 응답 DTO의 합성 예제.
4. tests/: 정상/거부 예제, OpenAPI lint, 정책 결정, fail-closed, HW schema/format/의미 검사.
5. VERIFICATION.md: 실행 명령·revision·성공/실패 원문.
6. WORK_PLAN.md: 합의한 전체 백엔드 순서·현재 완료 항목·팀 답변 대기 항목.
7. BE02_PREPARATION.md: 다음 DB 작업의 테이블·제약·검증 준비안 (미구현).

`python app.py`는 인가 매트릭스도 함께 갱신한다. `validation.validate_payload`로 schema/format/교차 필드/HW 의미를 오프라인 검증한다.
동의 해시는 `contract.plan_digest`로 계산하며 configuration 변경도 감지한다.

HW-01은 vendor/hw01에 revision을 고정했다. 임시 복사본의 출처·해시는 그 디렉터리 문서에 있다.
DESIGN_REVIEW.md는 초기 FE/HW 비교 이력이며 현재 규칙은 CONTRACT.md를 우선한다.
examples/api.json은 독립 DTO 예제이며 상호 연결된 실행 시나리오가 아니다. 실제 token이나 데이터는 포함하지 않는다.

## 완료 상태

- [x] 전체 OpenAPI 요청/응답, 비공개 API 인증 경계, 소유권·오류·중복 키 정책
- [x] dataset 필수 metadata, non-empty JSONL text, 정상/실패 검증
- [x] HW-01 고정 revision의 schema·format·의미 검사 연결
- [ ] frontend/infrastructure 승인 및 인증/TTL/추천 제안 확정
- [ ] HW-01 리뷰 수정·최종 공통 계약 연결
- [ ] BE-02 DB migration 및 이후 실제 인증/권한/작업 API 구현 (후속 이슈)

계약 전용 revision에서도 `backend / migration-pytest`는 backend 테스트를 실제 실행합니다.
DB 모듈·migration·Alembic 설정이 모두 없는 단계만 migration 실행을 생략하고 그 사실을 Actions summary에 남깁니다.
DB 구현이 하나라도 들어오면 `alembic.ini`와 `migrations/versions`를 필수로 검사하고 upgrade → downgrade → upgrade를 수행합니다. 일부 파일 누락을 계약 단계로 숨기지 않습니다.
계약 전용 CI도 별도로 유지합니다. 미확정 계약과 역할 승인이 남아 있어 Draft와 Issue 열린 상태를 유지합니다.

프론트의 기본 화면 mock·수동 입력 분리·추천 상태 연결은 FRONTEND_HANDOFF.md를 참조한다. HW-01 pin은 고정 model revision 검증을 포함한 e5af805이며 공통 계약 병합/실제 업로드 검증은 남아 있다.
