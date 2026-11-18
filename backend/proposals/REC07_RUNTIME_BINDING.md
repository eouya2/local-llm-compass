# REC-07 runtime binding proposal

2026-11-18, #70/#73/#75의 runtime ID 수정 요청에 대한 백엔드 협의안이다. **미승인 초안**이며 실제 OpenAPI·REC schema·추천 알고리즘·런타임 API에는 적용하지 않았다. REC 담당의 계약 결정 후 버전을 올려 반영한다.

## 제안

- `installation_profile_id`는 서버가 선택한 고정 설치 프로필 ID다. 관측값이라고 주장하지 않는다.
- `runtime_state=planned`는 해당 프로필을 설치할 계획이며 `observed_runtime_id=null`이다. CPU 런타임을 아직 설치하지 않은 PC도 관측된 CPU/pool과 검증한 설치 프로필로 추천·설치 계획을 만들 수 있다. 실제 실행 검증은 계속 `NOT_TESTED`다.
- `runtime_state=observed`는 별도 `observed_runtime_id`가 그 소유자의 원본 보고서 `runtimes[].id`에 존재하고 장치·pool·backend/version 연결이 검증된 경우다. 프로필 ID를 이 필드에 복사하지 않는다.
- `report_id`, `device_id`, `memory_pool_id`는 한 소유 보고서에서 해결한다. CPU의 `system_ram`/`shared_system` 실행 환경 pool은 한 번만 사용한다. GPU 전용 pool을 CPU에 빌리지 않는다.
- 실제 운영에서 `installation_profile_id`는 고정 표의 metadata/checksum과 함께 snapshot·plan digest·동의·claim·lease까지 그대로 보존한다.

초안 schema와 성공/실패 fixture를 이 디렉터리에 두었다. schema는 상태와 null/type 관계만 검증한다. 소유권·보고서 참조 존재·backend/version·device/pool 연결은 실제 API adapter의 의미 검증이 필요하며 이 초안 테스트가 그 검증을 완료했다는 뜻은 아니다.

## 합의 후 필요한 통합 회귀

| 입력/변화 | 기대 동작 |
| --- | --- |
| 설치 전 CPU, 유효한 관측 pool과 고정 프로필 | planned, observed ID null, 실행 검증 NOT_TESTED |
| 설치된 CPU/GPU runtime의 실제 ID·device/pool/backend/version 일치 | observed, 관측 ID와 설치 프로필을 각각 보존 |
| 타인 보고서/미존재 보고서 | 기존 404 정책 유지 |
| 존재하지 않는 관측 ID 또는 다른 device/pool 연결 | ready를 만들지 않고 구체적인 needs_information |
| 설치 프로필 checksum/revision 변경 | 기존 동의 재사용 금지, 재추천·새 계획 요구 |
| 설치 후 새 보고서 도착 | 새 관측으로 재추천하며 이전 snapshot은 수정하지 않음 |
| 과거 runtime_id 하나만 있는 저장 결과 | 관측으로 자동 승격하지 않음. 조회 호환성과 신규 실행 허용을 별도로 검증 |

## REC 담당 확인 항목

1. 위 필드명과 상태를 REC 요청/Target 및 snapshot에 함께 넣을지, 계약 버전을 어떻게 올릴지.
2. planned 경로에서 보고서의 설치 runtime 연결을 대신하는 고정 profile/device/pool 검증의 책임 범위.
3. observed로 인정할 backend·version·build/checksum의 최소 일치 기준과 unknown 처리.

기존 `runtime_id`에 설치 프로필을 넣는 P2는 이 문서를 작성했다고 해결되지 않는다. 계약 합의와 실제 adapter 수정·통합 회귀·재리뷰 후 완료 여부를 판단한다.
