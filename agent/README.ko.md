# HW-02 로컬 하드웨어 감지기

설치된 **Fastfetch의 JSON → HW-01 v0.1.0 JSON 파일**을 만드는 첫 구현입니다. API·DB·Docker 없이 호스트에서 실행합니다. 등록·인증·heartbeat, 환경 설치, 모델 실행은 아직 포함하지 않습니다.

## 실행

Python 3.9 이상과 PATH에 있는 Fastfetch가 필요합니다. 현재 실제 검증 버전은 **Fastfetch 2.61.0**입니다. 감지기가 도구·드라이버를 자동 설치하거나 관리자 권한을 요청하지 않습니다. 다른 Fastfetch 버전의 출력은 필드 검사를 거쳐 처리하지만 장비별 지원이 검증된 것으로 간주하지 않습니다.

저장소 루트에서 macOS/Linux:

```sh
python3 -m venv agent/.venv
agent/.venv/bin/python -m pip install -e ./agent
mkdir -p artifacts/hardware
agent/.venv/bin/llm-compass-agent detect --output artifacts/hardware/report.json
```

Windows PowerShell:

```powershell
py -m venv agent/.venv
agent/.venv/Scripts/python -m pip install -e ./agent
New-Item -ItemType Directory -Force artifacts/hardware
agent/.venv/Scripts/llm-compass-agent detect --output artifacts/hardware/report.json
```

`python -m compass_agent detect ...`로도 실행할 수 있습니다. `--fastfetch`로 설치된 실행 파일을 지정하고 `--timeout 10`으로 각 하위 프로세스의 제한 시간을 정합니다. 버전 조회와 실제 수집을 한 번씩 하므로 최대 대기 시간은 대략 두 배입니다. 기존 파일은 덮어쓰지 않으며 의도적으로 교체할 때만 `--force`를 사용합니다. 출력 디렉터리는 먼저 만들어야 합니다.

| 종료 코드 | 의미 |
| --- | --- |
| `0` | JSON 저장 및 수집/파싱 완료. 일부 필드의 `unknown`은 정상적인 미수집 상태일 수 있음 |
| `1` | 파일 존재·출력 디렉터리·쓰기 실패. 기존 파일은 유지 |
| `2` | 명령 부재·timeout·파싱 실패·모듈 누락 등 수집 오류. 쓸 수 있는 경로라면 오류를 담은 JSON도 저장; 잘못된 CLI 인자도 `2` |

소비자는 종료 코드 외에 각 fact의 `status`·`reason`, `errors[]`, `gpu_inventory.status`를 읽어야 합니다. 0은 모든 GPU 기능 검증이나 모델 실행 성공을 뜻하지 않습니다.

출력 파일 존재 여부를 확인하는 사전 검사도 파일 저장과 같은 오류 경계 안에서 처리합니다. 파일명 길이 초과나 디렉터리 접근 거부는 종료 코드 `1`과 일반적인 저장 실패 메시지로 반환하며, 예외의 원본 경로나 traceback은 출력하지 않습니다.

## 수집 범위와 변환

외부 프로세스는 인자 배열로 호출하며 shell을 사용하지 않습니다. stdout은 1 MiB, stderr는 64 KiB까지 수집하고 초과하면 프로세스를 종료해 `parse_error`로 기록합니다. `fastfetch --version-raw`로 버전을 확인한 뒤 `fastfetch --config - --format json`에 아래 **프로젝트 소유 설정을 stdin으로** 전달합니다. 사용자 설정 파일의 모듈·명령·GPU 숨김 필터를 읽지 않습니다. Fastfetch 2.61.0은 이전의 `--gpu-*` 모듈 옵션 대신 JSON 설정을 사용합니다.

```json
{
  "modules": [
    "OS", "Kernel", "CPU", "Memory",
    {"type": "GPU", "hideType": "none", "detectionMethod": "auto", "driverSpecific": true}
  ]
}
```

| 원본 | HW-01 결과 | 제한 |
| --- | --- | --- |
| OS·Kernel | OS, 버전, 배포판, kernel release, 정규화한 아키텍처 | 물리 host OS로 복사하지 않음; kernel 전체 build 문자열 제외 |
| CPU `cpu`, `cores.physical/logical` | CPU 모델·코어 수 | 0·음수·boolean·문자열 숫자는 오류/unknown, online과 logical을 혼용하지 않음 |
| Memory `total` | 현재 실행 환경이 조회한 RAM과 `environment-ram` pool | container 신호가 있으면 cgroup 한도 미확인으로 unknown 처리. WSL 값을 물리 host RAM으로 승격하지 않음 |
| Memory `used` | 현재 계약에는 저장하지 않음 | `total-used`를 관측된 가용 메모리로 만들지 않음 |
| GPU `vendor/name/driver` | 장치별 vendor·모델·드라이버 fact | 발견한 장치는 `partial`; 목록이 비어도 GPU 없음으로 확정하지 않음 |
| GPU `type`, `memory` | 현재 보수적으로 미확인 | heuristic 유형·전용/공유 budget을 물리 VRAM으로 승격하지 않음 |
| WSL kernel marker | `execution_context=wsl`; 명시적 WSL2 marker일 때만 세대 2 | container 신호가 있으면 현재 경계는 container, WSL kernel 정보는 유지 |
| `.dockerenv` / `.containerenv`, 알려진 DMI VM 신호 | container/VM 관찰 | 양성 신호만 사용. 부재로 native host를 단정하지 않으며 원본 DMI 문자열은 폐기 |

