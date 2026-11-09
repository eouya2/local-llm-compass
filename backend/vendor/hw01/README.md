# HW-01 고정 계약 의존성

저장소 PR #35, revision 9f49fb26457133f00a77152f054c287193eab6b3에서 읽은 원본이다.
schema.json ← contracts/hardware-capability.schema.json
semantics.py ← tools/check_hardware_semantics.py
examples/ ← contracts/examples/hardware/*.json

원본을 수정하지 않았으며 manifest.json에 SHA-256을 기록했다.
2026-11-09: backend P2 scope 리뷰 수정 후 테스트 37개와 예제 3개를 재검증했다.
local_probe/reference 및 complete inventory scope 검사는 수정된 upstream이 수행하므로 중복 소비자 방어를 제거했다.
develop 병합 전 독립 CI를 위한 고정 복사본이며, 공통 계약 병합 뒤 원본 contracts/tools 연결로 전환한다.
예제·회귀 입력은 합성 데이터이며 실제 장비 측정 증거가 아니다.
