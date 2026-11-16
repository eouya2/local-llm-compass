# 데모 진행 절차 (11/17)

목표: **장비마다 하드웨어를 자동으로 감지하고, 그 장비에서 가장 빠른 실행 방식(GPU 우선, 없으면 CPU)과 메모리에 맞는 모델을 추천해 실제로 실행**하는 것을 보여 준다.

## 시연 장비와 실측 기대값

전제: 최종 통합 브랜치(`integration/final-delivery`)의 스택이다(MLX 런타임, llama.cpp 추측 디코딩, 대화 모드, 한 명령 설치, LoRA/QLoRA 학습과 어댑터 다운로드, Spark GB10 CUDA 학습 실측 반영).

| 장비 | 감지 | 추천 1순위 (quality) | 실측 (HW-05, `docs/evidence/hw05/MODEL_MATRIX.ko.md`) |
| --- | --- | --- | --- |
| Apple M5 Max (서버 겸용) | Apple GPU, shared memory | **MLX** · Qwen3-14B + draft 0.6B | MLX+draft 14B 76.8 tok/s (llama.cpp Metal 53.0), MLX 0.6B 458 tok/s |
| DGX Spark (GB10) | NVIDIA, shared memory, native_host | **CUDA** · Qwen3-14B + draft 0.6B | CUDA+draft 14B 33.1 tok/s (draft 없이 26.3), 0.6B 296 tok/s |
| WSL2 노트북 (Ryzen + AMD 780M) | GPU는 WSL에서 미지원 → CPU, RAM 약 9 GiB | CPU · Qwen3-4B | CPU 4B 22 tok/s |

- 엔진은 같은 장비에서 측정한 속도로 정했다. Apple은 MLX가 모든 크기에서 llama.cpp Metal보다 15–46% 빠르다.
- draft(추측 디코딩)는 측정상 빨라진 8B·14B에만 붙는다.
- 코드처럼 예측하기 쉬운 출력에서는 효과가 더 크다. Spark 14B는 52.5 tok/s, M5 Metal 8B는 136 tok/s였다.
- **순위도 실측으로 정한다.** quality 우선은 우리 장비에서 각 모델 파일로 Global-MMLU 한국어·영어 400문항을 풀린 정답률 순이다(14B MLX 0.693, 14B GGUF 0.685, 4B GGUF 0.625, 0.6B GGUF 0.418). speed 우선은 같은 장비에서 잰 생성 tok/s 순이다. 근거가 없는 장비(외장 NVIDIA)만 기존 크기 순서를 쓴다.
- 문맥 16k·32k 후보도 나온다. M5는 실측이고, 다른 장비는 KV 크기로 외삽한 값이라 신뢰도가 `low`다.

모델 다운로드가 가장 오래 걸린다(14B MLX 8.3 GB와 draft 0.6 GB, 14B GGUF 9 GB). **리허설 때 각 장비에서 한 번씩 실행해 agent 캐시를 채워 둔다.** 대용량 다운로드의 시간 제한은 파일 크기에 비례해 늘어난다(최소 512 KiB/s 기준). 이미 시작한 작업은 동의 만료(30분) 뒤에도 끊기지 않는다.

## 1. 서버 (M5)

```bash
cp .env.example .env        # 세 값 생성(.env.example 안내), WEB_PORT=18080 권장(Spark 8080 사용 중)
docker compose up -d --build --wait
```

- api가 시작할 때 데모 모델 5종을 등록한다(`SEED_DEMO_MODELS=1`).
- 추천 입력은 `config/rec08-cpu-inputs.demo.json`을 쓴다(HW-05 실측에서 생성).
- 브라우저 주소: `http://127.0.0.1:18080`

## 2. 각 장비에서 agent 설치(한 명령)

웹의 **"이 PC 연결"**에서 PC를 등록하고 설치 범위에 동의하면 OS별 명령(또는 `.command`/`.sh` 파일)과 10분짜리 일회용 설치 코드가 나온다. 명령을 터미널에 붙여 넣고, 숨김 입력창에 코드를 입력한다. 독립 Python·agent를 사용자 폴더에 설치하고 사용자 서비스(macOS launchd, Linux `systemd --user`)로 실행한다. 수동 pip 설치·관리자 권한은 필요 없다. 화면이 연결을 자동으로 확인한다.

- **원격 장비(Spark, WSL2)**: 서버 포트가 loopback 전용이므로 먼저 원격 장비 쪽 같은 포트로 reverse tunnel을 연 뒤, 원격 장비 터미널에서 같은 명령을 실행한다.

