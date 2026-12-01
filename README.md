# Local LLM Compass

**내 컴퓨터에서 어떤 LLM을 어떤 설정으로 실행·학습할 수 있는지 판단하고, 환경 구성부터 실행 검증까지 돕는 로컬 설치형 서비스**입니다. 하드웨어 진단, 모델·설정 추천, 환경 자동 구성, 실행 이력, 맞춤형 한국어 가이드북을 하나의 흐름으로 제공합니다.

> **개발 방향 초안 v0.2 — 2026-11-06**
> 5명이 병렬 개발을 시작하기 위한 큰 틀입니다. 아래 기능과 플랫폼별 실행 구성은 구현 목표이며 완성된 제품이 아닙니다. M1에서 인터페이스와 지원 조합을 합의하고, 변경 시 관련 Issue와 문서를 함께 수정합니다.

프로젝트의 중심 흐름은 **내 PC 진단 → 목적 선택 → 모델·설정 추천 → 맞춤 가이드와 설치 계획 → 동의 후 환경 구성 → 실제 실행 → 결과·이력 확인**입니다. 아래는 이 흐름을 제품 기능, 시스템 구성, 팀 역할과 개발 순서로 풀어낸 전체 설계입니다.

| 먼저 확인할 내용 | 위치 |
| --- | --- |
| 사용자가 무엇을 할 수 있는가 | 1. 서비스 목적·사용 흐름·핵심 기능 |
| 각 기능이 어떻게 연결되는가 | 2. 전체 구조·데이터 계약 |
| 어떤 장비에서 어디까지 실행하는가 | 3. CPU·Apple Silicon·NVIDIA·Spark·AMD 지원 방향 |
| 프로젝트 자체 알고리즘은 무엇인가 | 4. 모델 추천·최적 설정 |
| 다섯 명이 무엇을 만들고 넘겨주는가 | 5. 역할·Issue·완료 기준 |
| 어떻게 협업·검증·배포하는가 | 6~10. 오픈소스·Git·CI/CD·평가·개발 순서 |

## 1. 무엇을 만드는가

사용자는 모델 이름이나 실행 라이브러리 버전을 먼저 알아야 할 필요 없이, 자신의 장비와 사용 목적을 바탕으로 실행 계획을 선택합니다. 초기 대상은 **단일 사용자가 자기 PC에 설치하여 자기 CPU/GPU를 사용하는 환경**입니다. 브라우저 화면과 함께 로컬 agent를 설치하며, 브라우저만으로 호스트 GPU·드라이버를 모두 감지하거나 설치하지 않습니다.

| 단계 | 사용자가 하는 일 | 서비스가 제공할 결과 |
| --- | --- | --- |
| 내 PC 연결·준비 | 검증된 agent 설치·실행 안내를 따라 준비 상태와 연결 확인 | 필수 진단 도구·선택 probe의 구분, 버전·오류·재연결 안내. 미연결을 미설치로 단정하지 않음 |
| 환경 진단 | 로컬 agent 연결 후 진단 실행 | OS·CPU·RAM·GPU·VRAM·드라이버·런타임 정보, 감지 실패 이유 |
| 목적 선택 | 추론 / LoRA / QLoRA와 속도·메모리·문맥 길이 우선순위 선택 | 작업별 지원 여부와 필요한 조건 |
| 모델·설정 선택 | 추천과 대안을 비교 | 모델 revision, 백엔드, 양자화, context, batch, 학습 설정, 메모리 추정과 선택 근거 |
| 환경 구성 | 설치 항목·다운로드 크기·필요 권한을 확인하고 동의 | 격리된 실행 환경, 버전 고정, 설치 상태와 실패 시 복구 안내 |
| 실행 검증 | 소형 모델로 짧은 추론 또는 학습 실행 | 실제 성공·실패, 실행 로그, 소요 시간·메모리 측정값, 학습 adapter |
| 가이드·이력 확인 | 환경에 맞는 안내와 이전 결과 조회 | 한국어 설치·실행·오류 해결 가이드, 재실행 가능한 설정과 검증 기록 |

첫 범위는 소형 모델과 단일 장비 검증입니다. 학습 입력은 형식·출처·라이선스·revision·checksum을 기록한 작은 예제 데이터셋을 선택하는 방식입니다. `jsonl-text-v1`의 `text` 행과 `jsonl-chat-v1`의 `messages` 대화 행을 구분하며, 제공 샘플은 후자입니다. 임의 데이터 업로드·자동 정제, 다중 GPU 분산 학습, 전체 파라미터 학습, 원격 GPU 대여, 다중 사용자 공개 서비스는 후속 확장으로 둡니다.

### 핵심 기능과 첫 버전의 완성 모습

| 기능 | 첫 버전에서 만들 것 | 다른 기능과의 연결 |
| --- | --- | --- |
| 환경 진단 | 호스트 agent 연결, 하드웨어·런타임 감지, 누락/실패 안내 | 진단 결과를 API에 저장하고 추천 입력으로 사용 |
| 모델 카탈로그 | 선별한 소형 모델의 사양·형식·라이선스·revision 관리 | 추천이 같은 버전의 후보를 비교하고 실행기가 정확한 모델을 다운로드 |
| 추천·설정 선택 | 추론/LoRA/QLoRA 판정, 모델+설정 조합, 근거·대안 | 선택 결과로 가이드와 설치 계획을 생성하고 실행 요청에 전달 |
| 한국어 가이드북 | 환경·목적별 설치, 설정 설명, 실행, 오류 해결 콘텐츠 | 실제 선택한 OS/backend/model/config에 맞는 안내와 검증 여부 표시 |
| 환경 자동 구성 | 설치 계획·동의, 격리 환경, 다운로드·버전 확인, 설치 결과 | 완료한 환경을 실행기에 전달하고 실패 시 해당 가이드로 연결 |
| 실행·검증 | 필수 CPU 추론, 확보한 GPU의 추론/짧은 학습, 취소·시간 초과 | 작업 상태·로그·결과를 UI에 보여주고 DB/볼륨에 보존 |
| 이력·재현 | 진단 시점·추천 근거·실행 설정·성공/실패·산출물 조회 | 이전 실행을 참고하되 재실행 전 현재 가용 메모리와 환경을 다시 점검 |

예를 들어 사용자가 ‘메모리를 적게 쓰는 로컬 추론’을 선택하면, 진단된 장비와 현재 가용 메모리로 후보를 걸러 모델·양자화·context를 추천합니다. 사용자는 추천 이유와 한국어 가이드를 보고 설치에 동의합니다. agent가 환경을 구성하고 짧은 추론을 실행하면, 화면에 결과와 실제 사용 자원이 나타나고 이력이 저장됩니다. 학습을 선택한 경우에는 데이터 형식·짧은 학습 설정을 확인하는 단계가 추가되며, 결과는 학습 adapter와 재로딩 검증 기록으로 남깁니다. 첫 학습 검증에는 작은 예제 데이터를 사용합니다.

**첫 전체 시연의 완료 기준**은 깨끗한 로컬 환경에서 설치 → 진단 → 추천 → 가이드 → 동의 → CPU 소형 모델 실행 → 이력 조회가 이어지고, 컨테이너를 재생성해도 저장 결과가 유지되는 것입니다. 지원하기로 확정한 GPU 경로는 이와 별도로 실제 추론·학습 증거를 추가합니다.

## 2. 전체 구조와 데이터 흐름

```mermaid
flowchart LR
    Browser[사용자 브라우저] --> Web[web 컨테이너]
    Web -->|내부 API 요청| API[Python api 컨테이너]
    API --> DB[(PostgreSQL 컨테이너)]
    DB --> DBVolume[(postgres_data 볼륨)]
    API --> Artifacts[(run_artifacts 볼륨)]
    API --> Recommend[모델·설정 추천 모듈]
    Agent[호스트 agent] -->|인증된 작업 조회·결과 업로드| API
    Agent --> Probes[Fastfetch·플랫폼별 감지 도구]
    Probes --> Report[HW-01 규격으로 정규화]
    Report -->|진단 정보·출처·누락 이유| API
    Agent -->|동의 후 환경 구성·실행기 선택| Runners[플랫폼별 실행 adapter]
    Runners --> CPU[CPU llama.cpp]
    Runners --> Apple[Apple Silicon MLX-LM]
    Runners --> Nvidia[NVIDIA CUDA worker]
    Runners --> Spark[NVIDIA Spark ARM64 공유 메모리]
    Runners --> AMD[AMD ROCm/HIP/Vulkan 조건부 경로]
    Nvidia -->|인증된 작업 조회·결과 업로드| API
```

- **기본 컨테이너 3종:** 웹 화면을 제공하는 `web`, API·작업 관리를 맡는 `api`, 데이터를 저장하는 `db`. 추천 코드는 우선 API에서 사용하는 독립 모듈로 둡니다.
- **통신:** 브라우저의 `/api` 요청을 web이 내부 api로 전달하고, api가 내부 db에 접근합니다. DB 포트는 호스트에 공개하지 않으며 초기 웹/API 접근 범위는 로컬 PC입니다.
- **저장:** DB는 `postgres_data` 볼륨에 보존합니다. 로그·결과 파일용 볼륨은 API가 파일 저장을 구현할 때 추가합니다. CPU·MLX의 모델 캐시/실행 파일은 호스트의 환경별 디렉터리, 컨테이너 실행기의 파일은 별도 볼륨에 둡니다. 완료 결과는 공통 API에 등록하며 볼륨을 유지한 컨테이너 재생성 후에도 저장 결과가 남는지 검증합니다.
- **작업 전달:** agent 또는 worker가 인증된 API를 통해 자기 실행 대상 작업만 가져옵니다. 작업 ID·실행 주체·상태 전이를 관리하여 중복 실행을 막고, 취소·시간 초과·실패 결과를 기록합니다.
- **실행 경계:** 하드웨어 agent는 호스트 진단·환경 준비와 CPU/Apple 네이티브 실행을 담당합니다. 일반 NVIDIA dGPU는 GPU worker를 기본으로 하며 Spark ARM64와 AMD는 OS·driver·backend 조합을 확인한 조건부 adapter/worker 경로로 다룹니다. API의 임의 문자열을 shell 명령으로 실행하지 않고 허용된 작업·백엔드·인자를 검증합니다.
- **실행기 연결:** 호스트 agent가 동의받은 계획에 따라 네이티브 프로세스 또는 worker를 시작·중지합니다. backend는 등록된 장비·실행기에 한정된 인증과 작업 배정을 담당하고 infrastructure는 패키지·Compose·설정 전달을 제공합니다. 등록·인증·취소·연결 끊김 처리는 M1 계약에서 확정합니다.

