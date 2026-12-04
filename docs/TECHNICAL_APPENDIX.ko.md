# Local LLM Compass 기술 부록: 추천, 디코딩 최적화, 어댑터 학습

이 부록은 세 가지 질문에 답한다. **이 PC에서 어떤 모델을 권하는가? 초안 모델을 붙이면 답이 실제로 빨라지는가? 학습된 어댑터가 남고 다시 쓰이는가?** 구현 기준은 [`8b56beb`][snapshot]이다. 수치는 해당 커밋에 보관된 원래 실험에서 가져왔다. 각 표는 **실기기 측정**, **기록 재생**, **미측정 모델의 추정** 중 무엇을 보여 주는지 구분한다.

## A. 모델 추천: ‘좋은 모델’보다 ‘요청한 조건으로 구동할 후보’를 먼저 고른다

1. **입력.** 최신 장비 진단에서 OS·아키텍처·GPU·드라이버·가용 메모리를 읽고, 사용자에게 작업(추론/학습), 목적(예: 코딩), 최소 문맥, 우선순위(품질·속도·메모리)를 받는다. 후보에는 모델 이름뿐 아니라 **파일 리비전·양자화·엔진·문맥·배치**가 들어간다. [추천 API][rec]
2. **탈락 조건.** 엔진이 파일 형식과 양자화를 지원해야 하고, 요청한 최소 문맥을 만족해야 한다. 예상 필요량이 `가용 메모리 − 예약량`을 넘으면 제외한다. 장치별 접근 한도가 관측되면 그 한도도 적용한다. Apple Silicon·GB10은 공유 메모리를 CPU RAM과 GPU VRAM으로 이중 합산하지 않는다. 전용 GPU는 해당 장치의 VRAM을 본다. [판정 기준][rec]
3. **순위와 근거.** 남은 후보에서만 우선순위를 적용한다. 속도는 같은 조건에서 측정한 생성 tok/s인지, 품질은 같은 평가·비교군인지 구별한다. 없는 벤치마크를 0점으로 채우지 않는다. 메모리도 직접 측정, 다른 문맥으로의 외삽, 다른 장비 값 차용, 모델 크기 기반 추정을 구분한다. [순위·근거 규칙][rec]

**실제 응답 한 건.** M5 Max에서 ‘코딩’을 선택했을 때 Qwen2.5-Coder-14B-Instruct 4bit가 MLX·8,192토큰 설정으로 반환됐다. 추천 응답은 필요 메모리 약 **11.5 GiB**, 가용 예산 약 **65.4 GiB**, 신뢰도 `low`, 실행 검증 `NOT_TESTED`를 동시에 기록했다. **추천됨은 설치·실행에 성공했다는 뜻이 아니다.** [후보와 판단 이유가 담긴 응답 JSON][live]

**추천 판단을 어떻게 검증했나?** 기존 실기기 기록의 필요량을 기준으로 메모리 예산을 바꿔 추천 허용/거절을 재생했다. ‘오허용’은 실측 필요량이 주어진 예산보다 큰데 허용한 경우, ‘오거절’은 들어갈 수 있는데 거절한 경우다. 아래의 판정 횟수는 **실행 횟수나 사용자 수가 아니다**. [재생 방법·혼동행렬 원본][accuracy]

| 근거 경로 | 설정 수 | 예산별 판정 수 | 오허용 | 오거절 |
|---|---:|---:|---:|---:|
| 추론 · 같은 조건 실측 | 116 | 1,508 | 0 | 518 |
| 추론 · 한 문맥을 제외하고 외삽 | 106 | 1,378 | 0 | 461 |
| 추론 · 한 모델을 제외하고 추정 | 106 | 1,378 | 0 | 461 |
| 추론 · 다른 장비군의 측정값 차용 | 42 | 546 | 2 | 170 |
| 학습 · 같은 조건 실측 | 6 | 78 | 0 | 31 |