```bash
# M5에서 (원격 장비의 127.0.0.1:18080 → M5의 웹)
ssh -N -o ExitOnForwardFailure=yes -R 127.0.0.1:18080:127.0.0.1:18080 <spark|wsl>
```

- 연결 중 heartbeat가 자격 증명을 갱신하고, 서버·네트워크가 잠시 끊겨도 서비스가 스스로 다시 연결한다.
- 에이전트를 설치하기 전이라면 **에이전트 없이 사양 입력으로 미리보기**로 OS·RAM만 입력해 실행 불가 미리보기 추천을 보여 줄 수 있다.
- GPU 감지에는 Fastfetch가 필요 없다(nvidia-smi, DRM, system_profiler).

## 3. 웹에서 시연

진단 → 사용 목적·작업(inference) → 우선순위 **quality** → 추천 → 계획 확인 → 동의 → 작업 실행 순서로 진행한다.

화면에서 짚을 부분:
- 추천 후보마다 **GPU · MLX / Metal / CUDA** 또는 **CPU** 배지가 있고, GPU 후보가 먼저 나온다. draft가 붙은 후보에는 추측 디코딩 행이 보인다.
- 계획에 런타임 패키지(MLX는 Python wheel 포함), 모델, draft 모델이 나뉘어 나오고 합계 다운로드 크기가 표시된다.
- 예상 메모리가 장비의 가용 메모리 안에 들어간다.
- 결과 화면에 **생성 tok/s**가 나온다. llama.cpp GPU 작업은 **GPU offload N/N layers**도 나오고, draft 작업은 `speculative=draft:…`와 draft 수락률이 로그에 남는다.
- 추천 후보 중 이 PC에서 이미 실행해 본 조합(같은 모델·실행 엔진·문맥 길이)에는 **"이 PC 실측 N tok/s"**가 붙는다. 리허설에서 한 번 실행해 두면 데모 때 바로 보인다. 추천 순서에는 영향을 주지 않는다.

비교용으로 같은 장비에서 CPU 후보를 골라 실행하면 속도 차이를 보여 줄 수 있다.

### LoRA/QLoRA 학습

작업 유형에서 **LoRA 학습** 또는 **QLoRA 학습**을 고르면 추천 화면에 학습 데이터셋(`compass-ko-sample-v1`, CC0)이 나온다. 추천은 그 장비에서 실측된 학습 설정만 후보로 낸다.
- M5: MLX 0.6B LoRA(8bit)·1.7B/4B/8B QLoRA(4bit). 0.6B LoRA는 1분 안팎에 끝난다.
- Spark(GB10): PyTorch CUDA 0.6B LoRA(bf16)·QLoRA(NF4). **첫 학습은 GPU 커널 JIT 컴파일 때문에 10분 이상 걸린다**(GB10용 커널이 PyTorch 빌드에 없음). 리허설에서 한 번 실행하면 이후 작업은 캐시를 재사용한다.
- 결과 화면에서 학습 전후 키워드 적중률·검증 손실, 같은 프롬프트의 전후 답변, 메모리·시간을 보여 준다. 이 평가는 학습 사실 암기 확인이며 일반 성능 향상이 아니다.
- **작업 이력**에서 어댑터 파일(`adapters.safetensors`, `adapter_config.json`)을 내려받고 SHA-256을 확인할 수 있다. 증적 번들(v2)에는 재현 정보가 들어 있다.

### 대화 모드

작업 실행 화면의 **실행 방식**에서 **대화 모드**를 고르면 모델을 한 번 올려 둔 채 여러 번 주고받을 수 있다.
- **첫 메시지**, **답변당 최대 생성 토큰**, **대화 대기 시간(분, 1–60, 기본 10)**을 정하고 **대화 시작**을 누른다.
- 첫 답변은 런타임·모델 준비(첫 실행이면 다운로드) 뒤에 나온다. 그 뒤로는 모델이 메모리에 남아 있어 바로 답한다.
- 답변마다 **생성 tok/s**가 표시되고, 위쪽에 답변 수와 평균 생성 속도가 나온다.
- 답변을 기다리는 동안에는 다음 메시지를 보낼 수 없다. Enter로 보내고 Shift+Enter로 줄을 바꾼다.
- **대화 종료**를 누르거나 대기 시간 동안 새 메시지가 없으면 에이전트가 모델을 내리고 작업이 끝난다.

### (선택) Hugging Face에서 모델 찾기

기본 시연은 실측한 큐레이션 카탈로그만 쓴다. 시간이 남으면 카탈로그 밖의 모델을 찾아 비교·추천하는 흐름을 덧붙인다. 이 PC에서 모델을 돌려 비교하지 않는다.

