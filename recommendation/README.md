# REC-01 지원 행렬 초안 v0.1

추론 메모리 계산식, CPU/unified/discrete pool 구분 및 실제 연결 전제는 [REC-02.md](REC-02.md)를 참고한다.
규칙 기반 선택 함수와 고정 fixture, 실제 adapter 인계 조건은 [REC-08.md](REC-08.md)를 참고한다.
REC-02·REC-08 회귀를 포함한 전체 검사는 `python -m pytest tests -q`로 실행한다.

플랫폼별 소스·라이선스·runner 계약 초안과 남은 연동 조건은 [REC-06.md](REC-06.md)를 참고한다.

행 하나는 작업·실행기·OS·가속기·백엔드 버전·정밀도·모델·revision·라이선스 조합이다. Python 계약은 support_matrix.py의 Cell, Evidence, Decision에 정의한다. fixtures/placeholder.json은 세 실행 경로의 합성 입력이다. 추론 근거를 LoRA나 QLoRA에 재사용하지 않는다.

근거에는 같은 행의 적용 버전, 공식 문서 URL 또는 코드·실측 artifact 참조, 수집일과 만료일을 기록한다. 유효기간은 양 끝 날짜를 포함한다. 근거가 충돌하거나 유효한 근거가 없으면 unknown이다. 추정치는 별도 estimates에 가정·단위·만료일과 함께 기록하고 판정에 사용하지 않는다.

supported는 유효 근거가 지원을 나타낼 때, conditional은 추가 조건 확인이 필요할 때, unsupported는 미지원 근거가 있을 때 쓴다. placeholder는 항상 추천 대상에서 제외한다. 모델 revision·라이선스 누락도 추천을 차단한다. 실제 실행 상태는 별개로 보존하며 성공과 실패에는 실행 기록이 필요하다.

recommendation 폴더에서 `python -m unittest discover -s tests -v`로 실행한다. CI는 `python -m pip install -e ".[test]"` 후 같은 테스트를 pytest로 실행한다.

HW-01의 단위·누락값 규칙과 BE-01의 응답 계약을 맞추고 하드웨어·백엔드 리뷰를 받은 뒤 버전을 올리고 예제를 고정한다.

HW-01(43b2fb9)의 같은 runtime에서 `execution[cell.task].status`를 읽는다. inference·lora·qlora는 각각 독립적이다. PASSED와 FAILED에는 해당 작업 키(verification_task)와 실행 기록(run_artifact)이 필요하다. device_access는 장치 접근 검사이므로 작업 실행 결과로 전달할 수 없다. 작업 실행을 확인하지 못하면 NOT_TESTED로 둔다.

계약 확정 때 execution_context·runtime backend·GPU vendor/device_kind·memory pool kind/scope를 행에 연결하는 키를 합의한다. evidence.kind의 대응과 recorded_at/observed_at의 시간대를 일 단위 collected/expires로 변환하는 규칙도 함께 검토한다.

Cell.backend는 BE Configuration.backend의 실행 프레임워크 이름(llama.cpp, mlx, pytorch 등)이며 backend_version은 독립된 버전이다. 같은 버전이라도 backend가 다르면 근거를 공유하지 않는다. HW runtime의 가속 방식(cpu/metal/cuda 등)은 별도 정보다.

계약 테스트는 BE-01 커밋 1452c2c의 Candidate·JobResult 예제와 HW 실행 상태 스키마를 사용한다. 로컬에서는 test extra를 설치하고 해당 Git 객체가 있어야 한다. CI는 같은 revision을 .contracts에 체크아웃한다.

## 통합된 메모리 계산기

PR #71의 `rec02_memory`, #84의 `rec03_lora_memory`, #86의 `rec04_qlora_memory`를 패키지에 포함한다. 소스의 `schemas/rec0{2,3,4}-*.json`과 fixtures는 각 입력·결과 계약 및 합성 검증 예제다. 실제 배포 모듈은 Pydantic 입력 모델과 `estimate`를 제공한다. 각 계산기의 설계·검증 기록은 [REC-02](REC-02.md)·[검증](REC02_VERIFICATION.md), [REC-03](REC-03.md)·[검증](REC03_VERIFICATION.md), [REC-04](REC-04.md)·[검증](REC04_VERIFICATION.md)이며 각 PR 시점의 기록이다(이후 연동 상태는 이 절 기준).

`calculator_trace.evaluate_option`은 현재 REC-08 후보의 모델·런타임·설정·관측·데이터셋을 입력으로 변환하여 실제 `trace.calculators`에 요청과 결과, 원본 PR commit, 기존 메모리 예산과 그 출처(`selection_memory_basis`)를 기록한다. 실측 예산에 대해서는 진단용이며 후보 선택·실측 예산·실행 허가를 바꾸지 않는다. 외삽·차용·추정식 예산에는 `rec08_selector.calculator_policy`가 적용된다: 계산기가 평가한(fits/does_not_fit) 대상 pool 필요량이 선택 예산을 넘으면 `calculator_exceeds_budget`으로 제외하고, option 예산과 ±25%를 넘게 다르면 사유로 밝히며, 평가하지 못한 결과는 숫자를 만들지 않는다(자세한 규칙은 `backend/RECOMMENDATIONS.md`). 없는 tensor layout·allocation profile·KV cache dtype은 추측하지 않는다. MLX 8bit LoRA가 일반 REC-03 적용 범위 밖인 경우도 실측된 기존 후보를 부정하지 않고 별도로 표시한다.