다른 장비군 값을 차용한 Qwen3-0.6B·문맥 2,048의 CPU 설정 두 건에서는 예산을 작게 잡았다. 반대로 여유분 때문에 실행 가능한 설정도 거절한다. 따라서 이 결과를 ‘추천 정확도 100%’, ‘메모리 부족 없음’ 또는 **새로 추가한 학습 후보들의 검증률**로 해석할 수 없다. [오허용된 설정 ID][accuracy]

## B. Draft 모델: 가속되는지 재고, 느려지면 끈다

작은 **초안 모델(draft model)**이 다음 토큰을 몇 개 미리 제안하고, 원래 응답할 **대상 모델(target model)**이 이를 검증한다. Compass가 바꾸는 것은 대상 모델의 가중치가 아니라 **초안 사용 여부와 한 번에 제안하는 토큰 수**다. MLX는 토크나이저 파일 해시가 같은지, GGUF는 검증된 대상–초안 파일 조합인지 확인한다. 두 모델이 함께 메모리에 들어가야 비교할 수 있다. [모델 쌍·메모리 검사][rec]

**Compass의 선택 방식.** 설정마다 용도별 질문 한 개로 예열하고, 다음 세 질문에서 답변 생성 속도의 중앙값을 잰다. 기본·초안 설정의 수락률과 속도로 다른 초안 길이가 3% 이상 유리할 것으로 예측하면 그 길이도 **실제로 측정**한다. 예측값을 측정값 대신 채택하지 않는다. 1·2위 차이가 5% 이내면 우열을 단정하기 어렵다고 표시한다. 측정한 설정은 같은 장비·모델·용도에서 엔진별로 다시 쓸 수 있다. [튜닝 구현][tuning] · [저장 설정을 다시 적용한 기록][m5t]

**실기기 대조 실험.** 대상 Qwen3-8B, 초안 Qwen3-0.6B, 문맥 4,096, 답변당 최대 128토큰. 설정별로 같은 질문·샘플링(temperature 0.7, top-p 0.8, top-k 20, seed 1)을 사용했다. 단위는 **생성 토큰/초**다. 변화율은 각 행의 *동일 엔진·동일 용도·초안 없음* 대비이며, 다운로드·로딩·첫 토큰 대기시간의 단축률이 아니다. [Mac 최종 측정][m5t] · [Spark 측정][sparkt]

| 장비·엔진 | 질문 | 초안 없음 (tok/s) | 비교한 초안 길이 | 초안 사용 (tok/s) | 변화 |
|---|---|---:|---:|---:|---:|
| M5 Max · MLX | 대화 | 94.92 | 1 | 119.05 | +25.4% |
| M5 Max · MLX | 코딩 | 95.64 | 3 | 140.04 | +46.4% |
| M5 Max · llama.cpp Metal | 대화 | 93.16 | 4 | 88.74 | −4.7% |
| M5 Max · llama.cpp Metal | 코딩 | 93.41 | 4 | 110.01 | +17.8% |
| DGX Spark · llama.cpp CUDA | 대화 | 44.49 | 4 | 59.19 | +33.0% |
| DGX Spark · llama.cpp CUDA | 코딩 | 45.05 | 4 | 73.91 | +64.1% |

**왜 용도별로 재는가?** Spark에서 엔진·두 모델·초안 길이가 모두 같았는데도 초안 수락률은 대화 **319/741(43%)**, 코딩 **353/610(58%)**였다. 반대로 Mac Metal 대화에서는 초안 없는 설정이 가장 빨랐다. 이것이 초안을 항상 켜 두지 않는 이유다. 단, 각각 세 질문의 중앙값이고 수락률은 예열까지 포함한 세션 전체 값이다. Spark는 공유 장비였으며 다른 질문·장비에 같은 이득을 보장하지 않는다. [Spark 세션별 로그][sparkt] · [Mac 반복 측정 및 변동][m5t]

## C. LoRA·QLoRA: 무엇을 학습했고, 무엇으로 확인했는가?

