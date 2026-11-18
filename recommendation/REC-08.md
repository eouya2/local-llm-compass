# REC-08 선택 알고리즘 v1

Refs #31. REC-07의 Request/Response와 공개 JSON Schema는 변경하지 않는다.
현재 범위는 고정 mock catalog를 사용한 모델+backend+설정 조합 생성, 후보 필터,
결정적 정렬과 trace다. 실제 BE 카탈로그·HW 보고서 adapter, REC-02/03/04의
메모리 계산·학습 판정 연결은 후속 통합이며 #31 완료를 주장하지 않는다.

## 호출

```python
from rec08_selector import ALGORITHM_REVISION, recommend, recommend_with_trace

# request: 검증된 rec07_contract.Request
# catalog: CatalogSnapshot (명시적 evidence_as_of 및 동일 revision)
# platforms: rec06_contract.load_catalog(...)로 검증한 REC-06 계약
response = recommend(request, catalog, platforms)
result = recommend_with_trace(request, catalog, platforms)
wire_response = result.response.model_dump(mode="json")
decision_trace = result.trace
```

`algorithm_revision`에는 실행 코드의 `ALGORITHM_REVISION`을 넣는다. 이는 선택기와
REC-01/06/07 소스 네 파일의 LF 정규화 SHA-256이며 Git commit을 사칭하지 않는다.
trace에는 알고리즘 version/revision, 요청·catalog·platform fingerprint,
근거 평가일, 예산, 모든 후보의 설정·지원 상태·선택/제외 규칙·점수·근거 참조를 남긴다.
동일 입력에는 같은 응답/trace를 반환한다. 현재 시각이나 무작위 값을 읽지 않는다.
근거의 만료는 snapshot의 명시적 `evidence_as_of`로 판단하므로 replay 시 그 값도 보존한다.

## 카탈로그·대상 입력의 책임

- `ModelIdentity`와 명시적인 `Option` 목록을 `expand_candidates()`에 전달하면
  모델+작업+backend+설정별 안정적인 ID가 생성된다. 추론/LoRA/QLoRA는 별도 Option이며
  학습 rank·dataset revision을 임의 생성하지 않는다. 같은 설정의 메타데이터 충돌은 거부한다.
- BE adapter가 접근 권한·활성 상태·고정 모델 revision·라이선스와 정확한 configuration을
  확인한 snapshot을 구성한다. catalog가 비었으면 REC-07 Request의 min_length=1을 우회하지 않고
  BE 사전 단계에서 no_candidates를 반환한다. 조회 실패를 빈 catalog로 바꾸면 안 된다.
- `Target`은 서버가 소유권을 확인한 동일 report의 runtime/device/pool 및 범위를 검증한 값이다.
  선택기는 raw HW 보고서의 소유권·관측 신뢰도를 다시 검증하는 보안 경계가 아니다.
  request와 target의 report/runtime/device/pool 연결은 반드시 일치해야 한다.
- CPU profile 비교는 WSL이면 cpu-wsl, 나머지 context는 같은 OS·arch의 CPU profile을 쓴다.
  unknown을 실제 native_host 관측으로 변경하지 않는다. container도 CPU binary 비교만 허용한다.
  container에서는 반드시 **컨테이너 안의 runtime과 제한된 메모리 pool**을 입력해야 한다.
  호스트 가용량으로 대신 채우지 않으며 scope/연결이 불명확하면 target=None 또는 null 관측으로 보류한다.
- GPU는 REC-06의 context/vendor/device_kind 조건을 그대로 지킨다. Spark에는 별도
  verified_platform=dgx-spark 확인이 필요하다. AMD를 CUDA runner로 대체하지 않는다.
  선택기 한 번은 대상 하나만 다룬다. 백엔드는 적용 가능한 런타임마다(GPU 먼저, 그다음 CPU)
  Target을 하나씩 만들어 따로 호출하고 각 trace를 보존한 뒤 GPU 순위 다음에 CPU 순위를 잇는다.
  llama.cpp Metal 후보는 runner `metal-native`, CUDA 후보는 `cuda-worker`를 쓴다.
- REC-06의 conditional 행은 각 **정확한 condition 문구**에 대응하는 검증 참조가 모두 있어야 한다.
  플랫폼 계약 자체를 모델 지원 근거로 사용하지 않는다. REC-01 exact Cell의 유효하고
  충돌 없는 supported 근거도 별도로 필요하다. unknown 행은 이 참조로 승격할 수 없다.
  실제 참조를 확인하고 공급하는 작업은 후속 adapter 책임이다.
- mock snapshot/request에는 placeholder=true를 함께 쓴다. 서로 다르면 invalid_request다.
  preview ready는 실행 승인이 아니며, 실제 요청에서는 placeholder 모델을 제외한다.

