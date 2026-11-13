# HW-02 로컬 하드웨어 감지기

설치된 **Fastfetch JSON + 선택형 메모리/GPU/runtime probe → HW-01 v0.1.0 JSON 파일**을 만듭니다. API·DB·Docker 없이 호스트에서 실행합니다. 등록·인증·heartbeat, 환경 설치, 모델 실행은 아직 포함하지 않습니다.

## 실행

Python 3.9 이상과 PATH에 있는 Fastfetch가 필요합니다. 현재 실제 검증 버전은 **Fastfetch 2.61.0**입니다. 감지기가 도구·드라이버를 자동 설치하거나 관리자 권한을 요청하지 않습니다. 다른 Fastfetch 버전의 출력은 필드 검사를 거쳐 처리하지만 장비별 지원이 검증된 것으로 간주하지 않습니다.

저장소 루트에서 macOS/Linux:

```sh
python3 -m venv agent/.venv
agent/.venv/bin/python -m pip install -e './agent[memory]'
mkdir -p artifacts/hardware
agent/.venv/bin/llm-compass-agent detect --output artifacts/hardware/report.json
```

Windows PowerShell:

```powershell
py -m venv agent/.venv
agent/.venv/Scripts/python -m pip install -e './agent[memory]'
New-Item -ItemType Directory -Force artifacts/hardware
agent/.venv/Scripts/llm-compass-agent detect --output artifacts/hardware/report.json
```

`memory` extra는 `psutil==7.2.2`를 설치합니다. NVIDIA 상세 조회가 필요하면 운영자가 `pip install -e './agent[memory,nvidia]'`로 `nvidia-ml-py==13.615.71`도 선택합니다. NVML 드라이버 라이브러리는 별도 전제이며, AMD SMI는 해당 OS/장치에 맞는 설치를 사용합니다. Apple Metal은 OS API입니다. 라이브러리 부재·API 미지원은 unknown으로 남기며 감지기가 설치를 수행하지 않습니다.

`python -m compass_agent detect ...`로도 실행할 수 있습니다. `--inventory-only`는 보강 probe 없이 기존 Fastfetch 수집만 수행합니다. `--fastfetch`로 설치된 실행 파일을 지정하고 `--timeout 10`으로 **각 하위 프로세스**의 제한 시간을 정합니다. 전체 제한 시간이 아니므로 최악 대기 시간은 해당 환경에서 실행하는 probe 수에 비례합니다. 기존 파일은 덮어쓰지 않으며 의도적으로 교체할 때만 `--force`를 사용합니다. 출력 디렉터리는 먼저 만들어야 합니다.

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

### 선택형 보강 probe

| 경로 | 직접 확인하는 값 | 보존하는 한계 |
| --- | --- | --- |
| CPU/OS 메모리 | psutil 7.x의 total, macOS/Windows `available`; Linux kernel `MemAvailable` | OS 가용량 추정은 할당 보장이 아님. Linux cgroup v2의 경계·모든 상위 한도를 확인할 수 있을 때만 기록; 유한 한도·v1/hybrid·숨겨진 경계·container는 `virtualization_boundary` |
| NVIDIA/NVML | 일치하는 장치의 total/free bytes·driver | API 메모리 영역을 `kind=unknown`, `scope=device`로 기록. Spark/NUMA/WDDM을 전용 VRAM으로 단정하거나 환경 RAM과 합산하지 않음 |
| AMD/AMD SMI | `amdsmi_get_gpu_memory_total(VRAM)`의 bytes·driver | VRAM API 영역의 topology는 unknown. 가용량·APU 공유 연결을 추정하지 않으며 `total-used`를 계산하지 않음. WSL 도구/API 미지원은 unknown |
| Apple/Metal | `hasUnifiedMemory`가 확인된 장치와 기존 `environment-ram`의 공유 연결 | CPU/GPU가 같은 pool ID를 사용해 중복 합산하지 않음. 권장 working set·최대 buffer 크기를 용량/가용량/할당 한도로 복사하지 않음 |
| runtime 설치 정보 | 격리된 현재 Python의 distribution metadata, 해당 환경 PATH의 버전 명령 | 다른 venv·사용자 site·`PYTHONPATH`까지 조사한 결과가 아님. 프레임워크를 import하지 않고 장치 접근·추론·LoRA·QLoRA는 모두 `NOT_TESTED` |

GPU 연결은 두 목록에서 vendor와 정제된 모델명이 정확히 하나씩 일치할 때만 수행합니다. 동명 장치 여러 개·조회 불가 handle·불일치는 index 순서로 대응하지 않고 unknown을 유지합니다. GPU architecture·장치 유형·addressable allocation limit과 Intel 상세 메모리 probe는 미확인입니다. `memory_pool_ids=[]`는 메모리 없음이 아니라 연결 관계 미확인입니다.

WSL2의 `/run/systemd/container=wsl` 표시는 일반 컨테이너의 증거로 취급하지 않습니다. marker와 WSL2 kernel을 함께 확인한 뒤에도 전체 cgroup v2 경계·상위 `memory.max` 검사를 그대로 적용합니다. 유한 한도·숨겨진 root·실제 container marker는 계속 unknown이며, 관측한 RAM은 Windows host가 아닌 WSL guest 범위입니다.

