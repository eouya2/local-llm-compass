# 백엔드 API

Python/FastAPI와 PostgreSQL을 사용한다. 인증·소유권, 카탈로그, 진단 보고서, 추천 snapshot, 설치 계획·동의, 작업·lease·취소·재시도, 로그·결과와 증적 번들을 구현한다. #89에는 수동 사양 미리보기, 대화, 고정 데이터셋, 학습 어댑터 업로드·다운로드도 포함된다.

최신 문서 기준은 #89 `2c1ae37`와 백엔드 후속 브랜치다. **develop 병합·현재 head의 독립 승인은 별도**다. 완료 조건은 [대조표](COMPLETION_AUDIT_20261118.md), 실제 실행·실패와 수정·한계는 [최종 검토 기록](FINAL_REVIEW_20261118.md)을 따른다. 이전 VERIFICATION 문서의 커밋별 결과는 당시의 이력이다.

## 실행

Python 3.13 이상에서 저장소 루트 기준:

```sh
python -m venv .venv
# POSIX: source .venv/bin/activate
# Windows PowerShell: .venv/Scripts/Activate.ps1
python -m pip install -e './backend[test]' -e './recommendation[test]'
cd backend
python -m alembic upgrade head
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

DB와 암호화 key 환경은 [DATABASE.md](DATABASE.md), [CATALOG.md](CATALOG.md)를 따른다. 로컬 사용자 인증은 운영자의 `LOCAL_OWNER_TOKEN` Bearer 하나를 `local-owner`로 인정한다. 미설정은 사용자 verifier 미연결 501, 누락·잘못된 토큰은 401이다. 다중 사용자 로그인·외부 공개는 현재 운영 범위가 아니다.

프론트 기준은 상대 경로 `/api/v1`이다. API 직접 주소와 Compose의 web 프록시 주소는 실행 경로가 다르므로 [인계 문서](CONNECTION_HANDOFF.md)를 확인한다. `/health`는 프로세스 생존, `/health/ready`는 실제 DB 연결과 정확한 Alembic head를 검사한다. `/docs`에서 계약을 확인하며, 계약 원본은 models.py와 contract.py이다. `python app.py`로 openapi.json과 AUTHORIZATION.md를 갱신한다.

## 테스트

Python·venv와 Docker가 준비된 Linux/WSL에서 저장소 루트 기준:

```sh
bash scripts/test-local.sh contract backend
```

이 스크립트는 임시 PostgreSQL에서 migration 왕복과 전체 backend 검사를 실행한다. 개별 실행은 backend에서 `python -m pytest tests -m 'not database' -q`, 전용 `_test` DB 설정 후 `python -m pytest tests -q`이다. 실제 데이터가 있는 DB에서 downgrade 왕복을 실행하지 않는다.

Windows 네이티브와 Linux API 컨테이너 검증을 구분한다. directory fsync·프로세스 신호에는 OS 제약이 있다. 이번 실제 환경·의존성·skip·날짜·소스는 FINAL_REVIEW_20261118.md에 기록한다. 시작되지 않은 Actions를 테스트 성공으로 표시하지 않는다.

## 인계 문서

- AUTHORIZATION.md: API별 역할·소유권. 실제 HTTP/DB 검증은 tests에 있다.
- RUNNER_LIFECYCLE.md: 등록·credential·heartbeat·폐기·갱신.
- CAPABILITIES.md와 RECOMMENDATIONS.md: 진단·추천·서버 계획·동의. 수동 미리보기와 실행 가능한 관측을 구분한다.
- JOB_CONTROL.md: 배정·lease·종료·늦은 중지 확인·재시도·대화.
- TRAINING.ko.md와 ARTIFACTS.md: 지원 근거가 있는 고정 학습 설정과 어댑터 무결성·소유자 다운로드.
- EVIDENCE_BUNDLE.md: 비밀·프롬프트 원문을 제외한 증적과 재현 기준. checksum은 발급자 서명이 아니다.
- proposals/REC07_RUNTIME_BINDING.md: 미승인 runtime 상태 초안. 운영 API에 적용하지 않았다.

합성 보고서·정책·Agent 이벤트 테스트와 실제 장비 실행을 구분한다. 실제 CPU D6 증거는 #52의 `098e48a` 기록이며, #89의 모든 장비·학습 실행을 이번 검토에서 다시 수행한 것은 아니다. 완료 연동 조건과 타 역할 검토 후 이슈 종료를 별도로 판단한다.
