# REC-01 지원 행렬 초안 v0.1

규칙 기반 선택 함수와 고정 fixture, 실제 adapter 인계 조건은 [REC-08.md](REC-08.md)를 참고한다.
REC-08 전체 회귀를 포함하려면 `python -m pytest tests -q`로 실행한다.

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

PR #71의 `rec02_memory`, #84의 `rec03_lora_memory`, #86의 `rec04_qlora_memory`를 패키지에 포함한다. 소스의 `schemas/rec0{2,3,4}-*.json`과 fixtures는 각 입력·결과 계약 및 합성 검증 예제다. 실제 배포 모듈은 Pydantic 입력 모델과 `estimate`를 제공한다.

`calculator_trace.evaluate_option`은 현재 REC-08 후보의 모델·런타임·설정·관측·데이터셋을 입력으로 변환하여 실제 `trace.calculators`에 요청과 결과, 원본 PR commit, 기존 메모리 예산을 기록한다. 이 결과는 진단용이며 후보 선택·실측 예산·실행 허가를 바꾸지 않는다. 없는 tensor layout·allocation profile·KV cache dtype은 추측하지 않는다. MLX 8bit LoRA가 일반 REC-03 적용 범위 밖인 경우도 실측된 기존 후보를 부정하지 않고 별도로 표시한다.

실제 CUDA 학습 측정이 없으면 여전히 `training_not_measured`이며 계산 결과만으로 실행 후보를 만들지 않는다. 계산기 fixture·단위 테스트·설치된 wheel smoke는 실장비 학습·VRAM 실측 증거가 아니다.