Compass는 기본 모델 전체를 다시 저장하는 대신, 선택한 레이어의 작은 추가 가중치인 **어댑터(adapter)**를 학습·저장한다. **Mac**은 `mlx-lm 0.32.2`를 사용한다. 제품 표기상 LoRA의 기본 가중치는 **MLX 8bit**, QLoRA는 **MLX 4bit**다. **Spark**는 고정된 원본 BF16 가중치를 읽고, PyTorch·PEFT로 LoRA는 **BF16**, QLoRA는 로드할 때 **NF4**로 양자화한다. 따라서 두 장비에서 ‘QLoRA’라는 이름이 같아도 파일과 정밀도가 같지 않다. [Mac 실행기][mlxtrain] · [Spark 실행기][torchtrain]

**실험 설정.** `compass-ko-sample-v1`은 제품 사용 사실 8개를 반복한 데이터다(학습 64행·검증 8행·시험 8행). 아래 설정은 rank 8, 마지막 8개 레이어, 배치 2, 최대 시퀀스 512다. Spark에서는 `q_proj`와 `v_proj`가 어댑터 적용 대상이다. 학습 전후 같은 질문을 같은 greedy 설정으로 평가했다. 시간은 **학습 루프만** 잰 값으로, 설치·다운로드·모델 로딩·평가 시간은 제외한다. [데이터·학습 계약][training] · [Mac 실측][m5train] · [Spark LoRA][sl] / [QLoRA][sq]

| 장비 | 학습 · Qwen3 모델 | 반복 | 학습 루프(초) | 검증 손실 전 → 후 | 키워드 적중 전 → 후 (8문항) |
|---|---|---:|---:|---:|---:|
| M5 Max | LoRA · 0.6B | 240 | 9.12 | 4.871 → 0.036 | 0 → 8 |
| M5 Max | QLoRA · 1.7B | 240 | 11.42 | 5.519 → 0.036 | 0 → 8 |
| M5 Max | QLoRA · 4B | 120 | 11.38 | 5.422 → 0.039 | 1 → 8 |
| M5 Max | QLoRA · 8B | 120 | 14.90 | 5.046 → 0.038 | 2 → 8 |
| DGX Spark | LoRA · 0.6B | 120 | 3.40 | 4.429 → 0.116 | 0 → 8 |
| DGX Spark | QLoRA · 0.6B | 120 | 5.12 | 4.622 → 0.213 | 0 → 8 |

**수치보다 강한 증빙은 산출물이다.** 위 Mac 네 행은 고정 프레임워크를 직접 실행한 기록이다. 별도의 제품 작업에서 Mac 0.6B LoRA·1.7B QLoRA가 진단→추천→동의→학습→결과 저장까지 성공했다. Mac LoRA는 서버에서 다시 내려받은 어댑터의 SHA-256도 대조했다. Spark에서는 0.6B 두 방식 모두 새 기본 모델에 어댑터를 다시 불러와 응답을 검증했고, 별도 서버 배정 작업에서 업로드·다운로드까지 확인했다. **8/8은 학습에서 본 사실의 키워드를 재현했다는 뜻이다. 새로운 질문에서의 일반화나 한국어 능력 향상을 측정한 것은 아니다.** [Mac 제품 작업][m5job] · [Mac 어댑터 다운로드][adapter] · [Spark 제품 작업][sparkjob]

**화면에 보이는 모델 수와 실측 수가 다른 이유.** Mac은 추가로 LoRA 1.7B·4B·8B와 QLoRA 14B, Spark는 두 방식 모두 1.7B·4B·8B를 **추정 후보**로 제공한다. 같은 플랫폼·학습 방식의 실측 중 파일 크기가 가장 가까운 모델을 기준으로 삼는다. Mac은 기준 학습 예산을 파일 크기에 비례해 늘리고, Spark는 기준 CUDA 예약 메모리 피크와 프로세스 RSS의 합에 BF16 파일 증가분의 두 배를 더한다. 두 경로 모두 여유분을 붙이고 진단 예산을 넘으면 제외한다. **첫 사용자가 전 모델을 벤치마크할 필요가 없고, 반대로 목록에 있다고 이미 실기기 학습에 성공한 것도 아니다.** [추정식과 적용 범위][fit] · [지원 모델 목록][training]

## D. 하드웨어별로 어디까지 검증했는가?

