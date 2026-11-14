# 데모 진행 절차 (11/17)

목표: **장비마다 하드웨어를 자동으로 감지하고, 그 장비에서 가장 빠른 실행 방식(GPU 우선, 없으면 CPU)과 메모리에 맞는 모델을 추천해 실제로 실행**하는 것을 보여 준다.

## 시연 장비와 실측 기대값

| 장비 | 감지 | 추천 1순위 (quality) | 실측 (HW-05, `docs/evidence/hw05`) |
| --- | --- | --- | --- |
| Apple M5 Max (서버 겸용) | Apple GPU, shared memory | Metal · Qwen3-14B | Metal 14B 35.8 tok/s, 0.6B 293 tok/s |
| DGX Spark (GB10) | NVIDIA, shared memory, native_host | CUDA · Qwen3-14B | CUDA 14B 26.3 tok/s, 0.6B 296 tok/s |
| WSL2 노트북 (Ryzen + AMD 780M) | GPU는 WSL에서 미지원 → CPU, RAM 약 9 GiB | CPU · Qwen3-4B | CPU 4B 22 tok/s |

모델 다운로드가 가장 오래 걸린다(14B 9 GB). **리허설 때 각 장비에서 한 번씩 실행해 agent 캐시를 채워 둔다.**

## 1. 서버 (M5)

```bash
cp .env.example .env        # 세 값 생성(.env.example 안내), WEB_PORT=18080 권장(Spark 8080 사용 중)
docker compose up -d --build --wait
```

- api가 시작할 때 데모 모델 6종을 등록한다(`SEED_DEMO_MODELS=1`).
- 추천 입력은 `config/rec08-cpu-inputs.demo.json`을 쓴다(HW-05 실측에서 생성).
- 브라우저 주소: `http://127.0.0.1:18080`

## 2. 각 장비에서 agent 실행

웹의 **"이 PC 연결"**에서 PC를 등록하면 일회용 secret과 명령이 한 번 표시된다.
- 서버와 **같은 장비(M5)**: 표시된 명령을 그대로 실행한다.
- **원격 장비(Spark, WSL2)**: 서버 포트가 loopback 전용이므로 원격 장비 쪽 같은 포트로 reverse tunnel을 연다.

```bash
# M5에서 (원격 장비의 127.0.0.1:18080 → M5의 웹)
ssh -N -o ExitOnForwardFailure=yes -R 127.0.0.1:18080:127.0.0.1:18080 <spark|wsl>
```

```bash
# 원격 장비에서 (임시 폴더, 시스템 변경 없음)
python3 -m venv /tmp/llmc-venv && /tmp/llmc-venv/bin/pip install './agent[plan]'
/tmp/llmc-venv/bin/python -m compass_agent connect --server-url http://127.0.0.1:18080 \
  --allow-insecure-loopback --host-id <host> --runner-id <runner> --heartbeat-interval 5 \
  --enrollment-secret-stdin --job-workspace <빈 개인 폴더>    # secret은 stdin으로
```

- secret은 **10분 안에** 사용해야 한다.
- GPU 감지에는 Fastfetch가 필요 없다(nvidia-smi, DRM, system_profiler).

## 3. 웹에서 시연

진단 → 작업(inference) → 우선순위 **quality** → 추천 → 계획 확인 → 동의 → 작업 실행 순서로 진행한다.

화면에서 짚을 부분:
- 추천 후보마다 **GPU · Metal / CUDA** 또는 **CPU** 배지가 있고, GPU 후보가 먼저 나온다.
- 예상 메모리가 장비의 가용 메모리 안에 들어간다.
- 결과 화면에 **생성 tok/s**와 **GPU offload N/N layers**가 나온다.

비교용으로 같은 장비에서 CPU 후보를 골라 실행하면 속도 차이를 보여 줄 수 있다.

## 4. 대체 경로 (웹 문제 시)

```bash
WEB_PORT=18080 python3 tools/demo_flow.py register --name <장비> --secret-file <파일>
WEB_PORT=18080 python3 tools/demo_flow.py run --host-id <host> --priority quality --yes
```

진단부터 추천, 계획, 동의, 작업, 결과(tok/s, offload)까지 같은 단계를 터미널에 출력한다.

## 알려진 한계
- **Windows 네이티브 실행기 없음:** WSL2에서 실행한다. WSL2의 AMD/Intel GPU는 사용하지 않는다(REC-06).
- **NVIDIA 외장 GPU 메모리 근거:** Spark CUDA 버퍼에서 빌려 와서 신뢰도가 `low`다. RTX 4080 실측은 #62에서 진행한다.
- **작은 모델의 품질:** 0.6B 같은 작은 모델은 답변 품질이 낮다. 시연에는 quality 우선 결과(14B/4B)를 쓴다.
