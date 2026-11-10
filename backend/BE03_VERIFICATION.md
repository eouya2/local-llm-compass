# BE-03 검증 증적

Refs #8, Draft PR [#41](https://github.com/eouya2/local-llm-compass/pull/41).
기록 날짜: 2026-11-09 KST. 테스트 대상 코드 revision: `fee0acd230dd508d26e21d14c4f40ea212802612`.
이후 문서 갱신은 코드 변경과 구분한다. 최신 PR head의 Checks도 별도로 확인한다.

## 범위와 환경

- 로컬: Windows / Python 3.14.5 / pytest 9.2.0 / cryptography 50.0.2.
- 원격: 기존 GitHub backend workflow의 Ubuntu / Python 3.13 / postgres:17 서비스.
- 임의의 전용 테스트 schema를 생성하고 해당 schema만 정리한다. 기존 개발 DB/volume을 초기화하지 않는다.
- 327개: 비DB 256개 + 실제 PostgreSQL 71개. 이 중 신규 BE-03 DB 테스트는 15개다.
- 테스트에서만 신뢰된 user principal을 주입했다. 실제 로그인·토큰 검증·운영 권한 발급의 성공 증거가 아니다.
- 합성 fixture를 사용하며 실제 장비·모델 학습/추론·외부 OSS 연동·Compose E2E 증거와 구분한다.

## 명령과 실제 결과

실행 위치: backend. DATABASE_URL과 테스트 암호화 key는 환경/fixture로 공급하며 값을 기록하지 않는다.

### 로컬 OpenAPI 생성

```sh
python app.py
```

종료 0, 생성된 OpenAPI와 실행 중 명세의 일치/lint는 아래 계약 테스트에서 검증했다.

### 로컬 계약·HTTP 경계

```sh
python -m pytest tests -m 'not database' -q
```

```text
256 passed, 71 deselected, 1 warning in 6.01s
```

이 로컬 실행에서 DB 71개는 실행하지 않았다. Docker는 기존 WSL2 가상화 제한으로 실행하지 않았고 OS 설정을 변경하지 않았다.

### GitHub 계약

[실행 job](https://github.com/eouya2/local-llm-compass/actions/runs/42604889814/job/129118215340), 코드 `fee0acd`.

```sh
python -m pytest tests -m 'not database' -q --junitxml=test-results/contract.xml
```

```text
256 passed, 71 deselected, 1 warning in 8.62s
```

로그 시각: `2026-11-09T10:56:29.8366964Z`, 종료 0.

### GitHub PostgreSQL

[실행 job](https://github.com/eouya2/local-llm-compass/actions/runs/42604889852/job/129118215742), 코드 `fee0acd`.
기존 workflow 명령은 아래와 같으며 변경하지 않았다.

```sh
python -m alembic upgrade head
python -m alembic downgrade base
python -m alembic upgrade head
python -m pytest tests --junitxml=test-results/backend.xml
```

```text
327 passed, 1 warning in 8.00s
```

로그 시각: `2026-11-09T10:56:43.6400220Z`, migration과 전체 테스트 종료 0, skip 없음.
경고는 기존 Starlette/httpx TestClient deprecation 1건이다.

## 성공·실패 경로

- 모델/데이터셋 필수 metadata 누락·잘못된 revision/license/checksum·음수/DB 범위를 넘는 size → 400.
- 인증되지 않은 identity 헤더·토큰은 성공 처리되지 않는다. 모델 변경 권한 부족 → 403.
- 다른 사용자의 private dataset 조회/등록 충돌/비활성화 및 공용 예제 변경 시도 → 404.
- 동일 ID/revision의 다른 metadata·동일 key의 다른 payload/만료/동시 진행 → 409.
- 날짜 format·잘못된 JSON/Unicode·1 MiB 초과 body·잘못된 path/query → 정제된 400.
- DB 설정/암호화 key 부재·이전 key 폐기·다른 principal의 응답 암호문 바꿔치기 → 일반적인 503, 원문 비노출.
- 등록/replay 후 사용자 권한/계정 상태 재검사, 동일 key 동시 HTTP 요청의 단일 row/응답 보존.
- 암호화 실패 시 실제 모델 metadata/키 예약 모두 rollback.
- 같은 dataset의 서로 다른 revision 동시 등록 → 두 요청 모두 201, 세 revision 보존.
- key 회전 후 이전 응답/cursor 복호화, 사용자/catalog/변조 cursor 거부, revision 경계 페이지 누락/중복 없음.
- 비활성 모델은 활성 목록에서 제외하고 정확한 revision/과거 candidate FK는 보존.
- 초기 JSONL manifest/checksum/행 검증과 명시적 공용 seed·반복 seed·운영 비활성화.

실제 추천 API의 비활성 후보 제외는 REC-06/07/BE-04 연결 후 추가로 검증해야 한다.

## 실제 실패 검출과 수정 기록

첫 원격 코드 `5e9277ebe9b789c9d8868ab1e2a299c052e30dc5`,
[실패 job](https://github.com/eouya2/local-llm-compass/actions/runs/42604401767/job/129116536926).

```text
FAILED tests/test_catalog_database.py::test_exact_idempotent_response_survives_deactivation_and_payload_reordering - AssertionError: assert 201 == 409
1 failed, 322 passed, 1 warning in 12.97s
```

충돌 테스트가 size_bytes=1을 '변경된 값'으로 고정했지만 원래 fixture 값도 1이었다.
같은 payload에 201을 재생한 구현 동작은 올바르며, 테스트를 기존 값+1로 변경해 실제로 다른 payload의 409를 검증했다.
`53b91c6`에서 이 수정과 추가 입력 범위/Unicode 검증 후 `325 passed, 1 warning in 9.85s`를 확인했다.
후속 검토에서 shared→exclusive dataset 잠금 승격 위험을 없애고 동시 revision/암호문 격리 테스트 2개를 추가했다.
최종 코드 `fee0acd`는 위 327개를 모두 통과했다. workflow·skip 조건·요구 assertion을 완화하지 않았다.

## 남은 완료 조건

BE-01/02 계약 합의/선행 병합, frontend/recommendation 독립 승인, 인증/권한 공급,
key 배포/보존 정책, REC-01 수정 및 REC-06/07 실제 연결은 남아 있다.
현재 기본 서버는 여전히 미검증 토큰으로 업무 성공을 허용하지 않는다. PR #41은 Draft이며 #8을 닫거나 병합하지 않는다.