| 환경 | 증빙할 수 있는 범위 | 이 자료로 주장할 수 없는 것 |
|---|---|---|
| Apple M5 Max · macOS arm64 · 128 GiB | CPU·Metal·MLX 추론, MLX/Metal 초안 대조, MLX 학습, 제품 작업·어댑터 다운로드. [추론 매트릭스][matrix] · [브라우저 실사용 경로][journey] | 다른 Apple 칩의 동일 속도, 모든 추천 모델의 학습 성공 |
| NVIDIA DGX Spark GB10 · Linux arm64 | llama.cpp CUDA 추론·초안 대조, PyTorch BF16/NF4 어댑터 학습·재로딩·다운로드. [튜닝][sparkt] · [제품 작업][sparkjob] | 같은 수치가 전용 VRAM 기반 RTX에서도 재현된다는 주장 |
| RTX 4080 SUPER · WSL2 | 기여자가 제출한 llama.cpp CUDA 일반 추론. 모델 6개 × 문맥 2개(2,048/8,192), 각 1회 **12/12 전체 GPU 오프로드 성공**. 원본 해시 보존. [제출 자료·범위][rtx] | 제품 전체 여정, Draft 가속률, 외장 GPU LoRA·QLoRA, 장치 전체 메모리 피크 |
| Ryzen 7 8745HS · WSL2 CPU | x86 CPU 추론 별도 실측. 14B는 가용 RAM 제약으로 제외. [장비·모델별 원표][matrix] | WSL CPU 결과를 GPU 또는 Windows 네이티브 실행 근거로 사용하는 것 |
| AMD GPU · Windows 네이티브 | 이 부록에 해당 조합의 모델 실기기 실행 증적 없음. [검증 현황][status] | 지원 코드나 진단 성공만으로 모델 실행 성공 판정 |

### 배경 원리로 더 읽을 논문

아래 두 편은 초록·서지 기준으로 고른 배경 읽을거리다. **위 성능 수치의 출처는 논문이 아니라 Compass의 작업 기록**이다.

- [Fast Inference from Transformers via Speculative Decoding](https://arxiv.org/abs/2211.17192) — Leviathan·Kalman·Matias. 초안 생성 비용과 대상 모델의 검증 비용을 구별해서 읽고 싶은 경우. 초록 기준 추천도 5.0/5.
- [QLoRA: Efficient Finetuning of Quantized LLMs](https://arxiv.org/abs/2305.14314) — Dettmers 외. 고정된 저비트 기본 가중치와 실제 학습되는 어댑터의 차이를 이해하려는 경우. 초록 기준 추천도 4.8/5.

[snapshot]: https://github.com/eouya2/local-llm-compass/tree/8b56bebdac831d3c289c761c5099d0842391025d
[rec]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/backend/RECOMMENDATIONS.md
[live]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/hw05/LIVE_RECOMMENDATION_M5.json
[accuracy]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/hw05/RECOMMENDATION_ACCURACY.json
[tuning]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/web/src/api/tuning.ts
[m5t]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/hw05/TUNING_V2_M5.json
[sparkt]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/hw05/TUNING_V2_SPARK.json
[mlxtrain]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/agent/src/compass_agent/training_child.py
[torchtrain]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/agent/src/compass_agent/cuda_training_product_child.py
[training]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/backend/TRAINING.ko.md
[m5train]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/hw04/TRAINING_M5_MLX.json
[sl]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/hw04/CUDA_TRAINING_SPARK_PRODUCT_LORA.json
[sq]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/hw04/CUDA_TRAINING_SPARK_PRODUCT_QLORA.json
[m5job]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/hw04/TRAINING_JOB_M5.json
[adapter]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/hw04/ADAPTER_DOWNLOAD_M5.json
[sparkjob]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/hw04/CUDA_TRAINING_SPARK_JOB.json
[fit]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/backend/training_estimates.py
[matrix]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/hw05/MODEL_MATRIX.ko.md
[journey]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/fe05/BROWSER_JOURNEY_M5.json
[rtx]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/docs/evidence/hw05/rtx-cuda-provenance.json
[status]: https://github.com/eouya2/local-llm-compass/blob/8b56bebdac831d3c289c761c5099d0842391025d/README.md#최종-검증-현황
