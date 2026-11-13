# 2026-11-10 하드웨어 재검토·백엔드 인수 검증

검토한 원격 revision: HW-01 e5af805, HW-02 266f048, BE-01 f7efeed, BE-02 f1647ab, BE-03 dfb0875.
GitHub PR #35/#37의 백엔드 재검토와 팀원이 반영한 백엔드 변경의 인수 기록이다.
다른 역할의 collector·추천 알고리즘·CI 실행 환경은 구현/수정하지 않았다.

## HW와 소비 계약

- HW-01: `python -m pytest tests -q` → `39 passed, 69 subtests passed in 0.78s`.
- 의미 검사 예제 3개 PASS, 의존성 문서 `--check` exit 0.
- HW-02: agent/src를 PYTHONPATH로 지정한 `python -m pytest agent/tests tests -q` → `402 passed, 1 skipped, 69 subtests passed in 6.10s`.
- Ruff 0.14.4 `python -m ruff check src tests` → `All checks passed!`.
- 로컬 환경 Windows/Python 3.14.5/pytest 9.2.0. Windows symlink 생성 권한으로 1건을 실행하지 못했으며 OS 설정을 바꾸지 않았다.
- 원격 266f048의 agent/tests + tests/test_hardware_contract.py: Linux/macOS/Windows 각 397 passed, skip 없음, Ruff 성공. 로컬 전체 tests와 범위가 다르다.

현재 backend 진입점의 JSON Schema/format/의미 검증으로 Fastfetch 합성 fixture 8종을 모두 확인했다.
3 workload × 2 실행 상태의 revision 허용/거부 42 control과 기존 local_probe/reference 거부/정상 control도 확인했다.
device_access null revision은 허용한다. 합성 계약 검증이며 실제 모델/장비 실행 증거가 아니다.

## 원본 바이트 보완

BE-01/02/03의 schema와 의미 검사 파일은 e5af805 원본과 일치했지만,
예제 3개는 CRLF 변환 때문에 내용이 같아도 Git 원본의 SHA-256과 달랐다.
manifest는 변환된 복사본의 hash였으므로 기존 자체 hash 검사만으로 원본과의 바이트 차이를 검출하지 못했다.
불일치 대조를 먼저 확인한 뒤 원본 Git blob bytes로 다시 복사하고 manifest를 갱신했다.
기능·schema 규칙을 바꾸거나 줄바꿈 차이를 검사에서 무시하지 않았다.

f75250c에서 5개 고정 파일을 보완했고, 3개 backend 브랜치 모두 원본 byte equality와 SHA-256 일치를 확인했다.
기존 manifest/인가/계약 테스트도 유지된다. frozen migration 0001–0003은 변경하지 않았다.
보완 후 BE-01 `python -m pytest tests -q`: `219 passed, 1 warning in 5.81s`.

## 백엔드 변경 인수

- 0004_runner_lease_gate: 신규 배정은 runner tuple 쓰기 → job lock, 폐기는 기존 lease를 정해진 순서로 선점하고 job 취소 요청/lease 해제를 수행한다.
- 갱신과 폐기는 lease → job 순서를 공유한다. FOR NO KEY UPDATE는 이벤트 FK의 KEY SHARE와 공존한다.
- 오래된 REPEATABLE READ 폐기의 40001 및 transaction 전체 재시도, 양방향 배정/갱신 순서·이벤트 FK 경합 회귀를 확인했다.
- 후속 scheduler/작업 API는 DATABASE.md의 잠금 순서·전체 transaction 재시도를 지켜야 한다. 그 API가 구현됐다는 뜻은 아니다.
- UTC 연도 경계를 벗어나는 timestamp의 OverflowError를 정제된 400으로 처리하는 변경/두 HTTP 회귀를 확인했다.
- 로컬 dfb0875의 비DB 검사: `258 passed, 82 deselected, 1 warning in 10.88s`. 로컬 DB 검사는 실행하지 않았다.
- 원격 f1647ab의 전체 실제 PostgreSQL 검사 286 passed, dfb0875는 340 passed를 확인했다. 최종 보완 head의 Checks는 PR에 별도로 기록한다.

잠금 검토는 [PostgreSQL 17 행 잠금 규칙](https://www.postgresql.org/docs/17/explicit-locking.html#LOCKING-ROWS)과
[REPEATABLE READ 재시도 규칙](https://www.postgresql.org/docs/17/transaction-iso.html#XACT-REPEATABLE-READ)을 대조했다.

## CI 적용 범위

팀원이 반영한 기존 workflow의 shell을 수정 없이 임시 fixture에서 실행했다.
contract-only는 exit 0/migrations=false 및 미검증 summary, 완전한 DB 구성은 exit 0/migrations=true였다.
database.py만 있음/migrations만 있음/alembic.ini만 있음의 불완전한 구성 3종은 모두 exit 1이었다.
계약 단계에서도 실제 backend pytest는 항상 실행한다. DB 브랜치에서는 migration 왕복을 실행한다.
따라서 BE-01의 초록색 검사가 migration 구현/실행 성공을 뜻하지 않는다. 실행 환경·적용 방식의 최종 합의는 인프라 검토 대상이다.

리뷰 대상 원본이나 CI 파일은 변경하지 않았다. 변경한 구현 파일은 backend의 고정 예제·manifest/출처 문서다.
운영 인증·권한·key 공급, HW/REC 공통 계약 freeze와 최종 연결, 다른 역할 승인은 남아 있다.
우리 Draft/열린 Issue 상태를 유지하며 PR 병합이나 Issue 종료는 하지 않는다.
