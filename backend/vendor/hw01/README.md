# HW-01 고정 계약 의존성

저장소 PR #35, revision e5af8055e4da3954f773d6f2d20ea9469a0d26a1에서 읽은 원본이다.
schema.json ← contracts/hardware-capability.schema.json
semantics.py ← tools/check_hardware_semantics.py
examples/ ← contracts/examples/hardware/*.json

원본을 수정하지 않았으며 manifest.json에 SHA-256을 기록했다.
2026-11-10: 예제 3개의 CRLF 변환을 제거하고 모든 파일을 위 Git revision의 blob bytes로 다시 고정했다. manifest SHA-256은 작업 폴더의 줄바꿈 변환본이 아닌 원본 Git blob과 정확히 일치한다.
2026-11-09: backend P2 scope 리뷰 수정 후 테스트 37개와 예제 3개를 재검증했다.
local_probe/reference 및 complete inventory scope 검사는 수정된 upstream이 수행하므로 중복 소비자 방어를 제거했다.
모델 실행의 PASSED/FAILED에는 40/64자리 소문자 hex revision을 요구하는 upstream 수정도 포함한다. device_access의 null revision은 허용한다.
develop 병합 전 독립 CI를 위한 고정 복사본이며, 공통 계약 병합 뒤 원본 contracts/tools 연결로 전환한다.
예제·회귀 입력은 합성 데이터이며 실제 장비 측정 증거가 아니다.
