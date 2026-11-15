# [REC-07] 추천 입출력 계약 초안

FE-03·FE-04는 fixtures/rec07의 요청과 응답을 사용한다. JSON Schema는 schemas/에 있다. 이는 내부 추천 모듈 계약이다. BE 요청의 report_id·workload·priority를 받아 HW 보고서와 카탈로그에서 세부 입력을 채운다. context 우선 목표의 BE API 매핑은 리뷰에서 합의한다. 선택 알고리즘은 REC-08에서 구현한다.

| 입력 | 해석 |
|---|---|
| report_id, placeholder | HW-01 보고서 식별자. 합성 입력의 ready는 화면 예제이며 설치·실행 승인에 사용할 수 없다. |
| memory_pool_id, available_bytes | 선택 실행기의 같은 pool에서 얻은 가용 bytes. CPU/GPU 공유 pool은 한 번만 센다. 관측 실패·범위 불일치는 null이며 0은 실제 측정값이다. 여러 pool/장치 선택은 후속 범위다. |
| reserved_bytes, min_context_tokens | 시스템에 남겨둘 bytes와 사용자 최소 입력 길이(tokens). 필수다. |
| candidate_ids, catalog_revision | 해당 카탈로그 revision에서 비교할 모델·설정 조합 ID. backend 이름·버전과 model revision을 함께 조회한다. |
| dataset_revision | 학습 시 필요한 고정 revision. 누락 시 추가 질문한다. 추론에는 생략 또는 null. |

먼저 접근 가능한 활성 모델, license·고정 revision, runner/OS/backend 지원, REC-01 증거, 최소 문맥 길이를 검사한다. pool에서 예약량을 빼고 GPU는 장치 할당 한도와의 최솟값을 예산으로 사용한다. 추정량이 예산 이하여야 한다. 등호는 허용한다. 조건부 지원은 조건 충족 근거를 확보하기 전 선택하지 않는다. 미실측 실행 상태는 NOT_TESTED로 보존한다.

| 상황 | 응답 |
|---|---|
| 필수 관측값이나 학습 데이터 누락 | needs_information과 누락 필드·한국어 질문 |
| 입력이 유효하지만 모든 후보가 제약 위반 | no_candidates와 제외 이유 |
| 음수 용량 등 형식 오류 | invalid_request와 필드·메시지. 요청을 고쳐 다시 제출 |
| 적격 후보 존재 | ready, 선택 설정·근거·신뢰도와 같은 기준으로 정렬한 대안 |

목표별 첫 정렬 키는 memory에서 예상 bytes 오름차순, context에서 지원 문맥 내림차순, quality에서 카탈로그 품질 순위, speed에서 같은 조건으로 비교한 처리량 내림차순이다. 속도 실측이 누락된 비교군은 전체에 같은 정책 순위를 적용하고 reasons에 추정임을 표시한다. 품질·속도 순위의 작은 번호가 우선이다. 동률이면 설치할 항목 수, 예상 bytes, candidate_id 문자열 오름차순으로 결정한다. 동일 보고서·후보·카탈로그·알고리즘 revision을 재현 입력으로 사용한다.

FE는 selected와 alternatives의 모델·runner·설정·근거를 표시한다. BE Configuration에는 config_version을 schema_version으로, context_tokens를 context_length로 전달한다. support와 execution_validation은 별도 상태다. 모든 예제의 revision·용량은 합성값이다. HW-01·REC-01 정합성과 frontend/hardware/backend 독립 리뷰 후 버전을 올리고 고정 예제를 발행한다.

## HW-01 단일 장치 연결 (v0.2 초안)

report_id에서 runtime_id를 찾고 해당 runtime.device_ids에 device_id가 있는지 확인한다. 대상 장치의 memory_pool_ids에서 선택한 pool의 available_bytes를 사용한다. GPU는 같은 장치의 addressable_memory_limit_bytes.value를 읽는다. CPU는 예약어 cpu를 사용하고 이 GPU 전용 필드는 null이다. 장치·런타임·pool 연결이나 필수 관측값을 확인할 수 없으면 needs_information이다. GPU 한도 null은 무제한을 뜻하지 않는다. 공유 pool 16 GiB, 예약 1 GiB, GPU 한도 4 GiB이면 예산은 4 GiB이고 8 GiB 후보는 제외한다.

placeholder의 selected와 모든 alternatives는 NOT_TESTED여야 한다. 실제 PASSED는 같은 보고서·runtime·device에서 작업별 execution의 model_revision, configuration_id와 증거 참조·관측 시각이 해당 설정에 대응할 때만 전달한다. device_access 성공은 모델 실행 성공의 근거로 사용할 수 없다.

학습 설정은 `Configuration.training={dataset_revision,lora_rank,num_layers,iters,max_seq_length}`로 손실 없이 전달하고 배치 크기는 `Configuration.batch_size`로 보존한다. 모두 동의 plan digest에 포함된다. Apple MLX 학습은 해당 플랫폼·런타임·정밀도의 학습 실측 옵션만 사용하며, LoRA는 양자화 8bit base, QLoRA는 4bit base이다. 추론 tok/s·추정 메모리·추측 디코딩을 학습 근거로 전용하지 않는다. CUDA/CPU 학습은 실측이 없으면 `training_not_measured`로 제외하며 불가능하다고 단정하지 않는다. context priority는 기존 REC 계약에만 있고 BE에는 매핑하지 않는다.

## Python 모듈 연결

REC의 공개 import는 from rec07_contract import Request, Response이다. backend의 contract 모듈과 함께 사용할 때 별칭이나 import 경로 우선순위 조정이 필요하지 않다. 회귀 테스트는 CI에 고정한 BE-01 1452c2c의 실제 contract.py/models.py를 이용해 단독 대조군과 두 import 순서·두 경로 순서를 독립 interpreter에서 검증한다.

## runner 열거형 확장: metal-native (2026-11-14)

`Choice.runner`(및 REC-08 `Option.runner`, REC-06 `rec07_runner`)에 `metal-native`를 추가했다. macOS arm64용 고정 llama.cpp 릴리스 빌드가 Metal 장치에 모든 layer를 올려 GGUF 추론을 실행하는 runner다. MLX-LM 경로인 `mlx-native`와 구별한다. 기존 값의 의미는 바뀌지 않는 추가 변경이므로 `contract_version`은 `rec-07-v0.2-draft`를 유지한다. 소비자는 모르는 runner 값을 거부해야 한다. runner와 런타임 backend 대응은 `cpu-native`=cpu, `metal-native`=metal(llama.cpp), `mlx-native`=metal(MLX), `cuda-worker`=cuda이며 ROCm·Vulkan에는 아직 runner가 없다.