## 필터와 메모리

활성·접근 가능 모델, 모델 revision/license, 동일 target/runner/backend,
작업·dataset 일치, 최소 문맥과 모델의 명시적 최대 문맥, REC-06 조건, REC-01 근거, 메모리 예산을 검사한다.
unsupported/알려진 제약 위반은 제외하고, unknown/conditional/근거 충돌·만료는
정보 부족으로 남긴다. 적격 후보가 있으면 ready와 적격 대안만 반환하고,
없을 때 해결 가능한 unknown이 남으면 needs_information, 모두 제약 위반이면 no_candidates다.

`MemoryEstimate`는 bytes·confidence·reference를 함께 받는다. 계산기를 구현한 것으로
표시하지 않으며, 모델 파일 크기를 메모리 요구량으로 대체하지 않는다.
CPU 예산은 available_bytes-reserved_bytes, GPU는 그 값과 대상 GPU 한도의 최솟값이다.
등호는 허용하고 음수 예산은 부적격이다. 0은 0, null은 unknown으로 유지한다.
reserved_bytes 정책 값·revision은 BE/REC 합의 후 BE snapshot에 보존한다.
선택기에 숨은 기본 예약량이나 20% 규칙을 추가하지 않았다.
M5 메모리·속도 측정값을 Spark/WSL 실측값으로 재사용하지 않는다.

## 정렬과 실행 상태

| 목표 | 첫 정렬 키 |
|---|---|
| memory | 예상 bytes 오름차순 |
| context | 최소 문맥 충족 후 context_tokens 내림차순 |
| quality | 전 후보에 동일 comparison_group의 실측 정답률이 있으면 score 내림차순, 아니면 quality_rank 오름차순 |
| speed | 전 후보에 동일 comparison_group의 실측이 있으면 tok/s 내림차순, 아니면 speed_rank 오름차순 |

`quality`는 `{score: 0..1, comparison_group, reference}`로, 그 카탈로그 모델 파일(GGUF 양자화
또는 MLX snapshot)을 고정·버전 관리된 평가 세트로 측정한 정답률이다. `speed`는
`{tokens_per_second, comparison_group, reference}`다. 두 측정 모두 후보 ID·digest에 들어가지 않는다.
측정이 하나라도 없거나 비교군이 다르면 **전 후보에** 명시적 정책 순위(quality_rank/speed_rank)를
사용하고 한국어 reasons에 정책 순위임을 표시한다. 필요한 정책 순위가 없으면 추가 정보를 요구한다.
실측으로 정렬하면 trace의 `ranking_policy`는 `measured_quality`/`measured_speed`이고 reasons에
"같은 평가 세트에서 실측한 정답률 순" 또는 "같은 비교군에서 실측한 생성 속도(tok/s) 순"을 남긴다.
비교군은 adapter가 같은 평가 세트·장비/설정/측정 조건으로 비교 가능함을 확인해야 한다.
`speed`·`quality`·`memory`에 `estimated: true`가 있으면 그 값은 측정이 아니라 HW-05 측정으로 맞춘
추정식의 값이다(C8: 측정하지 않은 카탈로그 모델, 예: Hugging Face에서 가져온 모델). 같은 단위·같은
비교군이면 실측값과 함께 정렬하며, 그 경우 정렬 reasons는 "실측·추정 … 순"으로 바뀌고, 추정값을 쓴
후보에는 메모리·순위 값이 추정임을 밝히는 reasons를 더한다. `estimated`는 후보 ID에 들어가지 않는다.
공통 tie-break는 설치 항목 수 → 예상 bytes → candidate_id 오름차순이다.

카탈로그가 FAILED를 보고한 후보는 제외한다. PASSED를 받더라도 선택기는 실제 실행 증거의
report/runtime/device/model/config binding을 검증하지 않으므로 출력으로 승계하지 않는다.
모든 출력은 NOT_TESTED다. 기존 PASSED의 정확한 결합은 후속 실행 증적 adapter에서 처리한다.
감지·설치·다운로드·실행·동의 API는 호출하지 않는다.

## 검증

recommendation 디렉터리에서:

```text
python -m pip install -e ".[test]"
python -m pytest tests -q
python -m tools.build_rec08_fixtures
```

fixture 재생성은 알고리즘 변경을 검토한 후에만 한다. 기존 고정 fixture로 먼저 회귀를 검사한다.
fixtures/rec08의 CPU-only·M5·Spark·WSL2 네 파일은 모두 합성 CPU 경로이며 실측 보고서가 아니다.
실제 모델/BE 저장·조회 및 REC-02/03/04 연결 검증 전에는 #31을 닫지 않는다.