[compose.yml](compose.yml)은 web·api·db를 실제로 build·기동합니다(아래 실행 방법). [HW-01 계약](docs/HARDWARE_CONTRACT.ko.md)은 #35로 develop에 병합됐고, [HW-02 감지기](agent/README.ko.md)는 #37에서 Fastfetch와 선택형 메모리/GPU/runtime 보강을 제공합니다. 가용 RAM은 M5 Max·[DGX Spark·WSL2](docs/evidence/hw02/REMOTE.ko.md), Metal 공유 pool은 M5 Max에서 실측했습니다. Spark NVML은 driver 조회 성공과 메모리 API `NotSupported` 처리를, WSL은 AMD SMI 부재 시 unknown 처리를 확인했습니다. GPU 메모리 조회 성공·모델 실행·등록/인증/lifecycle·전체 사용자 흐름 통합 완료를 뜻하지 않습니다.

### Compose로 web·api·db 실행하기

Docker Compose v2와 Python 3가 있는 PC에서 저장소 루트 기준:

```sh
cp .env.example .env
# .env의 DB_PASSWORD, LOCAL_OWNER_TOKEN, CATALOG_DATA_KEY를 각 주석의 python3 명령으로 생성한 값으로 바꿉니다.
docker compose up --build --wait
```

브라우저에서 <http://localhost:8080> 을 엽니다. 종료는 `docker compose down`, DB까지 지우려면 `docker compose down --volumes`입니다.

- **공개 포트:** `web`만 `127.0.0.1:8080`에 공개합니다(8080이 이미 쓰이면 `.env`의 `WEB_PORT`로 변경, 브라우저·agent도 같은 포트 사용). `api`(8000)와 `db`(5432)는 컨테이너 내부 네트워크에만 있습니다. api는 시작할 때 `alembic upgrade head`를 적용합니다.
- **경로:** web(nginx)이 `/api/`와 `/health`, `/health/ready`를 경로 그대로 api에 전달하고 나머지는 SPA로 응답합니다. 웹은 상대 경로 `/api/v1`으로 실제 API를 호출하며, agent는 `http://127.0.0.1:8080`을 서버 주소로 사용합니다.
- **owner 토큰(D1):** `Authorization` 헤더가 없는 `/api/` 요청에만 nginx가 `Bearer $LOCAL_OWNER_TOKEN`을 붙이고 백엔드가 검증합니다. agent의 runner 자격 증명은 그대로 통과합니다. 토큰은 응답·접근 로그에 남기지 않습니다. 같은 PC의 다른 프로세스도 이 포트에 헤더 없이 요청하면 owner로 전달되는 로컬 단일 사용자 구조입니다.
- **브라우저 보호:** Host가 `localhost`·`127.0.0.1`·`[::1]`과 `WEB_PORT`(기본 8080)의 조합이 아니면 421(DNS rebinding 차단), `/api/` 요청의 `Origin`이 이 세 출처가 아니거나 `Sec-Fetch-Site`가 `cross-site`·`same-site`이면 403입니다. 다른 localhost 포트의 페이지도 same-site이므로 함께 거부합니다. `WEB_PORT`가 1–65535의 숫자가 아니면 web 컨테이너가 시작을 거부합니다.
- **선택 설정:** `RUNNER_LIFECYCLE_POLICY`를 생략하면 [runner 등록 문서](backend/RUNNER_LIFECYCLE.md)의 로컬 검증값을 사용합니다. `CATALOG_DATA_KEY`는 key version `local-v1`의 Fernet 키로 쓰입니다.
- **검증:** 기동 후 `python3 -m pip install -r tests/integration/requirements.txt && python3 -m pytest tests/integration`으로 smoke test를 실행합니다. `bash tests/integration/check_persistence.sh`는 DB에 표식 행을 넣고 모든 컨테이너를 다시 만든 뒤(`down`, 볼륨 유지) 행이 남아 있는지와 api가 다시 준비되는지 확인합니다.

### 터미널 화면(TUI)으로 한 번에 시작하기

저장소 루트에서 이 PC의 서버와 터미널 앱을 한 번에 시작합니다.

```sh
./start.sh
```

촬영용으로 `./start.sh --demo`를 실행하면 이 PC를 진단한 뒤 결과 화면에서 멈춥니다. 여기서 `사용`, `구동 확인`, 지원되는 학습을 바로 선택할 수 있습니다. `메인 메뉴로`는 모델 선택 없이 시작 메뉴를 엽니다. 옵션 없는 시작은 처음부터 메인 메뉴를 엽니다.
진행 중인 대화가 있으면 진단 요청을 쌓지 않고 `대화 이어가기`를 보여 줍니다. 대화 화면에서 `Esc`로 종료하면 이어서 진단하고, `뒤로`를 선택하면 기존 작업을 계속 실행합니다.

Docker와 Compose가 필요합니다. 첫 실행에는 OpenSSL로 `.env`가 없을 때만 로컬 키를 생성하고, 서버가 준비되지 않은 경우에만 Compose를 올립니다. 이미 준비된 서버와 설치된 에이전트는 재사용합니다.

- **설치·연결:** 웹 설치와 같은 고정 CPython·wheel로 에이전트를 설치합니다. 설치 코드는 이 PC의 로컬 서버에서 앱이 직접 받습니다(웹 화면과 같은 로컬 단일 사용자 권한). 코드를 복사하거나 입력하지 않습니다.
- **기본 설정으로 대화:** 메인 메뉴의 첫 항목입니다. 용도·정렬 선택이나 속도 측정 없이 모델을 고르고 실행 계획에 동의합니다. 저장된 용도별 튜닝을 쓰려면 `모델 사용 시작` → `사용`에서 해당 용도를 선택하세요.
- **모델 카드로 실행:** 공개 Hugging Face 주소를 입력하면 카드에 나온 엔진과 **이 PC에서 실행할 수 있는 구성**을 구분합니다. Apple Silicon은 Metal·MLX, 일반 NVIDIA PC는 x86-64 Linux·WSL2의 CUDA 경로를 사용합니다. 카드에 포크나 옵션이 있어도 명령을 그대로 실행하지 않습니다. 파일·양자화가 다르면 대안이라고 표시합니다. 같은 조건의 두 구성을 차례로 측정한 뒤 원하는 쪽을 기억하고, 지정된 전용 파일만 별도 동의로 정리할 수 있습니다.
- **RTX + WSL2에서 처음 비교하기:** Windows 쪽 NVIDIA 드라이버와 WSL2의 `nvidia-smi`로 GPU를 확인한 뒤 **WSL 터미널**에서 `./start.sh`를 실행하고 하드웨어를 재진단합니다. `모델 카드로 실행`에 `Qwen/Qwen3-0.6B`를 입력하세요. 가용 VRAM과 드라이버가 맞으면 GGUF를 쓰는 **llama.cpp CUDA**, 원본 가중치를 쓰는 **로컬 vLLM**을 각각 선택할 수 있습니다. vLLM에는 GPU를 사용할 수 있는 로컬 Docker가 추가로 필요합니다. 설치 계획의 모델 revision·엔진 버전·다운로드 크기를 먼저 확인하세요. vLLM은 Compass가 고정한 공식 이미지를 재사용하거나 동의 후 받으며, 드라이버나 시스템 Python은 바꾸지 않습니다.
  - 관리형 vLLM의 대상은 지원 목록에 있는 **Qwen 공식 dense Qwen3 BF16/FP16 스냅샷**입니다. 임의의 safetensors 파일·포크나 기존 `pip install vllm` 환경을 실행하지 않습니다. 첫 실행 시 공식 이미지의 압축 레이어만 약 10.7 GiB이며 모델과 압축 해제를 위한 공간이 더 필요합니다. WSL에서 GPU는 보이지만 Docker 컨테이너에 GPU를 연결하지 못하는 경우에도 에이전트의 llama.cpp CUDA 경로는 별도로 사용할 수 있습니다.
  - 비교 후 **vLLM을 선택하지 않아도 공유 Docker 이미지는 지우지 않습니다.** 삭제를 확인하면 이번 시험에서 새로 받은 Compass 전용 모델 파일만 정리합니다. WSL2의 Docker Desktop 가상 디스크 여유 공간은 Compass에서 확인할 수 없으므로, 새 이미지를 받을 때는 Desktop에서 먼저 확인하세요.
