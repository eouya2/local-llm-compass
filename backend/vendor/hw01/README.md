# HW-01 고정 계약 의존성

같은 저장소 PR #35, revision 43b2fb96ef5affa0a590fc1d2dd11c9421510ebc에서 읽은 파일이다.
schema.json ← contracts/hardware-capability.schema.json
semantics.py ← tools/check_hardware_semantics.py
examples/ ← contracts/examples/hardware/*.json

원본 내용은 수정하지 않았다. manifest.json에 SHA-256을 기록했다.
develop에 HW-01이 아직 병합되지 않아 BE-01 CI를 독립 실행하기 위한 임시 고정 복사본이다.
최종 HW-01 병합/리뷰 수정 뒤 공통 contracts/tools를 참조하도록 바꾸고 이 복사본을 제거한다.
hardware.py의 local_probe/reference 방어는 PR #35에 남긴 리뷰와 연결된 소비자 측 추가 검사다.
예제들은 합성 데이터이며 실제 장비 측정 증거가 아니다.
