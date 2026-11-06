# 아키텍처와 구현 범위

## 서비스 경계

```mermaid
flowchart LR
    Browser[사용자 브라우저] --> Web[web 컨테이너]
    Web --> API[api 컨테이너]
    API --> DB[(PostgreSQL 컨테이너)]
    API --> Artifacts[(실행 산출물 볼륨)]
    Agent[호스트 agent] -->|인증된 polling / 결과 업로드| API
    Agent --> Runtime[llama.cpp / MLX-LM]
    Agent -.->|동의 후 환경 준비| Worker[선택형 CUDA worker]
    Worker -->|인증된 polling / 결과 업로드| API
    Worker --> GPU[NVIDIA GPU]
    Worker --> Cache[(모델 캐시·실행 산출물 볼륨)]
    API --> Catalog[모델 메타데이터 캐시]
```

서로 다른 3종 컨테이너는 web, api, PostgreSQL입니다. 복제본 수로 종류를 채우지 않습니다. 웹 서버가 `/api` 요청을 내부 `api` 서비스로 전달하고 API가 내부 `db`에 접속합니다. DB 포트는 호스트에 공개하지 않습니다. `postgres_data`와 `run_artifacts` 이름 있는 볼륨을 사용합니다.

호스트 agent는 API에 polling하여 허용된 작업을 가져오고 결과를 올립니다. 서버에서 받은 임의 명령 문자열을 shell로 실행하는 방식 대신 허용된 백엔드·작업과 검증된 인자 목록으로 실행합니다. 초기에는 단일 사용자 로컬 환경을 지원하며 원격 공개 배포는 별도 인증 설계 뒤 진행합니다.

CUDA 확장에서는 호스트 agent가 진단·설치 계획·환경 준비를 맡고, 선택형 GPU worker 컨테이너가 CUDA 모델 실행을 맡습니다. API는 실행 대상에 맞춰 작업을 배정하고 작업 ID·상태 전이로 중복 실행을 막습니다. worker가 결과를 API에 등록하며 모델 캐시와 실행 산출물은 별도 볼륨에 보존합니다. worker 코드의 런타임 adapter는 hardware, GPU 이미지·Compose profile·볼륨 구성은 infrastructure 책임입니다. 이 확장은 아직 `compose.example.yml`에 구현되지 않았습니다.

호스트 agent가 동의받은 계획에 따라 worker를 시작·중지합니다. backend는 등록된 장비와 worker에 한정된 인증 정보를 발급·폐기하고, infrastructure는 Compose와 설정 전달을 구성합니다. worker는 자기에게 배정된 작업만 처리하며 장비 등록·인증·취소·연결 끊김 처리는 M1 공통 계약에서 확정합니다.

## 예상 폴더 계약

| 경로 | 구현 책임 | 후속 결과물 |
| --- | --- | --- |
| `frontend/` | frontend | 웹 UI, package-lock, 컴포넌트 테스트, Dockerfile |
| `backend/` | backend | API, pyproject, Alembic, DB/API 테스트, Dockerfile |
| `agent/` | hardware | 호스트 CLI/agent, pyproject, 모의 하드웨어 테스트 |
| `recommendation/` | recommendation | 모델·설정 조합 선택 패키지, pyproject, 제약·점수·경계값 테스트 |
| `tests/integration/` | infrastructure | 통신·영속성·사용자 흐름 pytest |
| `pyproject.toml` | infrastructure | 통합 테스트용 `[test]` extra |
| `compose.yml` | infrastructure | 실제 build·healthcheck·볼륨 설정 |
| `docs/guides/` | frontend | 한국어 가이드 원본·환경별 콘텐츠와 검수 기록 |
| `release/` | infrastructure | 버전별 배포 manifest·설치·업데이트·롤백 절차 |

현재 폴더 계약은 설계입니다. 제품 코드는 아직 생성하지 않았습니다. `compose.example.yml`은 구조 검토용 예제이며 build 대상 Dockerfile과 API health endpoint가 구현되기 전에는 실행할 수 없습니다. 실제 구현 시 `compose.yml`로 완성하고 컨테이너 기동·통신·볼륨 영속성을 검증합니다.

## 하드웨어와 추천 데이터 계약