- **검증 범위:** 두 파일의 형식이나 정밀도가 다르면 수치는 *전체 실행 구성*의 차이이지 엔진 자체의 속도 차이가 아닙니다. 일반 RTX에서의 기존 [4080 SUPER 기여자 측정](docs/evidence/hw05/rtx-cuda-provenance.json)은 llama.cpp의 로컬 추론만 다룹니다. 새 vLLM의 GPU 로딩이나 RTX의 속도 향상을 증명하지 않으며, M5 Max·Spark의 수치를 RTX 예상치로 쓰지 않습니다.
- **새 모델 사용:** `모델 사용 시작` → `사용` → 용도·정렬 기준 → 모델·설정 → 첫 메시지 → 계획·동의. 먼저 서버에 등록된 모델을 보여 줍니다. `Ctrl+F`로 이름·양자화·런타임·문맥을 필터링하고, `F3`으로 모델·양자화별 대표 설정과 전체 설정을 전환합니다. 공개 Hugging Face 후보를 더 확인하려면 `F2`를 누릅니다. 캐시나 이력이 있어도 모델을 미리 선택하지 않습니다.
- **캐시된 모델 찾기:** 후보 행의 `캐시`는 이 PC에 같은 모델 ID·revision의 파일이 있다는 뜻입니다. `Ctrl+F`에 `캐시`와 모델명을 함께 입력하면 목록을 좁힐 수 있습니다. 새로 탐색해 선택해도 같은 모델 파일은 실행 시 검증해서 재사용합니다. 런타임이나 초안 모델 캐시는 별도입니다.
- **구동 확인:** 용도·정렬 기준·첫 메시지 없이 가벼운 설정을 모델별로 하나씩 보여 줍니다. 실시간 검색 없이 기존 카탈로그에서 모델을 직접 골라 동의하면 기본 질문에 한 번 응답하고 모델을 내립니다.
- **자동 튜닝:** 모델과 용도(대화·문서 작업·코딩·추론·수학)를 고르면 같은 모델을 이 PC의 엔진별(Apple은 MLX와 llama.cpp Metal)로, 초안 모델을 붙인 설정과 뺀 설정으로 실제 대화처럼 실행해 생성 속도를 잽니다. 설정마다 모델을 한 번 올려 준비 질문 1개(측정하지 않음)에 답한 뒤 그 용도의 질문 3개에 답변당 최대 128토큰으로 답하게 하고, 세 답변 속도의 중앙값과 최소–최대를 보여 줍니다. 초안 모델의 효과는 질문 종류와 장비에 따라 크게 달라서 용도별로 따로 잽니다(Qwen3-8B 실측: M5 Max의 MLX는 대화 질문에서 초안 1토큰이 추천 기본보다 25%, 코딩 질문에서 3토큰이 46% 빨랐고, llama.cpp Metal은 대화 질문에서 초안 없이, 코딩 질문에서 4토큰이 가장 빨랐습니다. DGX Spark의 llama.cpp CUDA는 두 용도 모두 초안 4토큰이 가장 빨랐습니다(+33%, +64%). `docs/evidence/hw05/MODEL_MATRIX.ko.md`). 초안을 붙인 설정은 수락률(수락된 초안 토큰 / 제안한 초안 토큰)도 재고, 여기서 토큰당 수락 확률을 역산한 뒤 속도 변화로 초안 비용을 구해 Leviathan 외(2023, https://arxiv.org/abs/2211.17192)의 정리 3.8로 초안 토큰 수 1~8개의 속도를 예측합니다. 지금 값보다 3% 이상 빠를 것으로 예측되는 개수가 있으면 엔진마다 그 설정을 한 번 더 재고, 결과에 예측과 실측을 함께 표시합니다. 그렇게 두 개수를 잰 엔진은 정리 3.8에 없는 단계당 고정 비용까지 두 측정으로 다시 맞춘 값을 보여 줍니다. 측정할 설정과 받을 파일 전체를 먼저 보여 주고 동의한 뒤에만 시작하며, `Esc`로 멈추면 끝난 측정만 비교합니다. 1·2위 차이가 5% 이내면 우열을 단정하지 않습니다. 측정 세션은 이력에 `자동 튜닝`으로 표시됩니다. CPU 스레드 수는 아직 비교하지 않습니다.
- **튜닝 결과 기억:** 엔진별로 가장 빨랐던 설정(초안 사용 여부와 초안 토큰 수)을 용도별로 이 PC의 `tuning.json`(에이전트 폴더, 소유자 전용)에 저장합니다. 이후 `사용`에서 같은 용도로 같은 모델 파일·런타임을 고르면 목록에 `튜닝` 표시가 붙고, 계획 화면에 적용한 설정과 측정 속도·측정 문맥을 보여 준 뒤 그 설정으로 시작합니다. 다른 용도로 잰 기록과 이전 형식(용도 없이 잰 기록)은 쓰지 않습니다. CPU·메모리 크기·GPU가 달라지면 기록을 쓰지 않으며, 기억한 초안이 지금 메모리 예산에 맞지 않으면 추천 기본 설정으로 진행하고 그 사실을 알립니다. 문맥 길이가 달라도 같은 기록을 쓰므로 계획 화면의 `문맥 N에서 측정` 표시를 확인하세요. 웹 화면은 같은 규칙의 결과를 이 브라우저에 PC·모델·용도별로 기억하며, 장비 구성 변경은 확인하지 않습니다.
- **진행 상태:** 작업이 실행되는 동안 에이전트가 올리는 진행 줄을 그대로 보여 줍니다. 런타임·모델·초안 모델별로 받은 용량과 전체 용량, 받아 둔 파일 확인, 모델 적재, 학습 시작, 어댑터 업로드 단계가 구분됩니다. 학습은 전체 스텝 수만 표시하며 스텝별 진행률은 표시하지 않습니다. 진행 줄은 약 3초에 한 번 올라옵니다.
- **화면과 조작:** 메뉴·모델 선택·설치 확인은 위쪽, 진단과 실행 내역은 아래쪽입니다. ↑↓·Enter로 선택하고, 내용이 길면 `Tab`으로 상세 영역에 옮겨 스크롤합니다. 설치 확인에서는 실행 항목이 미리 선택되지 않습니다. 첫 메시지를 고치거나 다른 모델을 골라도 입력은 유지됩니다.
- **채팅 화면:** 첫 입력이 비어 있을 때 `F4`를 누르면 선택한 용도에 맞는 예시가 들어옵니다. 수정할 수 있고, 입력 중인 내용은 덮어쓰지 않습니다. 첫 메시지와 후속 메시지 모두 여러 줄 붙여넣기가 되며, `Ctrl+J`는 줄바꿈입니다. 계획과 채팅 상단에서 문맥 길이와 답변 토큰 상한을 확인할 수 있습니다. `Esc`는 대화를 끝내고, `Ctrl+Q`는 TUI만 닫습니다.
- **파일 첨부:** 메시지 입력 중 `F5`를 누르고 경로를 입력하면(터미널에 파일을 끌어다 놓아도 됩니다) UTF-8 텍스트 파일의 내용을 메시지에 붙여 넣습니다. 보내기 전에 고칠 수 있습니다. 메시지 한도(첫 메시지 4,096자, 이후 8,000자)를 넘는 부분은 넣지 않고 잘린 분량을 알려 줍니다. 1 MiB를 넘거나 텍스트가 아닌 파일은 첨부하지 않습니다.
- **이력에서 다시 사용:** `내 모델·이력`은 진행 중인 작업부터, 그다음 최신순으로 표시합니다. 대화를 이어가거나, 이전 메시지만 읽거나, 같은 모델로 새 대화를 열 수 있습니다. 새 대화 입력창은 빈칸이며 모델 revision·양자화는 그대로 유지합니다. 이전 설정을 사용할 수 없으면 같은 모델의 지원 설정을 다시 선택합니다. 캐시가 있어도 새 계획과 동의는 필요합니다.
- **학습 선택:** 최근 진단에서 지원되는 LoRA·QLoRA만 표시합니다. `학습 데이터셋 선택`에서 등록된 활성 학습 revision을 고르고, 서버가 해당 데이터의 실측 설정을 확인한 뒤 추천합니다. 기본 제공 데이터는 [한국어 예제 `compass-ko-sample-v1`](datasets/compass-ko-sample-v1) 하나입니다. 대화 이력을 학습에 넣지는 않습니다.
- **내 데이터로 학습(Apple MLX):** `학습 데이터셋 선택 → 내 데이터 파일 올리기`에서 대화 형식 JSONL(한 줄에 `{"messages":[{"role":"user",…},{"role":"assistant",…}]}` 하나, 8줄 이상, 최대 900 KiB) 경로를 입력합니다. 서버가 형식을 확인하고 마지막 10%(최소 2줄, 최대 64줄)를 검증용으로 떼어 학습에 쓰지 않습니다. 파일은 이 서버의 비공개 볼륨에만 저장하며 다른 사용자에게 보이지 않습니다. 추천되는 설정은 같은 모델을 예제 데이터로 잰 것(스텝 수·랭크·배치 고정)을 빌린 것이라, 메모리·시간은 이 파일로 잰 값이 아니고 화면에 그렇게 표시합니다. 평가는 키워드 채점 없이 검증 질문(최대 8개)의 학습 전후 답변을 나란히 보여 주며, 이 질문과 답변은 결과로 서버에 저장됩니다. NVIDIA(CUDA) 학습은 실측한 예제 데이터만 지원합니다.
- **학습 전후 비교:** 작업이 끝났을 때 `다음 → 학습 전후 비교`를 선택하거나 `내 모델·이력`의 완료된 학습에서 다시 엽니다. 같은 질문에 대한 기본 모델과 어댑터 적용 후 답변을 나란히 확인합니다. `학습 루프` 시간은 준비·전후 평가·저장 시간을 포함하지 않습니다. 예제 키워드 적중은 일반화 성능 평가가 아닙니다.
- **학습한 어댑터로 대화(Apple MLX):** 학습이 끝난 화면이나 `내 모델·이력`의 완료된 학습에서 `이 어댑터로 대화`를 고릅니다. 어댑터를 학습한 모델과 같은 revision·양자화의 MLX 후보에만 붙이며, 맞는 후보가 없으면 다른 모델로 바꾸지 않고 멈춥니다. 새 계획과 동의 뒤, 에이전트가 서버에 보관된 어댑터 파일 두 개를 내려받아 SHA-256을 확인하고 모델에 붙여 대화를 엽니다. 초안 모델은 함께 쓰지 않습니다. 이력의 `같은 어댑터로 새 대화`로 다시 열 수 있습니다.
- **한국어 가이드북:** 터미널 메뉴의 `한국어 가이드북`, 대화 중 `F1`, 또는 웹의 `한국어 가이드북`에서 읽습니다. `캐시`, `첫 글자`, `GPU_UNAVAILABLE`처럼 지금 궁금한 말을 검색하세요. 첫 대화를 직접 여는 순서, 같은 모델 카드의 두 실행 구성을 비교하는 법, 회의 메모 한 건으로 요약 답변의 날짜·담당자·누락을 확인하는 연습이 들어 있습니다. 터미널에서는 오프라인으로 읽고 `Esc`로 작성 중이던 대화에 돌아갑니다. 읽는 것만으로 설치나 측정이 시작되지 않습니다.
- **캐시 관리:** 목록에서 모델·런타임 용량을 먼저 확인하고, 삭제 직전에 전체 이름·버전·용량을 다시 봅니다. 다운로드·구동·대화·학습 중에는 삭제가 잠겨 있습니다. 설정·에이전트 환경·이력·학습 어댑터는 유지됩니다. 표시 용량은 파일 크기의 합계이며 다른 곳에서 같은 파일을 참조하면 디스크가 즉시 반환되지 않을 수 있습니다.
- **에이전트 연동 범위:** 현재 에이전트는 진단·다운로드·모델 구동·지원 학습을 관리합니다. 모델이 PC의 파일을 직접 읽거나 고치고 셸 명령을 실행하는 도구 루프는 없습니다. 파일 내용은 사용자가 `F5`로 붙여 넣은 것만 모델에 전달됩니다.
- **추천 비교:** 목록에서 모델명·런타임·양자화와 용도별 설정을 비교합니다. 추론 후보의 전체 이름·파일 크기·비교 근거는 상세에서, 학습 후보의 반복 수와 학습 레이어는 학습 상세에서 확인합니다. 긴 내용은 Tab으로 초점을 옮겨 스크롤합니다.
- **검색·근거 해석:** `F2`로 실시간 검색을 했을 때는 완료/부분 완료/사용 불가 상태와 서버 메시지를 표시합니다(검색하지 않은 기본 목록에는 표시하지 않습니다). 제외 사유는 사유별 개수로, 메모리 예산을 넘어 빠진 큰 모델은 한 줄로 묶어 보여 줍니다. 일부 검색 실패를 전체 검색 성공으로 숨기지 않습니다. 후보 상세는 메모리·속도의 실측/추정, 실행 검증 상태, 목적 점수의 출처·벤치마크·비교 조건·원문 링크를 구분합니다. 메타데이터상 호환성은 실행 성공이나 실측 성능 보장이 아니며 다른 평가 조건의 점수는 직접 비교할 수 없습니다. 짧은 문맥 후보는 긴 대화·문서의 제약과 서버의 선택 근거를 함께 확인한 뒤 선택하세요.
- **품질 순서의 한계:** 숫자 점수는 같은 출처·평가군·벤치마크 범위 안에서만 비교합니다. 비교할 수 없는 후보 사이의 모델 규모·양자화·16K 문맥 선호는 참고용 휴리스틱이며 전역 최고 품질의 증거가 아닙니다. 목적 점수가 없는 후보도 실행 가능 후보로 남습니다. 리더보드·모델 카드 보고값은 원본/base 모델 평가일 수 있고 현재 선택한 양자화 파일·revision의 실측 성능과 구분해야 합니다.
- **진단 유효 시간:** 최신 진단(10분 이내)이 유효하면 앱을 다시 열거나 모델을 찾아도 재사용합니다. 장비나 가용 메모리가 달라졌다면 `하드웨어 재진단`으로 화면의 진단 결과와 지원 안내만 교체할 수 있습니다. 진단 대기 화면에서 `Esc`는 현재 진단 요청만 취소합니다. GPU 모델과 가용 메모리는 표시하지만 드라이버 버전은 표시하지 않습니다.
- **다시 열기:** `./start.sh` 또는 `~/.local/share/llm-compass/llm-compass`를 실행합니다. 에이전트가 이미 실행 중이면 재설치하지 않고 TUI만 엽니다. 서버가 오래 꺼져 있어 에이전트가 종료된 상태라면 `./start.sh`가 같은 PC 등록으로 다시 연결합니다.
- **업데이트:** 로컬 에이전트 소스를 바꿨다면 API 이미지를 다시 빌드한 뒤 에이전트를 멈추고(macOS `launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/org.llm-compass.agent.*.plist`, Linux `systemctl --user stop 'org.llm-compass.agent.*'`) `./start.sh`로 엽니다. 저장된 PC 등록은 유지됩니다.
- **연결 오류:** 상태 조회가 실패하면 진행 표시를 종료하고 메뉴로 돌아옵니다. 실제 작업이 중단됐다는 뜻은 아니며 작업 이력에서 서버 상태를 확인합니다.
- **다른 PC(Spark·WSL 등):** 서버 포트를 SSH로 그 PC의 같은 포트에 연결한 뒤(`ssh -R 127.0.0.1:8080:127.0.0.1:8080 <host>`) 그 PC에서 `curl -fsSL http://127.0.0.1:8080/agent/app.sh | sh`를 실행합니다. 서버는 자기 포트의 `Host`만 받으므로 원격에서도 같은 포트 번호를 써야 합니다.

**사용성 실기기 검증(Apple M5 Max).** `qwen3-0-6b-mlx` 8bit, 문맥 8,192로 연속 대화·TUI 종료 후 같은 대화 복귀·F1 열람 중 입력 보존을 확인했습니다. 종료된 작업 `job_8fdedecc9667473d8bdeae2a6a725cb8`에서 새 작업 `job_f31291c7ae3042a1baa3815f06989d1f`를 만들 때 모델 설정은 같고 계획·동의는 새로 발급됐으며, 캐시 payload 48개의 inode·크기·수정 시각이 그대로였습니다. 두 대화는 Esc로 정상 종료해 서버 상태는 `cancelled`이며, 단발 실행 검증의 `PASSED`나 모델 품질 벤치마크를 의미하지 않습니다.

같은 격리 설치에서 모델 실행 중 캐시 삭제 잠금, 삭제 확인의 취소, 종료 후 모델 캐시 619.3 MiB만 선택 삭제를 실제 TUI로 확인했습니다. 런타임 캐시와 서버 이력은 남았고 등록 정보·venv 설정·설치 표식의 checksum은 바뀌지 않았습니다. 웹 독립 가이드북은 Linux Chromium에서 확인했으며, 이 검증을 NVIDIA·AMD 실행이나 파일/셸 도구 연동의 증거로 사용하지 않습니다.

**Spark·WSL2 추가 검증(2026-11-18 KST).** 두 장비에서 격리 설치 후 독립 가이드북, 학습 선택 차단/허용, 연속 대화, 이력에서 실행 중 작업 복귀와 종료된 모델 재실행, 캐시 잠금·삭제를 확인했습니다.

| 장비 | 실제 대화 런타임 | 기존 작업 → 같은 모델로 새 작업 | 캐시 선택 삭제 |
| --- | --- | --- | --- |
| DGX Spark GB10 | `qwen3-0-6b` Q8_0, llama.cpp b12110 CUDA0, 문맥 8,192, 29/29 layers offload 확인 | `job_21988de3cd574b23878c582749907e0a` → `job_4fc406385df345ca82aa77b66f993cbe` | 모델 767.5 MiB 제거, 런타임 2개와 이력·설치 정보 보존 |
| WSL2 Ryzen 7 8745HS | `qwen3-0-6b` Q8_0, llama.cpp b12110 CPU, 문맥 8,192. AMD GPU 가속 미검증 | `job_df6d45a042364c18b8c5e7cc935c87e7` → `job_cf2598365896476298e77c72be5feded` | 모델 767.5 MiB 제거, 런타임과 이력·설치 정보 보존 |

**모델 선택·진단 재사용 수정본.** Mac과 Spark 실제 TUI에서 선택하지 않은 Enter로 후보 목록을 벗어나지 않는 것을 확인했습니다. Spark는 기존 Qwen3 캐시와 대화 이력이 있는 상태에서 새 검색으로 Qwen2.5를 선택해 새 계획을 확인했고, 동의하지 않아 작업이나 캐시 변경이 없었습니다. Mac은 TUI 재시작 후 동일한 유효 진단을 재사용했고 수동 재진단에서만 새 보고서를 만들었습니다. Spark도 최신 결과를 재사용하다가 추천 도중 10분 유효 기간을 넘겼을 때 다시 진단했습니다. 위 WSL2 행은 선택·진단 재사용 수정 전의 실측이며, 최신 번들 재확인은 SSH 보안키 인증에 실패해 수행하지 못했습니다. 학습 항목의 표시를 확인했으며 이 검증에서 실제 학습을 새로 실행하지는 않았습니다.

### 지금 실행할 수 있는 하드웨어 진단

웹의 **이 PC 연결**에서 host를 만든 뒤 10분 일회용 코드를 발급하고, 해당 OS의 명령을 복사하거나 `.command`/`.sh`를 다운로드해 실행합니다. 코드는 셸 명령이 아니라 터미널의 숨김 입력창에 입력합니다. 설치기는 고정 SHA-256의 독립 CPython·venv·서버 제공 agent wheel과 고정 의존성을 사용자 디렉터리에 설치하고 진단/작업용 사용자 서비스를 시작합니다. 수동 패키지 설치는 필요하지 않습니다.

브라우저는 직접 셸을 실행할 수 없습니다. macOS 파일은 실행 권한/Gatekeeper 승인이 필요할 수 있고 Windows는 WSL 안에서 실행합니다. macOS/Linux glibc arm64·x86_64만 지원하며 curl·tar·인터넷이 필요합니다. 연결 중에는 heartbeat가 자격 증명을 갱신하며(기본 유효기간 1시간), 일시적인 네트워크·서버 장애에는 서비스가 재등록 없이 지수 백오프로 다시 연결합니다. 만료·폐기된 자격 증명은 자동으로 복구하지 않으므로 새 코드를 발급해 다시 실행합니다. macOS는 launchd, Linux/WSL은 `systemd --user`가 있으면 사용자 서비스로, 없으면 로그인 세션 한정 백그라운드 프로세스로 실행합니다. 실행 중인 agent를 덮어쓰지 않고, 이미 종료된 프로세스의 기록만 정리합니다. 설치 API·경로·정확한 제한은 [runner 설치 설명](backend/RUNNER_LIFECYCLE.md#한-명령-설치-c14)을 따릅니다.

에이전트를 아직 설치하지 않았다면 연결 화면의 **에이전트 없이 사양 입력으로 미리보기**에서 OS·아키텍처·RAM을 직접 입력해 실행 불가 미리보기 추천을 볼 수 있습니다. 입력값은 사용자 보고값으로 저장되며 설치·실행·동의 단계로 이어지지 않습니다.

### 진단 전 준비와 agent 연결

**웹 UI + 네이티브 로컬 agent**를 제공합니다. 설치기에 독립 Python과 psutil을 포함하며 Fastfetch가 없으면 진단의 해당 항목은 unknown으로 남습니다. CUDA·ROCm·PyTorch나 드라이버를 진단 선행 설치로 요구하지 않습니다. macOS agent는 호스트에서 실행하고 Compose의 web/api/db 구조는 유지합니다.

이 브랜치의 `llm-compass-agent doctor`는 설치된 Fastfetch·psutil의 준비 상태를 로컬 JSON으로 반환합니다. `connect`는 고정 BE 계약의 일회용 enrollment와 인증 heartbeat를 수행하는 foreground 클라이언트입니다. 상태는 [로컬 온보딩 스키마](contracts/agent-onboarding.schema.json)로 분리하며 HW-01 보고서나 서버의 host 상태로 덮어쓰지 않습니다.

등록·heartbeat·일회용 코드 소비는 실제 DB 기반 인증 경로입니다. 브라우저는 host의 서버 연결 상태를 확인합니다. 준비 완료/heartbeat 성공은 GPU 접근·모델 실행 성공이나 설치 동의를 뜻하지 않습니다. agent의 진단 업로드와 동의받은 leased 작업 실행도 각각 별도 검증합니다. [agent 안내](agent/README.ko.md)와 [runner lifecycle](backend/RUNNER_LIFECYCLE.md)을 참고하세요.

### 설치하지 않고 계획 생성하기

HW-03은 [로컬 설치 계획 CLI](agent/README.ko.md#hw-03-로컬-설치-계획)를 제공합니다. HW-01 보고서·REC-07 원 요청/응답·고정 카탈로그와 전체 artifact/layout metadata를 받아 CPU·Apple·NVIDIA의 설치 단계, 파일 checksum, 권한, 디스크 추정, rollback을 계산하고 전체 검토 범위를 hash에 묶습니다. 생성 과정에서 다운로드·설치·모델 실행은 하지 않습니다. 원본 관측/binding이나 필수 metadata가 부족하면 이유를 반환하며 임의 값으로 채우지 않습니다.

`preflight`는 이미 확보한 artifact의 실제 SHA-256·크기, archive/model layout·wheel metadata/의존성·OCI platform을 읽기 전용으로 검사하고 로컬 workspace의 디스크 여유를 확인합니다. 검토한 plan digest와 연결하며, 입력·파일·원본 관측이 부족하면 부분 성공을 전체 준비 완료로 승격하지 않습니다. 다운로드·추출·설치·바이너리 실행은 하지 않습니다. `verified`도 로컬 파일 검사 결과일 뿐 해당 GPU에서의 실행 성공이나 서버 동의가 아닙니다.

**로컬 계획 완성 ≠ 서버 동의·실행 승인.** 독립 HW-03 CLI의 preview/hash는 제품 서버의 동의를 대신하지 않습니다. 제품 실행은 등록된 모델·런타임·데이터셋의 고정 artifact를 포함한 서버 계획, 사용자 동의와 유효한 작업 lease를 별도로 검증합니다. 독립 CLI의 입력 형식·재검증·한계는 위 안내를 따릅니다.

### 개발용 CPU 실행기 검증

HW-04의 첫 경로로 [명시적 로컬 CPU 실행기](agent/README.ko.md#hw-04-개발용-cpu-실행기)를 제공합니다. 검토한 요청 digest와 실제 로컬 artifact checksum을 다시 확인하고, 새 작업 디렉터리에 llama.cpp와 GGUF를 분리 배치한 뒤 제한된 CPU 추론을 수행합니다. M5 Max에서 실제 텍스트 생성·취소·종료·wheel 재실행·정리를 확인했습니다. [정제 검증 기록](docs/evidence/hw04/M5_MAX.json)을 참고하세요.

공개 단일 모델은 별도 [`fetch-model` 명령](agent/README.ko.md#승인된-공개-모델-다운로드캐시)으로 취득할 수 있습니다. 전체 개발 요청 승인, 고정 revision·checksum·실제 크기 검증, 모델별 캐시, 중단 파일 정리와 제한된 재시도를 제공합니다. M5에서 실제 다운로드 → 캐시 재사용 → CPU 실행 → 작업 정리를 확인했습니다. [취득 검증 기록](docs/evidence/hw04/MODEL_CACHE_M5.json). 현재 공개 단일 GGUF·artifact당 최대 48 GiB 범위이며, 받기 전에 캐시 volume에 `크기 + max(1 GiB, 10%)` 여유 공간이 있는지 확인합니다([크기 상한과 디스크 여유 공간](agent/README.ko.md#크기-상한과-디스크-여유-공간)). 개발 CLI의 runtime 자동 다운로드와 gated 접근은 제외합니다.

**개발용 실행 승인과 제품 서버 동의는 별개입니다.** 이 절의 개발 CLI는 단일 GGUF·CPU 실행 검증용입니다. 제품 agent에는 별도의 leased llama.cpp/MLX 추론·MLX 학습 경로가 있으며, 아래 범위를 따릅니다. 고정 소형 샘플의 성공을 모든 장비·모델의 지원 완료로 표시하지 않습니다.

### 현재 모델 실행·학습 경로

- **엔진·추천:** 같은 하드웨어에서 측정한 속도·메모리와 품질 근거를 사용합니다. Apple Silicon은 MLX를 먼저 비교하며 GGUF/Metal로 무조건 고정하지 않습니다. 목적별 Hugging Face 실시간 검색·고정 revision 등록, 측정/추정/미확인 수치의 구분과 `HF_TOKEN` 설정은 [추천 API](backend/RECOMMENDATIONS.md)·[설정 안내](config/README.ko.md)를 따릅니다.
- **LoRA/QLoRA:** 측정된 M5 Max·MLX 조합에서 작은 CC0 예제 데이터셋(`jsonl-chat-v1`)을 선택해 실제 `mlx_lm` 학습을 실행합니다. 데이터셋 revision·파일 SHA-256, rank/layer/batch/sequence/iteration 설정을 고정하고 검증 손실·메모리·시간·학습 전후 응답을 결과에 보존합니다. 학습된 어댑터 파일은 lease가 유효할 때 서버에 SHA-256 검증 업로드되어 작업 이력에서 내려받을 수 있습니다([어댑터 저장](backend/ARTIFACTS.md)). 실행 방법과 지원 제외 이유는 [학습 안내](backend/TRAINING.ko.md), 프레임워크 재측정은 [4종 M5 학습 기록](docs/evidence/hw04/TRAINING_M5_MLX.json), 설치기→진단→동의→실제 작업→결과 API 검증은 [제품 LoRA·QLoRA 기록](docs/evidence/hw04/TRAINING_JOB_M5.json)에 있습니다. 예제 평가는 훈련 사실 암기 검사이며 일반화 성능이 아닙니다.
- **지원 판정:** 추론 성공이나 VRAM 여유만으로 학습을 허용하지 않습니다. 일치하는 학습 측정·런타임·데이터셋 근거가 없는 CPU/CUDA/AMD 조합은 이유와 함께 제외합니다. 드라이버 설치·시스템 패키지 변경은 수행하지 않습니다.
- **대화:** 실행 가능한 context와 응답용 여유를 함께 계산합니다. 공개 생성 설정은 출처와 함께 적용하고, 없으면 명시한 fallback을 사용합니다. [제품 채팅 기록](docs/evidence/hw05/CHAT_JOB_M5.json)은 Qwen3 14B MLX에서 문맥 16,384·응답 한도 1,024로 실제 한국어 두 턴과 프로젝트 이름 기억을 확인한 결과입니다. 전체 문맥 부하나 언어 품질 벤치마크는 아닙니다. 낮은 context에는 경고하며, 생성 설정을 ‘최적값’으로 보증하지 않습니다. 오프라인·조회 실패는 가짜 답변으로 표시하지 않고 기존 작업을 유지하며 재연결·명시적 취소를 안내합니다.
- **한국어 맞춤 가이드:** 선택한 OS·실행기·모델·설정에 맞춘 설치·실행·결과 해석·오류 해결 안내와 실패 코드별 조치를 제공합니다. 각 콘텐츠는 revision·발행일·철회 사유·적용 조건·검증 수준(verified/estimated/NOT_TESTED/unsupported)을 기록하며, 하드웨어·추천 역할의 사람 검수는 기록 전까지 `pending`으로 표시합니다([발행 절차](docs/GUIDE_PUBLISHING.ko.md)).
- **작업 복구:** lease가 만료된 작업은 실행하던 agent가 프로세스 정리를 확인한 뒤 서버에 중지를 알리고(`stop-confirmation`), 그 다음에야 재시도할 수 있습니다. 운영 중 장애 대응·백업/복구·릴리스 절차는 [운영 안내](docs/OPERATIONS.ko.md)·[릴리스 안내](docs/RELEASE.ko.md)를 따릅니다.

### 최종 검증 현황

2026-11-16 최종 통합 브랜치 기준입니다. "실제"는 실기기·실제 스택에서 실행한 결과이고, fixture·모의 응답은 따로 표시합니다.

| 영역 | 확인한 범위 | 근거 |
| --- | --- | --- |
| 전체 사용자 여정(브라우저) | 실제: 컨테이너 Chromium으로 PC 등록 → 설치 코드로 실제 설치 → 진단 → 추천 → 동의 → MLX 추론(빈 캐시에서 모델 다운로드)·LoRA → 이력·증적 v2·어댑터 다운로드, 데스크톱·모바일 레이아웃·키보드 초점 | [브라우저 기록](docs/evidence/fe05/BROWSER_JOURNEY_M5.json) |
| 설치·사용자 서비스 | 실제: macOS launchd, Linux `systemd --user`(arm64 컨테이너), DGX Spark 설치·같은 버전 갱신 | [OS 서비스 기록](docs/evidence/inf/OS_USER_SERVICE_INSTALL.json) |
| 재연결·복구 | 실제: API 중단 후 재등록 없는 자동 재접속, lease 만료 → 중지 확인 → 재시도 성공, 전체 컨테이너 재생성 후 결과·어댑터 동일과 Mac·Spark 에이전트 자동 재접속, 계획에 없던 실제 네트워크 단절(GB10 학습 중 약 47분) 후 같은 자격 증명으로 자동 재접속·지연 중지 확인 | [복구 기록](docs/evidence/hw04/RESILIENCE_M5.json), [재생성 기록](docs/evidence/inf/RECREATE_RECONNECT_M5.json) |
| 학습(Apple) | 실제: M5 Max MLX LoRA·QLoRA 제품 작업, 어댑터 서버 저장·다운로드 SHA-256 일치 | [학습 작업](docs/evidence/hw04/TRAINING_JOB_M5.json), [어댑터](docs/evidence/hw04/ADAPTER_DOWNLOAD_M5.json) |
| 학습(NVIDIA GB10) | 실제: DGX Spark에서 서버 lease 제품 작업으로 진단 → 추천 → 동의 → CUDA LoRA(bf16)·QLoRA(NF4) → 어댑터 업로드·다운로드 SHA-256 일치, 전후 평가·새 base 재로딩. 작업 중 찾은 mmap 로드 지연(작업 423초 → 88초)과 어댑터의 로컬 경로 노출을 고치고 다시 실측 | [제품 작업](docs/evidence/hw04/CUDA_TRAINING_SPARK_JOB.json), [LoRA 실측](docs/evidence/hw04/CUDA_TRAINING_SPARK_PRODUCT_LORA.json), [QLoRA 실측](docs/evidence/hw04/CUDA_TRAINING_SPARK_PRODUCT_QLORA.json) |
| 추천 정확도 | 실측 결과 재연(오프라인): 실측·외삽·적합 경로의 메모리 판정 오허용 0건, 다른 장비군 차용 2건 | [정확도 평가](docs/evidence/hw05/RECOMMENDATION_ACCURACY.json) |
| 운영·릴리스 | 실제: DB 중단·에이전트 오프라인·디스크 부족·산출물 손상 런북, 백업 → 새 볼륨 복구, 릴리스 번들 설치·업그레이드·롤백 | [운영](docs/evidence/inf/OPERATIONS_RUNBOOK_M5.json), [릴리스](docs/evidence/inf/RELEASE_RC_M5.json) |
| 수동 사양 미리보기 | 실제 스택: 스냅샷 생성·조회, 실행 불가 미리보기 추천, 계획 생성 거부 | [미리보기 기록](docs/evidence/snapshot/MANUAL_PREVIEW_COMPOSE.json) |

**검증하지 못한 범위:** x86_64 NVIDIA 외장 GPU의 CUDA 학습(장비 없음, `NOT_TESTED`), AMD GPU 가속, Windows 네이티브 실행, Safari·Firefox 브라우저, 하드웨어·추천 역할의 사람 검수 기록, GitHub Actions 실행 기록(결제 제한).

### 팀 간에 주고받을 공통 데이터

| 데이터 | 생성·관리 책임 | 주요 내용과 사용처 |
| --- | --- | --- |
| 하드웨어 스냅샷 | hardware 생성, backend 저장 | 장비 ID·OS·CPU/RAM/GPU·가용 메모리·드라이버·감지 위치·시각·실패 이유 → 추천·가이드 |
| 모델 메타데이터 | recommendation 지원 기준, backend 저장/API | 모델 ID/revision·크기·형식·양자화·라이선스·gated·출처 → 후보 비교·설치 |
| 추천 결과 | recommendation 생성, backend 저장 | 작업·목표·선택 모델/설정·추정 메모리·근거·신뢰 수준·대안 → UI·가이드·설치 계획 |
| 학습 데이터 참조 | backend 계약·저장, infrastructure 예제 관리, hardware 검증 | dataset ID/revision·JSONL 형식·checksum·출처/라이선스·split → 화면 선택·작업 snapshot·학습 입력 검증 |
| 설치 계획 | hardware 생성, backend 전달 | 필요한 패키지/이미지·버전·다운로드 크기·권한·변경 항목 → frontend 표시·사용자 동의 |
| 실행 작업과 결과 | backend 상태 관리, agent/worker 실행 | 작업 ID·대상 장비·확정 설정·진행 상태·로그·실측·실패 이유·산출물 위치 → 화면·이력 |
| 가이드 콘텐츠 | frontend 편집, hardware/recommendation 원고 | 적용 환경·단계·명령 전제·오류 해결·검증일/여부 → 선택 결과에 맞춰 화면 제공 |

M1에서 이 데이터의 필수 필드·버전·오류 형식·고정 예제와 API 계약을 함께 확정합니다. 실행 작업은 `queued → running → succeeded/failed/cancelled`를 기본으로 두고 대기 중 취소·시간 초과·agent 연결 끊김 처리도 정의합니다. 설치 계획 확인과 동의가 끝난 요청만 실행 작업으로 제출합니다. 이후 각 담당자는 실제 상대 모듈 대신 같은 fixture를 사용하여 병렬 개발할 수 있습니다.

하드웨어 감지는 **Fastfetch 기본 수집 → 선택형 probe → HW-01 JSON → API 저장·추천 입력** 구조입니다. 공통 RAM은 `psutil`, NVIDIA는 `nvidia-ml-py`/NVML, AMD는 AMD SMI, Apple은 Metal API를 연결합니다. CPU와 GPU 경로 모두 같은 출처·관찰 범위·unknown 규칙을 적용합니다. 모든 제조사 도구를 필수 설치하지 않으며 감지기가 패키지·드라이버를 자동 설치하지 않습니다. GPU 발견·메모리 조회·runtime 설치와 실제 추론·학습 성공은 별도입니다.

메모리 API 값은 곧바로 추천 예산이 아닙니다. Apple 공유 RAM은 하나의 pool로 참조하고 권장 working set을 VRAM·가용량·확정 할당 한도로 복사하지 않습니다. NVML/AMD API 영역은 topology가 미확정이면 `kind=unknown`으로 보존하며 환경 RAM과 합산하지 않습니다. WSL guest를 host로 승격하거나 container의 미확인 한도를 무제한으로 간주하지 않습니다. 상세 변환·미검증 범위는 [하드웨어 계약](docs/HARDWARE_CONTRACT.ko.md)과 [감지기 안내](agent/README.ko.md)를 따릅니다.

## 3. CPU·Apple Silicon·NVIDIA·Spark·AMD 지원 방향

| 환경 | 추론 실행안 | LoRA·QLoRA 실행안 | 개발·검증 기준 |
| --- | --- | --- | --- |
| CPU | 호스트 llama.cpp + GGUF 소형 모델 | 첫 실제 학습 대상에서 제외; 작업별 가능성 판단은 제공 | 최소 필수 실제 실행 경로. 대상 OS·아키텍처를 M1에서 정하고 실측 기록 |
| Apple Silicon | macOS 네이티브 MLX-LM | MLX-LM의 LoRA / 양자화 모델 LoRA | 장비·모델 지원 조합을 확보하면 검증. Docker VM 감지를 Mac GPU 증거로 쓰지 않음 |
| 일반 NVIDIA dGPU | Linux 우선, WSL2 별도 검증; worker의 llama.cpp CUDA 백엔드 | PyTorch + Transformers + PEFT, QLoRA에는 bitsandbytes 추가 | 전용 VRAM을 host RAM과 분리하고 단일 GPU의 드라이버·컨테이너 접근·각 작업을 검증. 네이티브 Windows 실행은 첫 범위 밖 |
| NVIDIA DGX Spark 등 ARM64 SoC | ARM64 llama.cpp CUDA 추론(GB10 실측) | 고정 aarch64 PyTorch CUDA LoRA·NF4 QLoRA(GB10 실측) | CPU/GPU 공유 memory pool을 중복 합산하지 않고, 학습 예산은 PyTorch 할당 예약 + 프로세스 RSS로 같은 GB10·드라이버·pool 총량에서만 재사용 |
| AMD integrated/APU | 정확한 GPU/gfx target·OS·driver에 맞는 ROCm/HIP 또는 Vulkan 경로를 조건부 평가 | backend와 모델 형식이 실제로 지원되는 조합만 검증 | CPU와의 공유 memory 관계를 확인하고, WSL guest 관측값을 host 공유 메모리로 확대 해석하지 않음 |
| AMD discrete GPU | 전용 VRAM 기반 ROCm/HIP 또는 Vulkan 경로를 조건부 평가 | 제품·OS·driver·framework가 맞는 작업만 검증 | 모든 AMD GPU의 추론·학습 지원을 일괄 주장하지 않고 실제 조합별 `NOT_TESTED`/결과를 기록 |

CPU 소형 모델 추론은 필수 baseline으로 완성하고, Apple·일반 NVIDIA·Spark·AMD의 실제 실행 범위는 확보한 장비와 정확한 OS/driver/backend/model 조합으로 확정합니다. GPU가 없어도 UI·API·추천 알고리즘은 fixture로 개발할 수 있습니다. **장비가 없거나 실제로 실행하지 않은 조합은 `NOT_TESTED`이며 학습 지원을 검증 완료로 표시하지 않습니다.** MLX, CUDA, AMD ROCm/HIP/Vulkan 경로는 서로 다른 실행·지원 판정이며 한 경로의 성공을 다른 경로로 확대하지 않습니다.

HW-01의 M5 Max, WSL+AMD iGPU, DGX Spark 세 예제는 계약을 설명하는 사례이지 제품 지원 경계가 아닙니다. CPU-only, 일반 NVIDIA dGPU, AMD integrated/discrete와 그 밖의 장비도 [HW-01 스키마·계약](docs/HARDWARE_CONTRACT.ko.md)으로 표현하되, 표현 가능 여부와 실제 추론·학습 지원 여부를 분리합니다.

### 플랫폼에 공통으로 제공할 기능

모든 환경에서 **진단 → 작업별 추천 → 설치 계획·동의 → 격리 환경 구성 → 작은 실제 실행 → 로그·가이드·복구**를 목표로 합니다. CPU baseline 외 가속 경로는 지원 조합이 확인된 경우에만 제공하며, 동일한 결과 형식을 사용하고 플랫폼 차이는 adapter와 가이드에서 처리합니다.

| 환경 | 진단·자원 판정 | 환경 구성·실행 검증 |
| --- | --- | --- |
| CPU | OS·아키텍처·가용 RAM·디스크 | 버전 고정 llama.cpp와 소형 모델 생성·취소·RAM 측정 |
| Apple Silicon | macOS·칩·Metal/MLX·CPU/GPU 공유 memory pool | 네이티브 MLX 격리 환경; 확인된 조합의 추론과 조건부 학습 |
| 일반 NVIDIA dGPU | host RAM과 GPU별 전용 VRAM, driver, Linux/WSL2·container 접근 | 선택형 CUDA worker; 확인된 조합의 추론과 조건부 LoRA/QLoRA |
| NVIDIA Spark | ARM64·실제 OS/runtime·CPU/GPU 공유 memory pool·가용량 | 호환 ARM64 package가 확인된 작업만 조건부 실행 |
| AMD integrated/discrete | gfx target·driver·공유 memory 또는 전용 VRAM·host/WSL 관찰 경계 | 호환성이 확인된 ROCm/HIP/Vulkan 경로만 조건부 실행; 나머지는 `NOT_TESTED`/unknown |

설치·모델 다운로드 전에 크기·버전·권한·변경 항목을 보여주고 해당 계획에 동의받습니다. 재실행 시에는 현재 가용 자원을 다시 확인합니다. 모델 축소·context/batch 축소·다른 실행기 선택은 근거와 함께 제안하며 사용자가 선택합니다. 추론 성공과 학습 성공을 따로 기록하고 모델 형식·라이선스·revision을 검증합니다.

CPU는 GPU가 없는 사용자의 필수 기본 경로이고 Apple, 일반 NVIDIA, Spark, AMD는 해당 장비와 runtime에 맞는 조건부 가속 경로입니다. 각 환경은 같은 진단·추천·가이드·이력 형식을 사용하되 실측한 조합만 검증 완료로 표시합니다. 플랫폼별 설치 조건과 공식 근거는 [아키텍처의 실행 범위](docs/ARCHITECTURE.ko.md), 도구별 활용은 [오픈소스 기록](docs/OPEN_SOURCE.ko.md)에 정리합니다.

## 4. 모델 추천과 ‘최적 설정’의 의미

추천 담당자는 **실행할 모델과 설정을 선택**하고, 하드웨어 담당자는 **그 설정으로 설치·실행**합니다. 첫 알고리즘은 제한된 후보를 대상으로 다음 순서로 동작합니다.

1. 하드웨어 정보, 작업 종류, 사용자 목표, 모델 메타데이터 revision, 설정 후보를 입력받습니다.
2. 백엔드·모델 형식·GPU 연산 지원, 라이선스/gated 조건, 메모리 예산을 먼저 검사합니다.
3. 가중치 + KV cache + activation + adapter/optimizer + 런타임 여유분을 작업별로 추정합니다. OS 여유 메모리를 확보하고 Apple·Spark·AMD APU처럼 CPU/GPU가 같은 pool을 참조하면 한 번만 계산합니다. 일반 dGPU의 전용 VRAM은 host RAM과 분리하고, WSL guest 관측값을 host 전체 RAM·공유 메모리로 확대하지 않습니다.
4. 가능한 후보 중 속도 우선 / 메모리 절약 / 문맥 길이 우선 기준으로 결정적으로 정렬합니다. 속도 실측이 없으면 정책 기반 예상 순위로 표시하며 tokens/s를 만들어내지 않습니다.
5. 선택 모델·설정·근거·신뢰 수준·대안을 반환합니다. 메타데이터와 알고리즘 revision이 같은 동일 입력은 동일 결과를 내도록 합니다.

`supported`, `conditional`, `unsupported`, `unknown`은 **추론·LoRA·QLoRA 각각의 호환성 판단**입니다. 실제 실행 기록의 성공·실패·`NOT_TESTED`는 별도 필드로 둡니다. ‘최적’은 정한 후보와 목적 안에서의 선택이며 전역 최적이나 실행 성공 보장이 아닙니다. 관련 작업: [설정 계약 #30](https://github.com/eouya2/local-llm-compass/issues/30), [선택 알고리즘 #31](https://github.com/eouya2/local-llm-compass/issues/31).

## 5. 5인 역할과 연결 지점

| 담당 역할 | 책임과 주요 산출물 | 다른 역할과의 연결 | 기본 리뷰 파트너 |
| --- | --- | --- | --- |
| 1. 프론트엔드 & 한국어 가이드북 (`frontend`) | 진단·추천 비교·실행 상태·이력 UI, 환경별 가이드 편집·검수·발행 | API 계약 소비, 설치·설정 원고를 사용자 흐름에 연결 | backend, hardware |
| 2. 백엔드 API·DB (`backend`) | API·스키마·모델 카탈로그 저장·작업 상태·실행 이력·agent 인증 | 공통 계약·fixture 제공, 동의와 작업 배정·산출물 연결 | frontend, hardware |
| 3. 하드웨어 감지·환경 자동 구성 (`hardware`) | 호스트 감지·설치 계획·격리 환경·런타임 adapter·실행 검증 | 진단을 추천 입력으로 전달, 선택 설정 실행, 설치·오류 원고 제공 | recommendation, backend |
| 4. 모델 추천·최적 설정 알고리즘 (`recommendation`) | 호환성·메모리 추정·모델/설정 선택·선택 근거·대안 | 카탈로그 지원 기준 제공, UI·agent에 같은 설정 전달 | hardware, backend |
| 5. Docker·CI/CD·통합 (`infrastructure`) | Compose·CI 실행 환경·버전 배포·통신/영속성/E2E 검증 | 각 모듈을 서비스·패키지로 연결하고 전체 시연·복구 증적 수집 | backend, frontend |

**3번이 실행 adapter 코드를 만들고, 5번이 그 코드를 이미지와 Compose로 묶습니다.** 4번은 선택 알고리즘을 구현하며 설치·프로세스 관리는 맡지 않습니다. 가이드북은 3번이 설치·오류 해결 원고, 4번이 모델·설정 설명 원고를 제공하고 1번이 한국어 편집과 화면 제공을 책임집니다. 첫 가이드는 검수한 콘텐츠와 환경·추천 결과를 조합하는 방식이며 별도 LLM 자동 집필 기능은 필수가 아닙니다.

각 담당자는 자기 모듈의 단위 테스트와 문서를 작성합니다. 5번이 모든 사람의 테스트를 대신 작성하는 구조가 아닙니다. 자세한 산출물은 [역할별 개발 계획](docs/DELIVERY_PLAN.ko.md)에 있습니다.

### Issue 담당과 완료 기준

**각자 아래 첫 작업부터 시작합니다.** 화살표는 역할 안의 권장 진행 순서이고, `+`는 같은 단계에서 함께 진행할 수 있는 작업입니다. 다른 역할을 기다려야 하는 조건은 각 Issue의 **착수 선행**과 **완료 전 연결**을 따로 확인합니다.

| 역할 | 첫 작업과 첫 완료 산출물 | 이후 권장 순서 |
| --- | --- | --- |
| 프론트엔드·가이드북 | [FE-01 #1](https://github.com/eouya2/local-llm-compass/issues/1): 전체 사용자 여정·화면 구조·한국어 용어표·환경별 상태 예제 합의 | FE-02 + FE-03 + FE-06 → FE-04 → FE-05 |
| 백엔드 API·DB | [BE-01 #6](https://github.com/eouya2/local-llm-compass/issues/6): API·인증·오류·작업 상태 계약과 정상/실패 응답 예제 | BE-02 → BE-03 + BE-05 → BE-04 → BE-06 |
| 하드웨어·환경 구성 | [HW-01 #12](https://github.com/eouya2/local-llm-compass/issues/12) 및 [스키마·계약](docs/HARDWARE_CONTRACT.ko.md): CPU-only·Apple·일반 NVIDIA·Spark·AMD capability, memory pool·가상화·미감지 규칙 | HW-02 → HW-03 → HW-04 → HW-05 |
| 모델 추천·최적 설정 | [REC-01 #17](https://github.com/eouya2/local-llm-compass/issues/17) + [REC-07 #30](https://github.com/eouya2/local-llm-compass/issues/30): HW-01 담당자와 초안을 병행하고 입력 계약 합의 후 지원 판정·설정·선택 기준 확정 | REC-06 → REC-02 + REC-03 + REC-04 → REC-08 → REC-05 |
| Docker·CI/CD·통합 | [INF-01 #23](https://github.com/eouya2/local-llm-compass/issues/23): 브랜치·리뷰·증적 규칙과 담당 역할 확인 | INF-02 + INF-03 + INF-04 → INF-05 + INF-06 → INF-08; INF-07은 선택 후속 |

역할별 각 단계의 산출물·완료 조건은 [개발 순서표](docs/DELIVERY_PLAN.ko.md)에, 개별 작업의 체크리스트·테스트·인계 대상은 해당 Issue에 기록합니다. 전체 착수·종료 연결은 [33개 Issue 의존성 표](docs/ISSUE_DEPENDENCIES.ko.md)를 따르며 Issue 번호순으로 진행하지 않습니다.

| 역할 | 계획 ID | 실제 GitHub Issue |
| --- | --- | --- |
| frontend | FE-01~06 | [#1](https://github.com/eouya2/local-llm-compass/issues/1)–[#5](https://github.com/eouya2/local-llm-compass/issues/5), [가이드북 #29](https://github.com/eouya2/local-llm-compass/issues/29) |
| backend | BE-01~06 | [#6](https://github.com/eouya2/local-llm-compass/issues/6)–[#11](https://github.com/eouya2/local-llm-compass/issues/11) |
| hardware | HW-01~05 | [#12](https://github.com/eouya2/local-llm-compass/issues/12)–[#16](https://github.com/eouya2/local-llm-compass/issues/16) |
| recommendation | REC-01~08 | [#17](https://github.com/eouya2/local-llm-compass/issues/17)–[#22](https://github.com/eouya2/local-llm-compass/issues/22), [#30](https://github.com/eouya2/local-llm-compass/issues/30)–[#31](https://github.com/eouya2/local-llm-compass/issues/31) |
| infrastructure | INF-01~08 | [#23](https://github.com/eouya2/local-llm-compass/issues/23)–[#28](https://github.com/eouya2/local-llm-compass/issues/28), [#32](https://github.com/eouya2/local-llm-compass/issues/32)–[#33](https://github.com/eouya2/local-llm-compass/issues/33) |

총 33개 Issue에 담당·협업·리뷰 역할, 역할 내 단계, 착수 선행, 완료 전 연결, 세부 완료 조건·테스트·인계 산출물이 있습니다. **`role:*` 라벨은 정해져 있고 실제 팀원 Assignee는 역할별 계정 확정 후 지정합니다.** CPU baseline과 Apple·일반 NVIDIA·Spark·AMD의 조건부 감지·설정·실행·가이드 검증을 관련 작업에 포함하며, 확보하지 못한 장비의 실측은 `NOT_TESTED`로 남깁니다. 계획 작성만으로 Issue를 완료하지 않습니다.

## 6. 오픈소스 활용 계획

| 도구 | 실제 연결할 기능 | 평가 증적 |
| --- | --- | --- |
| [Fastfetch](https://github.com/fastfetch-cli/fastfetch) | 공통 GPU·시스템 수집 및 HW-01 변환 구현 | 2.61.0·MIT 기록, M5 Max/Spark/WSL 기본 수집, 실패·누락·경계 테스트 |
| [psutil](https://pypi.org/project/psutil/7.2.2/) | 선택형 가용 RAM 조회 구현 | 7.2.2·BSD 3-clause 기록, M5 Max/Spark/WSL2 실측, cgroup 경계 테스트 |
| [nvidia-ml-py](https://pypi.org/project/nvidia-ml-py/) / [AMD SMI](https://rocm.docs.amd.com/projects/amdsmi/en/latest/) | NVIDIA/AMD 메모리 API·driver 보강 구현 | Spark의 NVML driver/메모리 API 오류와 WSL의 AMD SMI 부재 처리 실측; GPU 메모리 조회 성공은 미검증 |
| [llama.cpp](https://github.com/ggml-org/llama.cpp) | 필수 CPU 추론 adapter, CUDA 추론 경로 | 연동 코드, 고정 버전·라이선스, 소형 모델 실행 로그 |
| [MLX-LM](https://github.com/ml-explore/mlx-lm) | Apple Silicon 추론·LoRA/양자화 LoRA | M5 Max 4종 학습 재측정 및 제품 LoRA·QLoRA 작업 성공, 전후 응답·adapter checksum 기록 |
| [PEFT](https://github.com/huggingface/peft) + [bitsandbytes](https://github.com/bitsandbytes-foundation/bitsandbytes) | 제품 CUDA LoRA / NF4 QLoRA 실행기 | DGX Spark GB10에서 제품 실행기로 LoRA·QLoRA 학습·adapter 저장·새 base 재로딩 성공([LoRA](docs/evidence/hw04/CUDA_TRAINING_SPARK_PRODUCT_LORA.json)·[QLoRA](docs/evidence/hw04/CUDA_TRAINING_SPARK_PRODUCT_QLORA.json)); x86_64 외장 GPU는 미실측 |
| [huggingface_hub](https://github.com/huggingface/huggingface_hub) | Hugging Face 모델 찾기: 신뢰 게시자 검색·파일 메타데이터·GGUF/safetensors 헤더 Range 읽기 (`backend/model_discovery.py`) | 2.4.x·Apache-2.0 기록, 기록한 HF 응답 기반 테스트, huggingface.co 실제 검색과 curated 10개 재현 |

최소 1개 이상의 **수업에서 다루지 않은 오픈소스를 실제 기능에 연동**하는 것이 목표입니다. Fastfetch·psutil의 공통 진단은 연동·실측 증거를 남겼으며 llama.cpp CPU 추론은 별도 실행 목표입니다. Metal은 OS API여서 오픈소스 도입 건수로 세지 않고, `nvidia-ml-py` 공개 래퍼와 드라이버의 NVML도 구분합니다. 목록·dependency 선언만으로 충족 처리하지 않으며 **수업 미사용 여부는 팀 확인이 필요**합니다. 버전·라이선스·실측과 후속 후보는 [오픈소스 기록](docs/OPEN_SOURCE.ko.md)을 참조하세요.

## 7. Git Branch·PR·Issue 운영

```text
main                            검증된 릴리스 기준
  └─ develop                    기능 통합 기준
       ├─ feature/12-hardware   Issue 단위 기능 개발
       ├─ feature/30-config     Issue 단위 기능 개발
       └─ fix/... 또는 docs/...

기능 PR: feature → develop     릴리스 PR: develop → main
```

1. Issue의 담당 역할과 선행 계약을 확인하고 `develop`에서 작업 브랜치를 만듭니다.
2. 코드·단위 테스트·문서를 함께 PR로 올리고 `Refs #번호`로 연결합니다.
3. **작성자 외 팀원 1명 이상 승인**, 관련 테스트 통과, 리뷰 대화 해결 후 병합합니다.
4. `develop` 병합 후 Issue의 완료 조건과 증적을 확인하여 수동으로 닫습니다. 통합 검증이 남으면 열린 상태를 유지합니다.
5. 검증된 `develop`을 `main`에 릴리스 PR로 병합합니다. 반복 통합은 merge commit으로 공통 이력을 유지합니다.

PR은 Issue를 **삭제하지 않습니다**. 기본 브랜치인 `main` 대상 PR의 `Closes #번호`는 병합 시 Issue를 닫지만 기록은 남습니다. `develop` 대상 PR에는 자동 종료가 적용되지 않으므로 위 수동 확인 절차를 사용합니다. [GitHub 공식 동작](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/linking-a-pull-request-to-an-issue)

### 브랜치 보호와 Ruleset

Ruleset도 PR·리뷰·필수 검사·강제 push 금지 등의 브랜치 보호를 지정하는 방법입니다. 다만 **개인 소유 비공개 저장소의 branch ruleset은 GitHub Pro 이상이 필요**합니다. 2026-11-06 현재 저장소의 Ruleset 조회도 `Upgrade to GitHub Pro or make this repository public`이라는 HTTP 403 응답을 반환했습니다. 따라서 현재 서버 강제 보호는 적용되지 않았고 직접 push를 기술적으로 차단하지 못합니다. 계정의 정확한 플랜 이름은 API 응답에 없어 단정하지 않습니다. [Ruleset 지원 범위](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets), [현재 설정 상태](docs/SETUP_STATUS.ko.md)

적용 가능한 계정/요금제가 준비되면 `main`, `develop`에 PR 필수·타인 승인 1명·새 커밋 시 승인 초기화·대화 해결·강제 push/삭제 금지를 설정합니다. 필수 CI 검사는 실제 테스트가 준비된 뒤 추가합니다. 경로 필터로 실행되지 않는 검사를 무조건 필수로 걸면 PR이 대기할 수 있으므로, 항상 실행되는 판정 job 또는 필터 없는 구성을 먼저 검증합니다. 보호 설정 [INF-07 #32](https://github.com/eouya2/local-llm-compass/issues/32)는 제품 개발을 막지 않는 별도 후속 작업입니다.

Issue·PR 템플릿은 준비되어 있습니다. Projects 칸반은 **Todo → In Progress → In Review → Done**을 목표로 하며 현재 토큰의 Projects 권한이 없어 실제 보드는 미생성입니다. 우선 Issue 상태 라벨로 운영합니다. [협업 규칙](CONTRIBUTING.md), [칸반 운영안](docs/PROJECTS.ko.md)

## 8. CI 테스트 5종과 CD

아래는 **서로 다른 5개 Workflow 파일**입니다. 각 담당자가 첫 제품 코드 PR에 실행 가능한 테스트와 의존성 선언을 넣고, infrastructure 담당자가 CI 환경을 연결합니다.

| Workflow | 구현할 테스트 범위 | 테스트 작성 책임 |
| --- | --- | --- |
| [frontend-test.yml](.github/workflows/frontend-test.yml) | lint·UI/가이드 분기·오류 표시·build | frontend |
| [backend-test.yml](.github/workflows/backend-test.yml) | API 검증·DB CRUD·작업 상태·임시 DB migration 왕복 | backend |
| [agent-test.yml](.github/workflows/agent-test.yml) | 하드웨어 fixture·감지 실패·설치 계획·실행 인자 검증 | hardware |
| [recommendation-test.yml](.github/workflows/recommendation-test.yml) | 메모리 경계·호환성·작업별 판정·설정 선택·동률/unknown 처리 | recommendation |
| [integration-test.yml](.github/workflows/integration-test.yml) | 실제 Compose 기동·web/api/db 통신·볼륨 영속성·핵심 사용자 흐름 | infrastructure + 각 기능 담당 |

각 Workflow는 자기 모듈과 관련 계약의 변경에 반응하도록 관리합니다. Agent tests는 실제 단위/계약 검사·lint와 Linux/macOS/Windows 실행 기록이 있습니다([HW-02 증적](docs/evidence/hw02/M5_MAX.ko.md)). 다른 역할의 개별 PR 검사와 전체 Compose 통합 완료 여부는 구분합니다. **서로 다른 Workflow 파일 5개가 있다는 사실만으로 평가 완료가 아니며**, 각 테스트의 실제 성공·실패 검출과 로그가 필요합니다. [CI 운영 기준](docs/CI.ko.md)

기본 CI는 GPU 없는 환경에서 CPU-only·Apple·NVIDIA·Spark·AMD 등의 정상·경계·오류 fixture를 검사합니다. 실제 장비의 새 probe, 소형 모델 추론, LoRA/QLoRA 실행 및 Compose 통합은 각각 별도 증거가 필요합니다. 모의 데이터 검사나 runtime 설치 확인을 실제 실행 성공으로 대신하지 않으며, 미확보 환경을 성공이나 미지원으로 단정하지 않습니다.

**CD는 로컬 설치형 제품의 버전 배포**를 뜻합니다. 검증된 main의 버전 태그를 기준으로 web/api 이미지, 지원 플랫폼별 agent 패키지, CUDA 지원 시 worker 이미지를 배포하는 별도 Workflow를 구현합니다. 소스 SHA·이미지 digest·패키지 checksum·지원 OS/runtime·DB 스키마를 manifest에 기록하고 설치→업데이트→데이터 보존→롤백을 검증합니다. 비공개 배포물 접근 절차도 포함하며 모델 가중치·사용자 데이터·토큰은 배포물에 넣지 않습니다. 배포 Workflow는 위 테스트 5개를 대신하지 않습니다. [CD #33](https://github.com/eouya2/local-llm-compass/issues/33)

## 9. 평가 기준별 목표와 현재 상태

| 평가 기준 | 완료로 인정할 증거 | 현재 상태 |
| --- | --- | --- |
| main/develop 계층적 Branch | 팀원별 feature → develop → main 실제 PR·병합 이력 | main/develop에 초기 계획 반영, 팀원별 기능 PR·릴리스 이력 후속 |
| PR 리뷰 | 타인의 리뷰·수정·승인 기록 | 기준·템플릿 준비, 팀원 초대·실제 리뷰 후속 |
| 서로 다른 3종 컨테이너 | web/api/PostgreSQL 실제 기동과 healthcheck | 격리된 Compose 프로젝트의 3종 컨테이너 준비 및 실제 agent 작업 성공 |
| 컨테이너 통신 | UI→API→DB 저장·조회 및 내부 연결 증거 | 실제 브라우저(컨테이너 Chromium)로 PC 등록→설치→진단→추천→동의→MLX 추론·LoRA→이력·증적·어댑터 다운로드까지 nginx→API→DB 경로 검증([기록](docs/evidence/fe05/BROWSER_JOURNEY_M5.json)) |
| 볼륨 | 데이터 저장→볼륨 유지한 down/up→동일 데이터 조회 | [3종 컨테이너 재생성 후 두 학습 결과·채팅 결과·메시지 전체 JSON 일치](docs/evidence/hw05/RESULT_PERSISTENCE_M5.json), 백업→새 볼륨 복구 검증([운영 기록](docs/evidence/inf/OPERATIONS_RUNBOOK_M5.json)) |
| 수업 외 오픈소스 1개 이상 | 수업 미사용 확인·실제 연동·버전/라이선스·실행 로그 | Fastfetch·psutil·llama.cpp·MLX-LM·PEFT·bitsandbytes·huggingface_hub를 실제 기능에 연동하고 실측(6절); 수업 미사용 여부는 팀 확인 필요 |
| Actions 테스트 Workflow 5개 이상 | 각각 실제 테스트 run URL·성공·실패 검출·복구 기록 | 테스트 Workflow 6개와 수동 릴리스 Workflow 준비. 계정 결제 제한으로 자동 실행을 꺼 두었고, 같은 명령을 `scripts/test-local.sh`로 실행해 결과를 PR에 첨부([CI 안내](docs/CI.ko.md)). Actions run 증적은 결제 문제 해결 후 |

제품 기능과 실기기 검증 범위는 [최종 검증 현황](#최종-검증-현황)에 정리했습니다. 남은 평가 항목은 팀원별 PR·리뷰 이력, 오픈소스 수업 미사용 확인, Actions run 증적처럼 사람·계정 조건이 필요한 것입니다. [평가 시연 순서와 증적 양식](docs/ASSESSMENT.ko.md)을 사용합니다.

## 10. 개발 순서와 문서 지도

- **M1 설계:** 5인 담당 확정, API·하드웨어·모델/설정·오류·작업 상태 계약과 fixture, 최소 지원 OS/모델, 수업 외 오픈소스 확인. CPU·Apple·일반 NVIDIA·Spark·AMD 장비/fixture와 검증 조합을 기록합니다.
- **M2 기능 개발:** 계약 기준으로 화면·API·감지·추천을 병렬 구현합니다. 첫 코드 PR부터 해당 CI를 실행하고 CPU 소형 모델 경로를 우선 연결합니다. 확보한 장비와 호환성에 맞춰 MLX·CUDA·ROCm/HIP/Vulkan 조건부 경로를 추가합니다.
- **M3 통합·평가:** 3종 컨테이너 통신·볼륨·전체 사용자 흐름, 실제 장비 실행, 5개 Workflow 증적, 버전 배포·업데이트·롤백을 검증합니다.

착수할 때는 자신의 Issue와 아래 문서를 함께 확인합니다. 설계 변경은 계약·README·관련 Issue를 같은 방향으로 갱신합니다.

| 문서 | 내용 |
| --- | --- |
| [역할별 개발 계획](docs/DELIVERY_PLAN.ko.md) | 책임 경계, 단계별 산출물, 추천 계약, CD 완료 조건 |
| [아키텍처](docs/ARCHITECTURE.ko.md) | 서비스·폴더·데이터 계약과 플랫폼 경계 |
| [HW-01 하드웨어 계약](docs/HARDWARE_CONTRACT.ko.md) | capability schema, memory pool·가상화·실행 상태 규칙과 예제 경계 |
| [런타임 프로필 고정 표](docs/RUNTIME_PROFILES.ko.md) | 설치 계획에 쓰는 llama.cpp b12110 CPU 프로필, 플랫폼 선택 규칙, `PlanChange` 매핑 |
| [기능별 Issue 계획](docs/ISSUES.ko.md) | 33개 작업의 상세 완료 조건·의존성 |
| [33개 Issue 의존성](docs/ISSUE_DEPENDENCIES.ko.md) | 역할별 착수 순서와 착수/종료 의존성 표 |
| [협업 규칙](CONTRIBUTING.md) | 브랜치·리뷰·커밋·Issue 종료 절차 |
| [평가 증적](docs/ASSESSMENT.ko.md) / [CI](docs/CI.ko.md) | 테스트 준비·시연·완료 증거 |
| [오픈소스 기록](docs/OPEN_SOURCE.ko.md) | 버전·라이선스·수업 미사용·실제 연동 증적 |
| [설정 상태](docs/SETUP_STATUS.ko.md) / [Projects](docs/PROJECTS.ko.md) | 적용된 협업 설정과 남은 권한·계정 제약 |