외장 CUDA 학습은 해당 환경의 제품 실측을 요구한다. Spark는 같은 번들·학습 방식의 유효한 제품 실측이 있으면 다른 고정 모델에 [메모리 추정](../backend/TRAINING.ko.md)을 허용한다. 계산기 fixture·단위 테스트·설치된 wheel smoke는 실장비 실행 증거가 아니다.

## 추천 정확도 평가 (REC-05)

`python tools/evaluate_recommendations.py --output docs/evidence/hw05/RECOMMENDATION_ACCURACY.json`은 **커밋된 실측(HW-05 `MODEL_MATRIX_*`, HW-04 `TRAINING_M5_MLX`·`CUDA_TRAINING_SPARK_*`)의 오프라인 재생**이다. 새 장비 실행이 아니다. 정답은 각 실측 실행의 메모리 필요량(생성기와 같은 산정: CPU RSS, 통합 메모리 RSS+장치 버퍼, MLX 피크+전체 문맥 KV, 외장 장치 버퍼+CUDA 문맥, 학습 피크; CUDA 학습은 allocator reserved 피크)이고, 추천의 판단은 `memory_bytes ≤ 예산`이다. 구성마다 예산을 실측 필요량의 0.5~3.0배 12단계와 추천 값 자체(추천이 "맞는다"고 말하는 최소 예산 — 1바이트라도 과소 예약이면 FP)로 바꿔 보며 TP/FP/TN/FN을 센다. FP = 맞는다고 했는데 실측상 넘침(위험), FN = 안 맞는다고 했는데 실측상 맞음(보수적 손실). FP rate = FP/(FP+TN).

평가 경로는 서로 섞지 않는다: `measured`(입력 파일의 실측 option), `extrapolated_leave_context_out`(같은 계열 바로 아래 실측 문맥에서 외삽, 해당 문맥은 보지 않음), `borrowed_cross_class`(다른 장비 계열의 같은 문맥 실측), `fitted_leave_one_model_out`(그 모델을 빼고 다시 맞춘 C8 추정식; 자기 계열 실측이 없는 외장 GPU 키는 정답이 없어 제외), `training_measured`(MLX 학습 option, Spark CUDA 학습 예산 정책 재생). 커밋 시점 결과:

| 경로 | 구성 | TP | FP | TN | FN | FP rate |
| --- | --- | --- | --- | --- | --- | --- |
| measured | 116 | 526 | 0 | 464 | 518 | 0.0 |
| extrapolated (leave-context-out) | 106 | 493 | 0 | 424 | 461 | 0.0 |
| borrowed (cross-class) | 42 | 206 | 2 | 168 | 170 | 0.0118 |
| fitted (leave-one-model-out) | 106 | 493 | 0 | 424 | 461 | 0.0 |
| training measured | 6 | 23 | 0 | 24 | 31 | 0.0 |

차용 경로의 FP 2건은 WSL2 x86 CPU의 qwen3-0-6b·2048 실측을 aarch64(M5) 계열에 빌려 쓴 경우로, 차용 예산이 실측 필요량의 97.5%였다. 현재 입력에서 차용은 그 계열이 해당 모델을 전혀 재지 않았을 때만 쓰이며 `borrowed`로 표시된다. FN이 많은 것은 1.2배 여유와 0.5 GiB 올림으로 인한 의도된 보수성이다. `calculator_vs_measured`는 고정 GGUF tensor 디렉터리가 있는 M5 CPU 실행 20건에 대해 REC-02 계산기 자체 식의 weights+KV 하한을 실측 RSS와 비교한다(평균 절대 오차 33.97%, 하한이 실측을 넘은 경우 없음). allocation profile 실측이 없어 계산기 총량은 만들지 않는다(`calculator_total_bytes: null`).

한계: 장비 계열은 생성기처럼 아키텍처·메모리 모델 단위이므로 `cpu-linux-aarch64`의 정답은 M5(macOS aarch64) CPU 실측이다. MLX 정답의 전체 문맥 KV 항은 분석값이다. 외장 GPU 학습 실측은 없고 Spark 학습은 통합 메모리 장비의 장치 reserved 피크로 정책만 재생한다(호스트 RSS는 행에 따로 기록). 짧은 프롬프트 실행의 피크이므로 긴 실제 대화의 피크를 보증하지 않는다. `backend/tests/test_recommendation_accuracy.py`는 재생 결과가 커밋된 JSON과 같고 measured 계열 경로의 FP가 기록값보다 늘지 않는지 검사한다.
