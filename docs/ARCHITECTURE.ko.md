# 아키텍처와 구현 범위

## 서비스 경계

```mermaid
flowchart LR
    Browser[사용자 브라우저] --> Web[web 컨테이너]
    Web --> API[api 컨테이너]
    API --> DB[(PostgreSQL 컨테이너)]
    API --> Artifacts[(실행 산출물 볼륨)]
    Agent[호스트 agent] -->|인증된 polling / 결과 업로드| API
    Agent --> Runners[플랫폼별 실행 adapter]
    Runners --> CPU[CPU llama.cpp]
    Runners --> Apple[Apple Silicon MLX-LM]
    Runners --> Nvidia[NVIDIA CUDA worker]
    Nvidia -->|인증된 polling / 결과 업로드| API
    API --> Catalog[모델 메타데이터 캐시]
```

서로 다른 3종 컨테이너는 web, api, PostgreSQL입니다. 복제본 수로 종류를 채우지 않습니다. 웹 서버가 `/api` 요청을 내부 `api` 서비스로 전달하고 API가 내부 `db`에 접속합니다. DB 포트는 호스트에 공개하지 않습니다. `postgres_data`와 `run_artifacts` 이름 있는 볼륨을 사용합니다.

호스트 agent는 API에 polling하여 허용된 작업을 가져오고 결과를 올립니다. 서버에서 받은 임의 명령 문자열을 shell로 실행하는 방식 대신 허용된 백엔드·작업과 검증된 인자 목록으로 실행합니다. 초기에는 단일 사용자 로컬 환경을 지원하며 원격 공개 배포는 별도 인증 설계 뒤 진행합니다.

호스트 agent는 세 환경의 진단·설치 계획·환경 준비와 실행기 시작/중지를 맡습니다. CPU와 Apple Silicon은 네이티브 프로세스, NVIDIA는 선택형 GPU worker 컨테이너를 사용합니다. 공통 실행/취소/로그 인터페이스와 adapter 구현은 hardware, 패키지·이미지·Compose 구성은 infrastructure 책임입니다. backend가 장비/실행기에 한정된 인증·작업 배정·상태 전이를 관리하여 중복 실행을 막고 결과를 저장합니다.

네이티브 실행기의 모델 캐시·중간 결과는 호스트 환경별 디렉터리, worker의 파일은 별도 볼륨에 둡니다. API에는 완료 결과와 산출물 참조를 등록합니다. 등록·인증·동의한 계획의 일치·취소·연결 끊김은 M1 계약에서 확정하며 임의의 다른 작업이나 호스트 경로를 실행기에 전달하지 않습니다. 플랫폼별 실행기는 아직 구현되지 않았습니다.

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

모델 파일 획득은 HW-04가 담당합니다. 동의한 revision·파일 목록·다운로드 크기·라이선스/접근 조건을 확인하고 예상 checksum과 비교하며, 실패한 부분 다운로드를 정리하고 기존 캐시를 보존합니다. gated 모델의 인증 정보는 사용자가 관리하고 저장소·이슈·로그에 넣지 않습니다. 학습 입력은 첫 버전에서 등록된 작은 JSONL 예제로 한정하며 `text` 필드·형식·빈 데이터·허용 길이를 실행 전에 검증합니다. backend는 데이터셋 ID/revision·형식·checksum·출처/라이선스·split과 작업 참조를 저장하고 원문 데이터를 DB에 복제하지 않습니다.

## 플랫폼별 실행·검증 계약

| 항목 | CPU | Apple Silicon / MLX | NVIDIA / CUDA |
| --- | --- | --- | --- |
| 실행 형태 | 호스트 네이티브 llama.cpp, GGUF 추론 | macOS 네이티브 MLX-LM, MLX 모델 | Linux 우선·WSL2 별도 검증, 선택형 worker; llama.cpp 추론 / PEFT 학습 |
| 환경 준비 | OS/아키텍처에 맞는 바이너리·빌드 옵션·checksum 고정 | macOS/칩 지원 확인, Python 격리 환경·MLX-LM 버전 고정 | 드라이버·Container Toolkit 호환 확인, 이미지·GPU 예약·`cuda` profile 고정 |
| 자원 판정 | 가용 RAM·context·thread·디스크 | 통합 메모리·context·batch; RAM+VRAM 중복 합산 금지 | 가용 VRAM·context·batch·지원 연산/양자화; 드라이버와 라이브러리 구분 |
| 실제 확인 | 소형 모델 로딩·생성·취소·재실행 | 작은 연산·추론, 지원 시 LoRA/양자화 LoRA와 adapter 재로딩 | GPU 전달·연산·추론, 지원 시 LoRA/QLoRA와 adapter 재로딩 |
| 실패·복구 | 메모리/디스크 부족·형식 오류·부분 설치 정리 | 미지원 버전/형식·메모리 부족·패키지 충돌 복구 | 드라이버/컨테이너 접근·양자화 지원·VRAM 부족 복구 |

CPU 소형 모델 추론을 최소 완료 경로로 두고, 확보한 Apple/NVIDIA 장비는 M1에서 정한 지원 조합을 검증합니다. 실제 실행하지 않은 조합은 `NOT_TESTED`로 남기고, 추론 성공을 학습 성공으로 기록하지 않습니다. 설치 계획·용량·권한·변경 내용·복구 절차를 확인받은 후 실행하며, 세 환경의 로그·버전·설정·실측 결과를 같은 증적 형식으로 제공합니다.

플랫폼별 유의점은 각각 다음과 같습니다.

- **CPU:** GGUF 모델·양자화와 선택한 llama.cpp build의 호환성을 확인합니다. GPU 없는 환경에서 로컬 추론 경로를 검증합니다. [llama.cpp 공식 프로젝트](https://github.com/ggml-org/llama.cpp)
- **Apple Silicon:** 이 프로젝트의 MLX 경로는 macOS 네이티브를 대상으로 합니다. Docker Linux VM 감지를 Mac Metal 증거로 쓰지 않고, MLX 양자화 LoRA와 PEFT/bitsandbytes 조합을 동일하게 취급하지 않습니다. [MLX 설치](https://ml-explore.github.io/mlx/build/html/install.html), [MLX-LM](https://github.com/ml-explore/mlx-lm)
- **NVIDIA:** 호스트 드라이버와 이미지 라이브러리의 호환성을 확인합니다. `nvidia-smi` CUDA/UMD 표시는 설치 Toolkit 버전과 구분하고, Windows는 WSL2 + Docker Desktop 경로를 별도 검증합니다. [Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html), [Compose GPU](https://docs.docker.com/compose/how-tos/gpu-support/), [WSL2 지원](https://docs.docker.com/desktop/features/gpu/), [PEFT 양자화 학습](https://huggingface.co/docs/peft/developer_guides/quantization)