**가용 RAM, GPU 전용 VRAM/가용량, 공유 pool 연결, GPU architecture·할당 한도, 런타임 설치·작업 실행은 후속 probe 대상**입니다. GPU vendor만으로 메모리 구성을 추측하지 않으므로 Spark의 공유 메모리를 전용 VRAM으로 만들거나 WSL AMD GPU에 guest RAM을 연결하지 않습니다. Apple `shared.total`도 Metal 권장 working set일 수 있어 RAM·가용량·할당 한도에 복사하지 않습니다. GPU `memory_pool_ids=[]`는 메모리 없음이 아니라 연결 관계 미확인입니다. `runtimes=[]`도 runtime 없음의 증거가 아닙니다.

오류가 난 모듈만 unknown으로 남기며 다른 성공 값은 보존합니다. 미설치·권한·timeout·잘못된 JSON/자료형·필드 누락을 구분합니다. 그 밖의 명령 실패는 계약에 정의된 `not_collected`를 쓰며 임의 오류 enum을 추가하지 않습니다. 오류 원문, serial, 사용자 경로, 장치 UUID·deviceId, Host/User/Network 모듈은 보고서에 넣지 않습니다. 보고서 ID는 매번 새로 만든 식별자이며 GPU ID는 **그 보고서 안에서만** 유효합니다.

배포판 표시 이름(`OS.result.name`)에서는 `Debian GNU/Linux`처럼 이름 내부의 `/` 구두점을 보존합니다. 이 필드에서도 절대 경로, `~/`·`~user/`·`./`·`../` 경로, 여러 `/`로 이어진 경로 형태, Windows 경로·역슬래시, URI·이메일 형태의 `:`·`@`, 제어 문자는 거부합니다. 다른 텍스트 필드의 `/` 금지는 유지합니다. 단일 내부 슬래시를 가진 `vendor/name` 같은 문자열은 출처 정보 없이는 표시 이름과 상대 경로를 구분할 수 없으므로, 이 제한적인 표시 이름 허용이 모든 상대 경로의 비식별화를 보장하지는 않습니다.
경로 구성요소에 공백이 있어도 `/`가 두 개 이상이면 거부합니다. 예를 들어 `relative/private dir/device`를 OS 이름으로 보존하지 않습니다.

## 테스트와 실제 검증

```sh
agent/.venv/bin/python -m pip install -r agent/requirements-test.txt -e './agent[test]'
agent/.venv/bin/python -m pytest agent/tests tests -q
agent/.venv/bin/python -m ruff check agent/src agent/tests
agent/.venv/bin/python tools/check_hardware_semantics.py artifacts/hardware/report.json
```

테스트는 합성 Fastfetch fixture를 변환해 Draft 2020-12 스키마(날짜·URI format 포함)와 기존 의미 검사를 함께 수행합니다. 명령/파일 오류, 고정 설정, shell 비사용, 원자적 저장, 개인정보 제외, 플랫폼 경계를 검사합니다. Python 제품 코드는 표준 라이브러리만 사용하며 pytest·jsonschema·Ruff는 테스트 의존성입니다. 직접·간접 테스트 패키지는 `requirements-test.txt`에 Python/OS marker와 함께 고정했습니다.

플랫폼 fixture는 Apple, Linux/Windows NVIDIA, ARM64 Spark, WSL AMD iGPU, Linux AMD dGPU, Intel, CPU-only 입력을 포함합니다. **fixture 성공은 원격 장비 실측이 아닙니다.** 실제 M5 Max 결과와 재현 정보는 [실측 기록](../docs/evidence/hw02/M5_MAX.ko.md)에 별도로 남깁니다. 2026-11-08에는 원격 DGX Spark·x86_64 WSL2에서도 같은 CLI의 3회 수집·오류 smoke·각 292개 테스트를 완료했습니다. [원격 실측 기록](../docs/evidence/hw02/REMOTE.ko.md)을 참조하세요.

`agent-test.yml`은 Linux·macOS·Windows의 Python 3.13에서 감지기·HW-01 테스트와 lint를 실행하도록 구성합니다. 실제 GPU나 Fastfetch 설치가 없는 runner에서도 fixture/오류 테스트가 돌아갑니다. 실제 GPU 감지 smoke와 모델 추론/학습 smoke는 별도 증거입니다.

## 이후 연결

HW-01 기능 브랜치 위에 `feature/13-local-hardware-detector`를 만들었습니다. HW-01이 develop에 들어가기 전까지 이 선행 관계를 유지합니다. HW-02 전체 완료에는 vendor별 보강 probe, runtime 확인, BE-01과 합의한 agent/worker 등록·인증·heartbeat·disconnect 및 lifecycle 테스트가 남아 있습니다. 이번 작업은 이를 기다리지 않고 가능한 **로컬 수집·정규화·저장 부분**입니다.

## 변환 근거

Fastfetch **2.61.0 tag**의 [고정 stdin 설정 처리](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/fastfetch.c), [CPU JSON](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/modules/cpu/cpu.c), [메모리 JSON](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/modules/memory/memory.c), [GPU 설정](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/modules/gpu/gpu.c)을 기준으로 구현했습니다. [Apple Metal 수집](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/detection/gpu/gpu_apple.m), [Linux GPU 수집](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/detection/gpu/gpu_linux.c), [WSL GPU 수집](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/detection/gpu/gpu_wsl.c)의 값 의미와 부분 실패 때문에 GPU 메모리·완전한 장치 열거를 확정하지 않습니다. [Linux 메모리 수집](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/detection/memory/memory_linux.c)은 cgroup 자원 한도의 별도 측정을 대신하지 않습니다.
