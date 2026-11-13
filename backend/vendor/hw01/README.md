# HW-01 고정 계약 의존성

저장소 PR #53, revision 256860419fdde08b8d91bd951477691c087bef5d의 원본을 바이트 그대로 복사했다(HW-01 v0.2.0, v0.1.0 보고서도 계속 유효).
schema.json ← contracts/hardware-capability.schema.json
semantics.py ← tools/check_hardware_semantics.py
examples/ ← contracts/examples/hardware/ 의 합성 예제 3개(`report_kind=example`)

api 컨테이너는 `./backend`만 빌드 context로 받으므로 원본을 직접 읽지 못한다. 그래서 복사본을 유지한다. `manifest.json`에 SHA-256을 기록했고, `tests/test_hw01_vendor.py`가 저장소 원본과 바이트 단위로 같은지 검사한다. 원본 계약을 바꾸면 같은 PR에서 이 복사본도 갱신해야 한다.

실측 보고서(`contracts/examples/hardware/apple-m5-max-v0.2.0.json`, `report_kind=observation`)는 예제가 아니므로 여기에 복사하지 않는다. 같은 테스트가 원본 위치에서 그 보고서를 읽어 업로드 검증을 통과하는지 확인한다.

예제·회귀 입력은 합성 데이터이며 실제 장비 측정 증거가 아니다.