전제: 모델 탐색 API(`/api/v1/model-discovery`)와 추정기(`config/rec08-cpu-inputs.demo.json`의 `estimators`)가 들어간 스택이고, api 컨테이너가 huggingface.co에 접속할 수 있다. 접속하지 못하면 화면에 "Hugging Face에 연결하지 못했습니다"가 나오고 카탈로그는 바뀌지 않는다.

1. 추천 결과 화면 아래의 **Hugging Face에서 모델 찾기 (선택)**을 펼친다.
2. **형식**은 이 PC의 런타임으로 정해진다. Apple Silicon은 GGUF와 MLX를, 그 밖의 장비는 GGUF만 고를 수 있다. **검색어**는 비워 두거나 `gemma`처럼 입력하고 **검색**을 누른다. 저장소마다 파일 정보를 읽어 15–60초, 느린 회선에서는 2분 가까이 걸린다. 시연 전에 같은 검색을 한 번 해 보고, 데모에서는 검색어를 좁혀 쓴다.
3. 결과 표에서 저장소·파일, 라이선스, 파라미터 수, 양자화·비트, 파일 크기와 **예상 메모리·예상 속도·예상 품질(정답률)**을 비교한다. 예상값은 이 PC의 진단 결과와 문맥 길이 기준의 추정치다. 허용 게시자·라이선스·구조 조건에 맞지 않는 저장소도 표에 남고, **제외 사유**(예: 접근 승인이 필요한 모델, MoE 구조라 추정하지 않음)가 함께 나온다.
4. 추가할 모델을 체크하고 **카탈로그에 추가 (N)**을 누른다. 추가가 끝나면 추천을 다시 계산한다.
5. 새 추천의 각 후보에 **메모리 / 속도 / 품질** 배지가 붙는다. **실측**은 우리 장비에서 그 모델 파일을 측정한 값이고, **추정**은 파라미터 수와 양자화로 계산한 값이다. 실측값과 추정값은 같은 기준으로 함께 순위를 매긴다.

- 추가한 모델은 카탈로그에 `origin: discovered`로 남는다. 시연 뒤 지우려면 `POST /api/v1/models/{model_id}/revisions/{revision}/deactivate`로 비활성화한다.
- 추가한 모델을 실행하면 첫 실행에서 Hugging Face로부터 내려받는다. 리허설에서 쓸 모델을 미리 한 번 실행해 둔다.
- 검색 결과는 24시간 동안 유지된다. 그 뒤에 추가하려면 다시 검색한다.

## 4. 대체 경로 (웹 문제 시)

```bash
WEB_PORT=18080 python3 tools/demo_flow.py register --name <장비> --secret-file <파일>
WEB_PORT=18080 python3 tools/demo_flow.py run --host-id <host> --priority quality --yes
# 대화 모드: 첫 메시지 뒤 --message 순서대로 주고받고 세션을 끝낸다(--message 없이 실행하면 터미널에서 입력)
WEB_PORT=18080 python3 tools/demo_flow.py run --host-id <host> --priority quality --yes --chat \
  --prompt "한국의 수도는 어디야?" --message "그곳에서 가 볼 만한 곳 하나만 추천해줘."
```

진단부터 추천, 계획, 동의, 작업, 결과(tok/s, offload)까지 같은 단계를 터미널에 출력한다.

## 알려진 한계
- **Windows 네이티브 실행기 없음:** WSL2에서 실행한다. WSL2의 AMD/Intel GPU는 사용하지 않는다(REC-06).
- **NVIDIA 외장 GPU(x86_64·WSL2) 학습:** 장비가 없어 실측하지 않았다(`NOT_TESTED`). 추천도 그 조합의 학습 후보를 내지 않는다. 외장 GPU 추론 메모리 근거는 RTX 4080 실측 범위로만 쓴다.
- **Spark 학습 메모리 근거:** GB10 실측(PyTorch 할당 예약 + 프로세스 RSS, 통합 메모리)이며 같은 GB10·드라이버·메모리 총량에서만 재사용한다.
- **작은 모델의 품질:** 0.6B 같은 작은 모델은 답변 품질이 낮다(정답률 0.42). 시연에는 quality 우선 결과(14B/4B)를 쓴다.
- **품질 점수의 해상도:** 표본 400문항이라 4B와 8B, 8B와 14B는 95% 신뢰구간이 겹친다. 한국어 정답률은 모든 모델에서 영어보다 5.5–14점 낮다.