하드웨어 정보는 OS/아키텍처/감지 위치(`host` 또는 `container`)/CPU/RAM/사용 가능 메모리/GPU별 전용 VRAM/통합 메모리/드라이버/백엔드 버전/감지 시각/감지 실패 사유를 포함하도록 공통 설계에서 확정합니다. Apple 통합 메모리를 RAM과 VRAM으로 더해서 계산하지 않습니다. 모델 메타데이터는 repository ID, immutable revision, architecture, parameter count, dtype, quantization format, license, gated 여부, 다운로드 크기와 출처를 보존합니다.

추천은 `inference`, `lora`, `qlora`마다 결과를 분리합니다. 가중치뿐 아니라 KV cache, activation, adapter/optimizer, runtime overhead, OS 여유 메모리를 반영하고 context length·batch size·LoRA rank·checkpointing 등 가정을 명시합니다. 메모리 추정만으로 실행 성공을 보장하지 않습니다. 메타데이터·호환성·실측이 부족하면 `unknown` 또는 `conditional`로 남깁니다.

REC-07에서 하드웨어·사용 목표·모델 후보·설정 후보를 입력으로 받는 공통 계약을 정의합니다. REC-08은 지원 여부와 메모리 한도를 먼저 적용하고, 제한된 후보 집합에서 속도 우선·메모리 절약·문맥 길이 우선 목표에 맞는 조합을 결정적으로 선택합니다. 속도 실측이 없으면 정책 기반 예상 순위임을 표시하며 처리량을 만들어내지 않습니다. 결과는 model revision, backend, quantization, context length, batch size, 작업별 학습 설정, 메모리 추정과 여유 폭, 선택 근거, 신뢰 수준, 대안을 포함합니다. '최적'은 지정한 목적함수와 후보 범위 안의 선택을 뜻하며 전역 최적이나 실행 성공을 보장하지 않습니다.

추천 모듈은 설치나 프로세스 실행을 하지 않습니다. 호스트 agent가 선택된 설정을 다시 검증하고 사용자 동의 후 설치·실행합니다. 백엔드는 계약 검증·작업 전달·결과 저장을 맡습니다. API·UI·추천 구현은 M1 계약과 고정 fixture로 병렬 진행하고 실제 장비 연결과 전체 사용자 흐름은 M3에서 검증합니다.

## 실제 실행 범위

- CPU 추론: llama.cpp 기반 소형 모델 smoke test부터 시작합니다.
- Apple Silicon: macOS 네이티브 MLX-LM에서 추론과 작은 LoRA/양자화 LoRA 예제를 검증합니다.
- CUDA: Linux 단일 NVIDIA GPU를 우선 대상으로, 추론은 llama.cpp CUDA, LoRA는 PyTorch/Transformers/PEFT, QLoRA는 bitsandbytes를 추가한 조합을 검증합니다. Windows는 WSL2 + Docker Desktop 경로를 별도 검증합니다. 장비 미확보는 `NOT_TESTED`입니다.

CUDA는 기본 3서비스에 선택형 `cuda` profile을 추가하는 설계입니다. 드라이버·컨테이너 라이브러리 호환성, GPU 전달, 텐서 연산, 소형 모델 추론, 짧은 학습 및 adapter 재로딩을 단계별로 확인합니다. 드라이버나 Docker 설정 변경은 동의·권한·재부팅 여부를 안내하고, 사용자 모델 다운로드 전 크기와 라이선스를 확인합니다. [README의 CUDA 제공 흐름](../README.md)을 공통 구현 방향으로 사용합니다.

MLX-LM의 양자화 모델 LoRA는 해당 도구에서 QLoRA라고 부르지만 CUDA/PEFT/bitsandbytes와 같은 구현 조합으로 취급하지 않습니다. 모델 파일 형식과 학습 백엔드의 실제 지원을 각각 확인합니다.

Mac Docker Desktop의 Linux VM에서 감지된 GPU 정보를 Mac 호스트의 Metal 지원으로 해석하지 않습니다. macOS 네이티브 MLX agent를 사용하는 설계는 Docker와 MLX의 플랫폼 경계에 근거한 결정입니다. [Docker 플랫폼](https://docs.docker.com/faqs/platform/), [Docker GPU 지원](https://docs.docker.com/desktop/features/gpu/), [MLX 설치](https://ml-explore.github.io/mlx/build/html/install.html)
