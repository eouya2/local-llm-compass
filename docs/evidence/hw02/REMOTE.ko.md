# HW-01·HW-02 — DGX Spark·WSL 실기기 검증

첫 검증일: **2026-11-08 KST**. 아래 초기 기록은 Fastfetch-only 구현의 실측입니다. 최신 메모리·runtime 보강과 WSL2 수정 검증은 하단 **2026-11-11 KST** 절에서 revision별로 구분합니다.

HW-01 #35/#12는 후속 역할 리뷰를 거쳐 완료됐습니다. HW-02는 실제 로컬 감지와 실패 처리를 검증했지만 GPU 메모리 조회 성공·모델 실행·등록/인증/lifecycle은 별도 남은 범위입니다.

## 검증 대상과 실행 방법

- HW-01 PR #35 head: `43b2fb96ef5affa0a590fc1d2dd11c9421510ebc`.
- 실행한 HW-02 checkout: `ece2608`. 해당 checkout의 HW-01 schema·의미 검사기·계약 테스트는 HW-01 PR과 동일함을 diff 및 SHA-256으로 확인했습니다.
- 두 장비 모두 Fastfetch가 미설치 상태였습니다. [공식 2.61.0 릴리스](https://github.com/fastfetch-cli/fastfetch/releases/tag/2.61.0)의 ARM64/x86_64 바이너리를 검증용 임시 디렉터리에서 실행했습니다. 공개된 archive digest 및 업로드한 실행 파일의 SHA-256을 대조했습니다.
- Python: Spark **3.12.15**, WSL **3.10.12**. 테스트 의존성은 임시 venv에 `agent/requirements-test.txt` 기준으로 설치했습니다.
- 테스트 후 원격 소스·venv·Fastfetch·산출물을 담은 임시 디렉터리를 삭제하고 검증용 SSH 연결을 종료했습니다. 정제 결과만 저장소에 보존합니다.

실행한 핵심 명령은 다음과 같습니다. `<temporary-fastfetch>`는 임시 디렉터리의 공식 실행 파일이며 제품이 자동으로 설치한 도구가 아닙니다.

```sh
PYTHONPATH=agent/src python -m compass_agent detect \
  --fastfetch <temporary-fastfetch> --output report.json --timeout 10
python -m pytest agent/tests tests -q --junitxml=unit-tests.xml
python -m ruff check agent/src agent/tests
python tools/render_issue_dependencies.py --check
```

## 관측값

| 항목 | DGX Spark | x86_64 WSL |
| --- | --- | --- |
| 관찰 OS | Ubuntu 24.04 | Ubuntu 22.04 guest |
| kernel | `7.0.0-1019-nvidia` | `6.18.33.1-microsoft-standard-WSL2` |
| architecture | `aarch64` | `x86_64` |
| CPU | Cortex-A725 / Cortex-X925 혼합 | AMD Ryzen 7 8745HS |
| physical / logical cores | 20 / 20 | 8 / 16 |
| OS가 조회한 RAM | `130594070528` bytes, 약 **121.63 GiB** | `13490618368` bytes, 약 **12.56 GiB** |
| GPU | NVIDIA GB10 | AMD Radeon 780M Graphics |
| driver | `615.71.09` (Fastfetch에는 설명 접두사 포함) | `32.0.23017.1001` |
| 실행 경계 판정 | positive VM/container 근거가 없어 `unknown` 유지 | `wsl`, 세대 `2` |

RAM은 `/proc/meminfo`의 MemTotal과 일치했습니다. Spark의 제품 사양상 메모리와 OS가 조회한 총량, WSL guest RAM과 Windows 물리 host RAM을 서로 대체하지 않습니다.

Spark GPU 이름·driver는 `nvidia-smi --query-gpu=name,driver_version --format=csv,noheader`와, WSL GPU 이름·driver는 Windows `Get-CimInstance Win32_VideoController`의 해당 두 필드와 일치했습니다. 호스트 조회 결과는 별도 대조 증거로만 남기고 guest 보고서의 물리 host 필드를 채우지 않았습니다. 두 도구가 같은 하위 API를 사용할 수 있으므로 독립 센서의 중복 실측이라고 주장하지 않습니다.

Spark에서는 `lscpu --parse=CORE,SOCKET`의 고유 쌍만 세면 10개가 나왔습니다. CPU 유형별 출력과 `/sys/devices/system/cpu/cpu*/topology/`를 추가 확인한 결과 **고유 package/core 쌍 20개, 각각 단일 thread sibling 그룹 20개**로 Fastfetch의 20 physical cores와 일치했습니다. 이 장비에서 단순 lscpu 투영값만으로 코어 수를 덮어쓰지 않습니다.

## 검증 결과

| 검사 | Spark | WSL |
| --- | --- | --- |
| 실제 CLI 3회 실행 | 종료 0, `errors=[]` | 종료 0, `errors=[]` |
| 정규화 값 반복 안정성 | ID·시각 외 동일 | ID·시각 외 동일 |
| 전체 단위 테스트 | **292 passed**, 실패·스킵 0 | **292 passed**, 실패·스킵 0 |
| HW-01 계약 28개 + 의존성 6개 | 위 292개에 포함, 통과 | 위 292개에 포함, 통과 |
| HW-02 감지기 258개 | 위 292개에 포함, 통과 | 위 292개에 포함, 통과 |
| schema + 활성 date-time/URI format + 의미 검사 | 기존 예제 3개 + 실제 보고서 3개 + 오류 보고서 4개 통과 | 동일 10건 통과 |
| Ruff / Issue 의존성 최신성 | 통과 | 통과 |
| 실제 오류 smoke | 명령 없음·실행 권한 거부·timeout·잘못된 JSON 모두 종료 2 + 유효한 오류 보고서 | 동일 |
| 출처·소스 해시·민감정보 제외 | 통과 | 통과 |

권한 거부·timeout·잘못된 JSON은 임시 테스트 실행 파일로 재현했습니다. 실패한 감지는 0·GPU 없음·미지원으로 변환되지 않았습니다. GPU 목록은 성공 시에도 `partial`, 미확인 가용량·GPU 할당 한도는 `unknown`, runtime 실행 결과는 미검증 상태를 유지했습니다.

## 저장한 증거

| 대상 | HW-01 보고서 | 정제 Fastfetch 입력 | 검증·출처·해시 |
| --- | --- | --- | --- |
| Spark | [report](remote/spark-report.json) | [selected input](remote/spark-fastfetch-selected.json) | [validation](remote/spark-validation.json) |
| WSL | [report](remote/wsl-report.json) | [selected input](remote/wsl-fastfetch-selected.json) | [validation](remote/wsl-validation.json) |

3회 중 마지막 보고서를 보존하며 3회의 ID·안정성 결과는 validation에 기록합니다. 원시 hostname·IP·사용자 경로·deviceId·serial은 공개 증적에 넣지 않습니다. 원본 HW-01 예제 3개는 당시 출처를 유지하며 새 실측값으로 덮어쓰지 않았습니다.

**미검증 범위:** GPU 전용 VRAM·공유 pool·가용 메모리 보강, Metal/CUDA/ROCm 실행 가능성, 추론·LoRA·QLoRA, agent/worker 등록·인증·heartbeat·disconnect, 전체 서비스 통합. 하드웨어 감지 성공을 이러한 기능의 완료로 확대하지 않습니다.

## 2026-11-11 KST — 메모리·runtime 보강 및 WSL2 수정 검증

실행 소스: **`58f28f74db0f00dd13b963fa1925cfad9378b6a1`**. `dbefaea` 보강에 WSL2 marker 처리 수정을 추가한 revision입니다. 원격 시스템·드라이버 설정은 바꾸지 않았으며 Fastfetch 2.61.0 공식 archive digest와 업로드 binary SHA-256을 대조하고, 고정 테스트 의존성과 psutil 7.2.2를 **임시 venv**에만 설치했습니다. Spark에는 nvidia-ml-py 13.615.71도 선택 설치했습니다.

기본 SSH 경로에서 보안키 provider를 사용할 수 없어, 설치된 OpenSSH 10.6p1의 internal FIDO provider로 전환해 두 호스트 모두 YubiKey user presence와 공개키 인증을 확인했습니다. 기존 host key 검증을 유지했고 SSH 설정·키를 수정하거나 비밀번호/PIN을 증적에 저장하지 않았습니다.

### WSL2 수정의 실제 전후

수정 전 WSL의 `/run/systemd/container` 값은 `wsl`이었습니다. 수집기가 파일 존재만으로 일반 container로 취급하여 RAM total/available을 `virtualization_boundary`로 숨겼습니다. 수정 후에는 **marker=wsl + WSL2 kernel**을 함께 확인하고, 이어서 기존 cgroup v2 전체 경계·상위 한도 검사를 그대로 거칩니다. 실제 guest RAM이 관측됐고 Windows host OS/RAM이나 AMD GPU pool로 승격되지 않았습니다.

회귀 입력에서 정상 WSL2 사례는 수정 전 실패했습니다. 수정 후 정상 WSL2와 유한 상위 한도·숨겨진 root·일반 Linux/WSL1 kernel·Docker marker·읽기 권한 거부·중첩 container의 8개 분기를 모두 통과했습니다. WSL2라는 이름만으로 경계 검사를 생략하지 않습니다.

### 관측값 — 3회 중 마지막 스냅샷

| 항목 | DGX Spark | WSL2 |
| --- | --- | --- |
| OS / architecture | Ubuntu 24.04 / aarch64 | Ubuntu 22.04 guest / x86_64 |
| kernel | `7.0.0-1025-nvidia` | `6.18.33.1-microsoft-standard-WSL2` |
| Python | 3.12.15 | 3.10.12 |
| 환경 RAM total bytes | 130593935360 | 13490618368 |
| 환경 RAM available bytes | 128134819840 | 9500098560 |
| GPU / driver | NVIDIA GB10 / 615.71.09 | AMD Radeon 780M / 32.0.23017.1001 |
| GPU 메모리 상세 | NVML 직접 호출 `NVMLError_NotSupported`; pool 연결 미확인 | AMD SMI 미설치; pool 연결 미확인 |
| 기본 보강 CLI | 3회 모두 exit2, unknown/오류 보고서 정상 저장 | 동일 |
| inventory-only | exit0 | exit0 |

RAM total은 `/proc/meminfo`와 일치했고 available은 Linux kernel MemAvailable을 사용합니다. 가용량은 시간에 따라 변하므로 3회 동일함을 요구하거나 현재 예산으로 재사용하지 않습니다. 대신 CPU/GPU 식별·scope·총량·runtime 설치 관측의 반복 안정성을 확인했습니다.

Spark의 NVML 이름·driver 조회는 성공했지만 메모리 API가 지원되지 않았습니다. 이를 GPU 없음·0 VRAM·모델 미지원으로 바꾸지 않았으며, 일반 NVIDIA dGPU의 메모리 조회 성공을 증명하지도 않습니다. WSL에서는 AMD SMI가 없었으므로 AMD 하드웨어 자체가 미지원이라고 판정하지 않습니다. 두 환경 모두 llama-cli 및 관련 toolkit/instance 명령 부재도 unknown으로 기록했습니다.

runtime metadata는 **검증용 격리 venv**의 설치 상태입니다. 다른 Python 환경이나 시스템 전체의 프레임워크 미설치를 주장하지 않으며, NVML 관리 API 조회를 CUDA 작업의 device_access 성공으로 취급하지 않습니다.

### 검증

| 검사 | Spark | WSL2 |
| --- | --- | --- |
| `pytest agent/tests tests -q` | **583 passed**, 오류·실패·스킵 0 | **583 passed**, 오류·실패·스킵 0 |
| Ruff 0.14.4 / HW-01 예제 의미 검사 / Issue 의존성 검사 | 통과 | 통과 |
| 실제 수집 3 + baseline 1 + 오류 보고서 4 | 8개 schema/활성 format/의미 검사 통과 | 동일 |
| 실제 오류 smoke | 명령 부재·권한 거부·timeout·잘못된 JSON → exit2/원인별 unknown | 동일 |
| 소스·binary SHA-256 / 민감정보 제외 | 통과 | 통과 |

macOS 로컬 통합 `agent/tests tests recommendation/tests`는 **591 passed +89 subtests**였고 M5 Max 실제 CLI도 다시 통과했습니다. 원격 583개에는 recommendation 테스트가 포함되지 않으므로 검사 수를 혼동하지 않습니다.

### 정제 증거와 정리

| 장비 | 최종 HW-01 보고서 | 버전·3회 결과·오류·해시·경계 근거 |
| --- | --- | --- |
| Spark | [enriched report](remote/spark-enriched-report.json) | [validation](remote/spark-enriched-validation.json) |
| WSL2 | [enriched report](remote/wsl-enriched-report.json) | [validation](remote/wsl-enriched-validation.json) |

최종 JSON을 회수한 뒤 두 원격 임시 소스·venv·Fastfetch·출력 폴더를 삭제하고 부재를 확인했습니다. 검증용 SSH master 연결도 종료했습니다. 실제 GPU 메모리 조회 성공, 일반 NVIDIA/AMD dGPU·Intel·다중 GPU·native Windows, 모델 추론/LoRA/QLoRA와 인증·lifecycle·Compose 통합은 여전히 미검증이므로 #13 전체를 닫지 않습니다.
