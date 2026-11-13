# HW-04 고정 런타임 프로필 표

저장소 PR #56 (`feature/15-runtime-profiles`), revision 3f971dcd46a5d43ad75d85a1693955facbfb5609에서 읽은 원본이다.
runtime-profiles.json ← contracts/runtime-profiles.json
runtime-profiles.schema.json ← contracts/runtime-profiles.schema.json

원본 Git blob bytes를 수정 없이 복사했고 manifest.json에 SHA-256을 기록했다.
서버는 호스트의 최신 capability report의 `system.os.value`와 `system.architecture.value`가 정확히 일치하는 프로필만 선택한다. 일치가 없으면 프로필이 없으며 추측하지 않는다.
checkout에 `contracts/runtime-profiles*.json`이 있으면 `tests/test_runtime_profiles.py`가 이 복사본과 바이트 단위로 같은지 검사한다. 없으면 이유를 남기고 건너뛴다.
공통 계약이 develop에 병합되면 원본 contracts 연결로 전환한다.