Python distribution 부재는 **격리된 현재 interpreter 범위에서만** `installed=false`입니다. PATH 명령을 못 찾은 경우는 `installed=unknown`이며 시스템 전체 미설치로 단정하지 않습니다. `nvcc`는 toolkit compiler, `vulkaninfo`는 instance API 관측으로 이름에 구분하며 실제 ML runtime/장치 실행 증거로 승격하지 않습니다. 선택 도구 부재로 종료 `2`여도 다른 관측과 유효한 보고서는 보존됩니다.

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

테스트는 플랫폼별 Fastfetch/API fixture와 실제 child extractor 코드의 격리 실행으로 Draft 2020-12 스키마(날짜·URI format 포함), 의미 검사, cgroup 경계, 동명 GPU 매칭 거부, 메모리 타입/단위, runtime 부재와 실패의 구분, 원자적 저장과 개인정보 제외를 검사합니다. 기본 설치는 표준 라이브러리만 사용하며 memory/nvidia extra는 별도 선택입니다. pytest·jsonschema·Ruff는 테스트 의존성으로 `requirements-test.txt`에 Python/OS marker와 함께 고정했습니다.

플랫폼 fixture는 Apple, Linux/Windows NVIDIA, ARM64 Spark, WSL AMD iGPU, Linux AMD dGPU, Intel, CPU-only 입력을 포함합니다. **fixture 성공은 실제 GPU/드라이버 검증이 아닙니다.** [M5 Max 기록](../docs/evidence/hw02/M5_MAX.ko.md)과 [Spark·WSL2 기록](../docs/evidence/hw02/REMOTE.ko.md)에 revision별 결과를 분리했습니다. 2026-11-11 KST에는 두 원격 장비에서 가용 RAM, 실제 CLI 3회, 네 종류 오류 smoke 및 각각 583개 테스트를 확인했습니다. Spark의 NVML 메모리 API는 NotSupported, WSL의 AMD SMI는 미설치였으므로 GPU 메모리 조회 성공으로 기록하지 않습니다.

`agent-test.yml`은 Linux·macOS·Windows의 Python 3.13에서 감지기·HW-01 테스트와 lint를 실행하도록 구성합니다. 실제 GPU나 Fastfetch 설치가 없는 runner에서도 fixture/오류 테스트가 돌아갑니다. 실제 GPU 감지 smoke와 모델 추론/학습 smoke는 별도 증거입니다.

### Windows `WIN32_NT` OS 판정 보정

[#37의 Windows 실장비 제보](https://github.com/eouya2/local-llm-compass/pull/37#issuecomment-6785243898)에 따라 `Kernel.name="WIN32_NT"`를 Windows로 인식합니다. `OS.id="Windows 11"`·`idLike="Windows"`·`name="Windows"` 조합에서도 OS fact의 근거는 `fastfetch-kernel`입니다. 문자열 접두사나 CPU/GPU 제조사로 OS를 추정하지 않으며 알 수 없는 kernel 이름은 계속 unknown으로 남깁니다.

제보된 Ryzen 7 7800X3D + AMD Radeon Graphics + RTX 4080 SUPER는 **한 보고서 안의 CPU와 두 GPU**로 보존합니다. 제보 필드를 재구성한 합성 회귀 입력으로 OS/출처·두 GPU vendor·미확인 allocation limit 보존을 검사했습니다. 이는 해당 Windows 장비의 수정 후 실측이 아니며, VRAM·추론 성공 증거로 사용하지 않습니다.

보정 후 로컬 `agent/tests tests`는 **585 passed, 69 subtests passed**, Ruff 통과했습니다. 재구성 Windows 입력을 실제 `detect --inventory-only` CLI에 전달해 exit 0·`os=windows`를 확인했고, 실제 M5의 같은 명령도 exit 0·`os=macos`였습니다. 두 결과는 HW-01 의미 검사를 통과했습니다. Windows 실장비 재검증은 제보자에게 요청합니다. 별도의 `llama-cli command_unavailable` 오류는 OS 판정과 독립적이며, runtime 설치나 실행 성공으로 바꾸지 않습니다.


## 이후 연결

HW-01은 역할 리뷰 후 #35로 develop에 병합됐으며 #12는 완료했습니다. HW-02는 `feature/13-local-hardware-detector` / #37에서 보강합니다. #13 전체 완료에는 새 probe의 장비별 실측과 BE 계약에 따른 등록·인증·heartbeat·disconnect/lifecycle 연결이 남습니다. 설치 계획·실행 검증은 HW-03 이후 작업이며, 설치 정보를 모델 실행 가능 판정으로 대신하지 않습니다.

## 변환 근거

Fastfetch **2.61.0 tag**의 [고정 stdin 설정 처리](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/fastfetch.c), [CPU JSON](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/modules/cpu/cpu.c), [메모리 JSON](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/modules/memory/memory.c), [GPU 설정](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/modules/gpu/gpu.c)을 기준으로 구현했습니다. [Apple Metal 수집](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/detection/gpu/gpu_apple.m), [Linux GPU 수집](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/detection/gpu/gpu_linux.c), [WSL GPU 수집](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/detection/gpu/gpu_wsl.c)의 값 의미와 부분 실패 때문에 GPU 메모리·완전한 장치 열거를 확정하지 않습니다. [Linux 메모리 수집](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/src/detection/memory/memory_linux.c)은 cgroup 자원 한도의 별도 측정을 대신하지 않습니다.
