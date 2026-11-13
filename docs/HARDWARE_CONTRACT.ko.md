# HW-01 — 하드웨어 정보 계약 v0.2.0

상태: **backend/recommendation 리뷰 반영 후 #35로 develop 병합, HW-01 #12 완료**. 이 규격을 출력하는 [HW-02 로컬 감지기](../agent/README.ko.md)는 별도 #37에서 보강합니다. 설치·모델 실행·agent lifecycle 연결은 후속 작업입니다. 사용 가능한 장비 목록으로 제품 지원 범위를 제한하지 않습니다.

- 기계가 읽는 규격: [JSON Schema](../contracts/hardware-capability.schema.json), Draft 2020-12
- 예제: [M5 Max](../contracts/examples/hardware/apple-m5-max.json), [x86_64 WSL + AMD iGPU](../contracts/examples/hardware/wsl-x86-64-amd-igpu.json), [DGX Spark](../contracts/examples/hardware/dgx-spark.json) (모두 v0.1.0), [M5 Max 실측 v0.2.0](../contracts/examples/hardware/apple-m5-max-v0.2.0.json) (저장 공간 포함)
- 다음 작업: [HW-02 #13](https://github.com/eouya2/local-llm-compass/issues/13)
- 전체 작업 연결: [33개 Issue 의존성 표](ISSUE_DEPENDENCIES.ko.md)

## 1. 프로젝트 전체의 표현 범위

| 장비/환경 | 표현할 내용 | 실행 지원 판단에서 따로 확인할 것 |
| --- | --- | --- |
| CPU 전용 | OS·x86_64/aarch64 등 아키텍처·CPU·RAM, 확인된 GPU 없음 | CPU 바이너리/명령어·모델 형식·작업별 메모리 |
| Apple Silicon | CPU/GPU가 참조하는 공유 메모리 pool, macOS·Metal 관련 정보 | MLX/llama.cpp 설치·장치 접근·추론·학습을 각각 확인 |
| 일반 NVIDIA 외장 GPU | CPU RAM과 GPU별 전용 VRAM pool을 분리, 다중 GPU 지원 | 드라이버·CUDA·framework·모델/연산·GPU별 여유 메모리 |
| DGX Spark 등 NVIDIA SoC | CPU 아키텍처와 GPU vendor를 독립 표현, ARM64·공유 메모리 | ARM64 패키지와 실제 OS/runtime, 공유 메모리 가용량 |
| AMD 내장 GPU/APU | CPU와 공유하는 영역 및 할당 제한을 표현; 모르면 연결 관계도 미확인 | 정확한 GPU/gfx target·OS·드라이버·ROCm/HIP/Vulkan 조합 |
| AMD 외장 GPU | 시스템 RAM과 GPU별 전용 VRAM 분리 | 해당 제품·OS·driver/framework 지원표와 실제 실행 |
| WSL·VM·컨테이너 | 현재 환경과 물리 호스트, 관찰 위치·접근 가능한 장치를 구분 | WSL 세대·kernel·guest 배포판·host OS/driver, GPU 전달 여부 |
| Intel·기타 GPU/새 백엔드 | vendor `intel`/`other`, backend `other`로 정보 보존 | 별도 adapter와 호환성 근거가 생길 때까지 unknown/NOT_TESTED |

실행 환경 `native_host`는 OS가 가상화되지 않았다고 직접 답한 경우에만 관측값으로 기록합니다(macOS `kern.hv_vmm_present=0`, Linux `systemd-detect-virt` → `none`). 이 응답이 없거나 실패하면 VM 신호가 없다는 사실만으로 native로 단정하지 않고 unknown으로 둡니다. container·VM 표식이 하나라도 있으면 그쪽이 우선합니다. Windows의 native 판정은 아직 구현하지 않았습니다.

3개 예제는 현재 사용 가능한 장비를 이해하기 위한 사례입니다. CPU 전용, 일반 NVIDIA dGPU, AMD iGPU/dGPU, 복수 vendor GPU는 별도의 합성 테스트로도 검사합니다. **장비를 스키마로 표현할 수 있다는 사실은 해당 장비의 LLM 추론·학습 지원 보장이 아닙니다.**

## 2. 보고서 구조

| 필드 | 의미·규칙 |
| --- | --- |
| `schema_version` | `0.2.0`(현재 감지기 출력) 또는 `0.1.0`(이전 보고서, 계속 유효). v0.2.0은 v0.1.0에 `storage`만 추가한 호환 확장이며 기존 필드의 이름·단위·의미는 동일 |
| `report_id`, `report_kind` | 장비 serial/UUID 대신 보고서용 식별자. 예제는 `example`, 실제 보고서는 `observation` |
| `created_at` | 시간대를 포함한 RFC 3339 시각, UTC `Z` 권장. 동적 메모리는 과거 관측값이므로 실행 직전 다시 수집 |
| `system` | 관찰 환경 OS/버전/kernel/배포판/CPU 아키텍처, native/WSL/VM/container, 별도 물리 host OS/버전, WSL 세대 |
| `cpu` | 모델·물리/논리 코어·참조하는 메모리 pool ID |
| `memory.environment_*` | 현재 실행 환경에서 보이는 전체/가용 메모리. 호스트 전체 용량으로 확대 해석하지 않음 |
| `memory.pools[]` | 독립 메모리 영역의 ID·종류·관찰 범위·전체/가용 bytes·출처 |
| `gpu_inventory` | 열거 상태 `complete`/`partial`/`unknown`, 장치 목록 및 열거 출처 |
| `gpu_inventory.devices[]` | vendor·모델·integrated/discrete/SoC·GPU architecture·driver·pool 참조·장치 할당 한도 |
| `runtimes[]` | library/backend 후보, 설치 여부·버전, 대상 장치, 작업별 실행 증거 |
| `storage` (v0.2.0) | 모델·런타임을 내려받을 볼륨의 전체/여유 bytes와 저장 매체(`ssd`/`hdd`). v0.1.0에는 없음 |
| `evidence[]` | 원시 serial·전체 명령 출력을 저장하지 않는 출처·관찰/기록 시각·관찰 범위·문서 URL |
| `errors[]` | 실패 코드·영향받은 필드 JSON Pointer·정제된 설명 |

수치 단위는 bytes·정수 개수로 통일합니다. `arm64`는 `aarch64`, `AMD64`는 `x86_64`로 정규화하되 probe 설명에 원문을 남길 수 있습니다. CPU 아키텍처로 GPU vendor를 추측하지 않습니다. GPU 목록과 runtime 목록은 배열이므로 복수 GPU·서로 다른 backend를 동시에 표현할 수 있습니다.

### HW-02 감지 도구 연결

공통 수집은 Fastfetch 2.61.0을 기준으로 구현했습니다. HW-02에는 psutil 7.2.2 가용 RAM, NVIDIA `nvidia-ml-py`/NVML, AMD SMI, Apple Metal 및 제한된 runtime 설치 정보 probe가 있습니다. RAM은 M5 Max·Spark·WSL2에서, Metal 공유 연결은 M5 Max에서 확인했습니다. Spark는 NVML driver 조회와 메모리 API NotSupported 처리를, WSL은 AMD SMI 부재 처리를 실측했으며 GPU 메모리 조회 성공은 미검증입니다. 아래는 직접 출력을 살펴보는 예시이며 제품 CLI는 [감지기 안내](../agent/README.ko.md)의 고정 stdin 설정을 사용합니다.

```sh
fastfetch --format json --structure GPU:Memory
```

제품 수집기는 도구 버전·자체 설정·제한 시간을 고정합니다. 사용자 설정의 장치 숨김 필터 등에 영향을 받은 빈 목록은 완전한 열거 증거가 아닙니다. 도구가 없거나 개별 값이 null이면 성공한 값만 보존하며, 알려진 원인은 `command_unavailable` 등으로, 원인이 확인되지 않은 필드 누락은 `missing_field`로 기록합니다. 감지를 위해 도구·드라이버를 자동 설치하지 않고 필요한 항목은 HW-03의 설치 계획으로 전달합니다.

| 수집 항목 | HW-01에 연결할 위치 | 변환 규칙 |
| --- | --- | --- |
| GPU 이름·vendor·driver | `gpu_inventory.devices[]`의 해당 fact | 문자열을 정규화하고 출처를 연결. 도구의 heuristic 분류를 실제 확인된 장치 유형으로 승격하지 않음 |
| 전용 메모리 total/used | 확인된 장치의 memory pool 및 정제된 증적 | API가 전체 VRAM·접근 가능한 일부·budget 중 무엇을 반환하는지 확인. 의미가 불명확하면 pool 용량은 unknown |
| 공유 메모리 정보 | 공유 pool 연결 관계와 정제된 증적 | CPU RAM과 동일 영역인지 확인. 도구별 숫자를 별도 RAM/VRAM으로 더하지 않음 |
| 명시적으로 조회한 가용 메모리 | 해당 pool의 `available_bytes` | 해당 범위의 가용량을 직접 확인한 경우만 기록. `total - used` 계산값을 관측값으로 쓰지 않음 |
| 도구 버전·API·설정·시각 | `evidence[]`의 `source`, 시각, `scope` | 현재 스키마의 출처 설명에 필요한 항목만 기록. 원시 출력 전체·serial·사용자 경로는 저장하지 않음 |

Fastfetch macOS의 `shared.total`은 Metal의 `recommendedMaxWorkingSetSize`에서 올 수 있습니다. 이는 권장 working set이므로 물리 RAM·현재 가용량·보장된 할당 한도와 구분합니다. **v0.1.0의 `addressable_memory_limit_bytes`에 이 권장값을 그대로 넣지 않습니다.** 필요하면 정제된 별도 증적에 API 이름·값·의미를 보존하고, 추천 입력으로 사용하는 방식은 backend/recommendation과 계약을 합의합니다. 일반 NVIDIA dGPU·AMD dGPU·Apple/Spark/AMD APU의 메모리 의미를 같은 공식으로 가정하지 않습니다. [Fastfetch GPU 데이터 설명](https://github.com/fastfetch-cli/fastfetch/wiki/Modules-GPU)

AMD SMI의 WSL 경로는 실험적·선택형 backend이므로 native Linux와 같은 필드가 있다고 가정하지 않습니다. 실제 도구 build·드라이버·장치에서 확인되지 않은 값은 unknown입니다. Fastfetch와 vendor probe가 같은 하위 API를 사용했다면 별도 독립 관측으로 신뢰도를 높이지 않습니다. [AMD SMI WSL 조건](https://rocm.docs.amd.com/projects/amdsmi/en/develop/how-to/amdsmi-wsl-mode.html)

HW-02는 같은 scope의 RAM total/available과 pool을 함께 갱신하며, Linux에서 cgroup 경계·상위 한도를 확정할 수 없으면 둘 다 unknown으로 둡니다. NVML total/free와 AMD VRAM total은 `kind=unknown`, `scope=device`인 API 영역으로 기록합니다. 환경 RAM과의 독립성이 확인되지 않았으므로 합산 예산으로 쓰지 않습니다. Apple의 `hasUnifiedMemory`는 기존 RAM pool을 공유 참조하며 별도 VRAM pool을 만들지 않습니다. GPU inventory는 장치가 있어도 `partial`, 비어도 `unknown`; 유형·architecture·할당 한도와 미조회 필드는 그대로 unknown입니다.

WSL2의 systemd virtualization marker `wsl`은 guest 식별자입니다. 일치하는 WSL2 kernel을 확인해도 cgroup 검사를 건너뛰지 않으며, 모든 경계·상위 한도가 확인된 경우에만 guest MemAvailable을 관측합니다. 실제 container marker·유한 한도·숨겨진 cgroup root는 여전히 unknown입니다. 이 값으로 Windows host RAM이나 AMD GPU 메모리를 채우지 않습니다.

runtime 설치 정보는 현재 격리 Python의 distribution metadata/PATH 명령 범위만 관측합니다. 설치 여부가 실행 증거가 아니므로 `device_access/inference/lora/qlora`는 모두 `NOT_TESTED`입니다. [M5 Max 실측](evidence/hw02/M5_MAX.ko.md)과 합성 API/플랫폼 fixture 검사를 구분하며, 기존 예제 3개의 출처도 그대로 유지합니다. 세부 도입·미검증 상태는 [오픈소스 기록](OPEN_SOURCE.ko.md)을 참조하세요.

### 저장 공간 (v0.2.0)

`storage.volumes[]`는 최대 2개입니다. `user_data`는 보고서를 만든 사용자의 홈 디렉터리가 있는 볼륨으로, 모델·런타임 cache가 놓이는 곳입니다. 홈과 다른 장치인 경우에만 `system` 볼륨을 추가합니다. macOS는 APFS 시스템·데이터 볼륨이 같은 컨테이너의 여유 공간을 공유하므로 `user_data` 하나만 기록합니다.

| 필드 | 출처 | 규칙 |
| --- | --- | --- |
| `total_bytes`, `available_bytes` | 격리된 자식 Python의 `shutil.disk_usage` | 경로·파일 시스템·장치 번호는 저장하지 않음. 여유 공간은 관측 시점 값이며 예약이 아니므로 `confidence=medium`; 다운로드 직전에 설치 계획이 다시 확인 |
| `medium` | 그 볼륨을 담은 장치에 OS가 붙인 플래그 | Linux는 `/sys/dev/block`에서 파티션·device-mapper(LUKS/LVM)·md를 따라 내려가 모든 하위 디스크의 `rotational`이 같을 때만, macOS는 홈 볼륨 장치의 `diskutil` `SolidState`, Windows는 홈 경로를 담은 볼륨(`GetVolumePathName` → 볼륨 GUID, 폴더 마운트 포함)의 seek-penalty 조회. 장치가 보고한 값이고 USB 브리지 등은 잘못 보고할 수 있어 `confidence=medium` |

매체는 **홈 볼륨과 실제로 대응된 장치**에서만 읽습니다. 다른 고정 SSD가 있어도 홈이 이동식 HDD에 있으면 그 HDD의 값이 기록되고, 대응을 확인할 수 없으면 unknown입니다. unknown인 경우: 네트워크 홈(NFS·SMB)·overlay·tmpfs·loop처럼 하나의 물리 장치로 대응되지 않음, SSD와 HDD에 걸친 볼륨, 플래그를 읽지 못함(`not_measured`), WSL·VM·컨테이너의 가상 디스크(`virtualization_boundary`, 실제로 WSL2의 가상 디스크는 HDD로 보고됨), 저장 공간 probe 자체가 실패함(해당 실패 코드). unknown은 HDD가 아니며, 소비자는 매체를 실행 가능 여부 판정에 쓰지 않고 로딩 시간 안내에만 사용합니다. 장치 이름·경로·serial은 자식 프로세스 밖으로 나오지 않습니다. 이 probe는 Fastfetch와 무관하므로 Fastfetch가 없어도 매체를 기록합니다.

### GPU 유형 (`device_kind`)

`integrated`/`discrete`는 **WSL에서만** 관측값으로 기록합니다. WSL의 Fastfetch는 Windows 드라이버가 알려 주는 어댑터 플래그를 읽으며(`platformApi`가 `WDDM x.y`), 그 외 Linux 경로는 PCI 정보로 추정하므로 승격하지 않습니다. 실제로 DGX Spark의 GB10 SoC는 Linux 경로에서 `Discrete`로 보고됩니다. 따라서 native Linux·Windows·macOS의 `device_kind`는 여전히 unknown이며, 공유 메모리 판정은 `memory_pool_ids`와 vendor probe 결과로 합니다.

### Fastfetch를 실행할 수 없을 때

Fastfetch가 없거나 실패하면 표준 라이브러리와 psutil만 쓰는 대체 수집으로 OS·아키텍처·CPU 모델·코어 수·RAM을 채웁니다(`evidence[].id`가 `platform-*`). CPU 모델명은 OS가 제공하는 이름(`/proc/cpuinfo`, macOS `sysctl`, Windows 레지스트리)에서 상표 기호·클럭·내장 GPU 접미사(`w/ Radeon …`)를 지운 값이고, 모델명이 없는 ARM Linux에서는 `lscpu`가 해석한 코어 클러스터 이름(예: `Cortex-X925 + Cortex-A725`)을 사용합니다. GPU 목록은 추측하지 않고 Fastfetch의 실패 코드를 unknown 이유로 남기므로 CPU 실행 경로는 계속 사용할 수 있습니다. 저장 공간(용량·매체)은 별도 probe라 영향을 받지 않습니다. `--inventory-only`에서는 대체 수집도 저장 공간 probe도 하지 않습니다.

## 3. 각 값의 상태와 출처

측정·식별 필드는 `{value, status, evidence_id, confidence, reason}` 형태입니다. `evidence_id`로 원본 종류·시각·관찰 위치를 연결합니다. ID·pool 연결·enum 분류 등 구조 필드는 그 영역의 evidence 목록과 문서 규칙으로 해석합니다.

| `status` | `value` | 필요한 출처 | 소비 규칙 |
| --- | --- | --- | --- |
| `observed` | 실제 관측값 | `local_probe`, 관찰 시각 | 관찰한 범위에서만 사용. 오래된 가용 메모리를 현재 예산으로 쓰지 않음 |
| `reported` | 사용자 제공값 | `user_report` | 장비 목록/안내에 사용 가능, 실제 설치·실행 성공으로 승격하지 않음 |
| `reference` | 제조사/공식 문서의 사양 | `vendor_documentation`, URL | 모델별 참고 사양. 해당 원격 장비의 실측값으로 사용하지 않음 |
| `synthetic` | 테스트용 값 | `fixture` | 예제/테스트 전용. 실제 `observation` 보고서에서 금지 |
| `unknown` | 반드시 `null` | 실패한 probe 또는 미수집 이유 | 0·GPU 없음·미지원으로 바꾸지 않음. confidence도 `unknown` |
| `not_applicable` | 반드시 `null` | 적용되지 않는 이유 | 예: macOS의 WSL 세대. 정보 누락과 구분 |

필드별 `confidence`는 출처를 대체하지 않습니다. reference가 high여도 live observation은 아닙니다. 일부 probe가 실패해도 다른 필드의 관측값은 보존하고 문제 필드만 unknown으로 둡니다.

## 4. 메모리와 가상화 규칙

1. CPU와 GPU가 같은 물리 메모리를 공유하면 **같은 pool ID를 참조**합니다. Apple Silicon과 DGX Spark를 RAM + 별도 VRAM 합으로 계산하지 않습니다.
2. 일반 dGPU의 VRAM은 별도 pool이며 CPU RAM과 GPU별 할당 예산을 구분합니다. 여러 pool 용량의 합은 한 GPU에서 실행 가능한 용량을 뜻하지 않습니다. offload·분산 기능은 추천/실행기에서 별도로 검증합니다.
3. 전체 용량, 현재 가용 용량, GPU가 할당 가능한 한도는 다른 값입니다. 한도가 없으면 `null`; 전체 RAM을 GPU의 확정 할당 한도로 복사하지 않습니다.
4. WSL guest RAM과 host RAM은 별개 관찰 범위입니다. AMD iGPU가 host RAM을 공유하더라도 guest에서 동일 영역을 쓸 수 있다고 가정하지 않습니다. 연결 관계 미확인 시 GPU `memory_pool_ids`는 빈 배열로 두고 이유를 기록합니다.
5. `gpu_inventory.devices=[]`만으로 GPU가 없다고 판단하지 않습니다. `complete`와 해당 범위의 열거 증거가 함께 있어야 **그 관찰 환경에서** 장치 없음입니다. VM/container 안의 결과를 물리 host 전체의 GPU 없음으로 확대하지 않습니다.
6. CPU·GPU가 같은 pool을 가리킬 때 ID를 중복 합산하지 않습니다. `available_bytes > total_bytes`, 음수, bytes 자리에 boolean이 오면 유효하지 않은 보고서입니다.
7. `physical_host_*`의 observed 값은 물리 호스트 범위의 probe를 요구합니다. 메모리 pool의 observed 값도 해당 pool과 같은 관찰 범위여야 하며 guest 측정치를 host 용량으로 승격할 수 없습니다.
8. 반대로 `memory.environment_*`와 runtime 설치/버전의 observed 값은 `execution_environment` 범위의 probe를 요구합니다. 호스트의 총 RAM이나 설치된 패키지를 컨테이너에 보이는 자원·설치 상태로 복사하지 않습니다. 네이티브 환경에서도 현재 실행 환경의 관측임을 명시합니다.

## 5. 런타임과 실행 결과

backend는 `cpu`, `metal`, `cuda`, `rocm`, `vulkan`, `directml`, `other`를 표현합니다. 이 enum은 backend를 이미 설치·구현했다는 뜻이 아닙니다. 예제의 runtime 항목은 후보이며 설치/버전은 아직 unknown입니다.

`installed.value=false`는 설치 안 됨을 확인한 경우만 사용합니다. probe 자체를 하지 않았거나 실패했으면 `null`. vendor만으로 ROCm·CUDA 지원 또는 미지원을 결정하지 않습니다.

`execution`은 `device_access`, `inference`, `lora`, `qlora` 각각에 대해 `NOT_TESTED`, `PASSED`, `FAILED`를 기록합니다. 실제 시각·구성 ID·증거가 있어야 실행 결과를 기록하고, 모델 작업에는 immutable model revision도 필요합니다. `evidence_id`는 보고서 내부 `evidence[]`의 실행 probe를 참조하며 실제 결과에는 `local_probe`·`execution_environment` 범위와 일치하는 관찰 시각이 필요합니다. 예제/단위 테스트에서만 fixture 증거를 허용합니다. `NOT_TESTED`에는 실행 시각·`evidence_id`·`evidence_ref`가 모두 null입니다.

모델 실행 revision은 BE 계약과 동일한 **40자리 또는 64자리 소문자 16진수**로 고정합니다. `main`, 태그, 축약 해시는 `inference/lora/qlora`의 `PASSED`와 `FAILED` 모두에서 거부합니다. `device_access`에는 모델 revision이 필요 없으며 null을 유지할 수 있습니다. 형식 검증은 해당 원격 revision의 존재나 산출물 진위를 보장하지 않습니다.

`evidence_ref`는 실행 로그/산출물 참조입니다. HW-01 검사는 보고서 내부 참조·관찰 범위·시각의 일치를 확인하며 외부 로그 파일을 내려받거나 실행 성공의 진위를 검증하지 않습니다. 실제 probe의 정확한 실행 명령·설정·대상 장치와 로그 조회/대조는 HW-05와 backend 연동에서 확인합니다. 장치 접근이나 추론 성공만으로 학습 항목을 PASSED로 바꾸지 않습니다. `unsupported`는 이 관측 상태의 대체값이 아니며 모델·작업별 추천 판정에서 근거와 함께 별도로 처리합니다.

## 6. 감지 실패 처리표

| 상황 / 코드 | 보고서 처리 | 다음 행동 |
| --- | --- | --- |
| 수집하지 않음 / `not_collected` | 해당 값 null·unknown | 필요한 probe를 HW-02에서 선택 |
| 원격 미접속 / `remote_not_connected` | 사용자 정보는 reported, 나머지는 unknown | 사용자가 접속 방법을 제공한 뒤 별도 관찰 |
| 명령 없음 / `command_unavailable` | 명령/라이브러리 부재만 기록 | 대체 probe 시도; GPU 없음으로 해석 금지 |
| 권한 부족 / `permission_denied` | 다른 성공 값 보존, 문제 필드 unknown | 필요한 최소 권한과 사용자 조치 안내 |
| 시간 초과 / `timeout` | 제한 시간 종료, 부분 결과 구분 | 제한된 재시도 또는 수동 진단 |
| 파싱 실패 / `parse_error` | 잘못된 수치 대신 unknown | 실제 출력 버전별 parser fixture 추가 |
| 필드 누락 / `missing_field` | null + 누락 경로 | 다른 출처로 보완하거나 unknown 유지 |
| VM/host 경계 불명 / `virtualization_boundary` | host 속성·pool 연결을 추측하지 않음 | 호스트 agent 또는 명시적 host probe 필요 |
| 미구현 probe / `probe_not_implemented` | 감지 구현의 한계를 기록 | 해당 장비가 미지원이라고 단정하지 않음 |
| 버전 미확인 / `version_not_checked` | runtime 설치/버전 unknown, 실행 NOT_TESTED | 버전·장치 열거를 별도 확인 |
| 용량 미실측 / `not_measured` | vendor 사양과 실측 bytes 분리 | 실제 메모리 probe 뒤 예산 계산 |
| 해당 없음 / `not_applicable` | null·not_applicable | 추가 설치/실행을 요구하지 않음 |

HW-01은 자동 설치·관리자 권한 변경·원격 접속·모델 다운로드를 하지 않습니다. 경로·serial·MAC·토큰·원시 사용자 데이터를 보고서나 오류 메시지에 넣지 않습니다.

## 7. 세 예제의 실제 근거

| 예제 | 관측/제공된 정보 | 아직 확인하지 않은 정보 |
| --- | --- | --- |
| M5 Max | 로컬 선택 probe: macOS 27.2, aarch64, M5 Max, 18 physical/logical cores, RAM 137438953472 bytes(128 GiB), Apple GPU 모델 | 가용 RAM, GPU 할당 한도, driver/runtime 버전, Metal 접근·모델 실행 |
| WSL + AMD iGPU | 사용자 제공: 원격 x86_64 WSL, AMD 내장 GPU | 정확한 GPU/gfx 모델, WSL 세대, guest/host OS 버전, RAM·공유 메모리 관계, driver·ROCm·Vulkan 및 실행 |
| DGX Spark | 사용자 제공 장비명 + 공식 ARM64/20-core/Blackwell 공유 메모리 사양 | 해당 원격 장비의 OS·실측 bytes·가용 메모리·driver/runtime·추론/학습 |

2026-11-08에는 [DGX Spark·WSL2 실측 보고서](evidence/hw02/REMOTE.ko.md)를 별도로 추가하고 같은 v0.1.0 스키마·의미 검사로 검증했습니다. 위 세 예제는 작성 당시 관측/제공/참고 출처와 v0.1.0을 유지하며, v0.1.0 보고서가 계속 유효하다는 호환성 증거로도 사용합니다. 네 번째 예제는 2026-11-13에 M5 Max에서 현재 감지기가 만든 v0.2.0 실측 보고서입니다. 같은 날 M5 Max·DGX Spark·WSL2에서 저장 공간·GPU 유형·Fastfetch 없는 경로를 실측한 요약은 [v0.2.0 감지 증적](evidence/hw02/DETECTION_V0_2_0.json)에 있습니다.

DGX Spark의 공식 128GB 표기를 측정한 bytes나 확정 GPU 가용량으로 바꾸지 않았습니다. 모든 예제의 모델 실행 상태는 NOT_TESTED입니다. 세 예제 외에도 테스트에서 CPU-only·일반 NVIDIA dGPU·AMD iGPU/dGPU·복수 vendor 구성을 생성합니다.

## 8. 검증과 인계

표준 라이브러리 검사(저장소 루트에서 실행):

```sh
python3 tools/check_hardware_semantics.py
python3 -m unittest discover -s tests -v
python3 tools/render_issue_dependencies.py --check
```

`check_hardware_semantics.py`는 참조·출처·메모리·실행 증거의 **교차 필드 규칙**을 검사합니다. JSON Schema 전체를 구현한 validator가 아닙니다. 소비자 구현에서는 Draft 2020-12 validator로 구조를 먼저 검사하고 date-time/URI format assertion을 활성화한 뒤 이 규칙을 적용합니다. `FormatChecker` 객체 생성만으로 충분하지 않으며 실제 등록된 format과 잘못된 입력의 거부를 확인해야 합니다.

초기 HW-01 검증에서는 구조·교차 필드 검사를 수행했습니다. 이후 HW-02 테스트와 M5 Max 실측은 `jsonschema`의 date-time/URI format checker를 활성화하고 잘못된 입력의 거부도 검사합니다. 아래 명령은 **구조 검사만** 수행하며 전체 검증은 `agent/README.ko.md`의 테스트·의미 검사 절차를 따릅니다. 의미 검사는 `schema_version`과 `storage`의 대응(v0.1.0에는 없어야 하고 v0.2.0에는 있어야 함), 볼륨 ID·역할 중복, 용량 범위, 증거 참조·관찰 범위 일치를 확인합니다.

`jsonschema`가 설치된 개발 환경의 구조 검증 명령:

```sh
python3 - <<'PY'
import json
from pathlib import Path
from jsonschema import Draft202012Validator
schema = json.loads(Path('contracts/hardware-capability.schema.json').read_text())
Draft202012Validator.check_schema(schema)
validator = Draft202012Validator(schema)
for path in sorted(Path('contracts/examples/hardware').glob('*.json')):
    validator.validate(json.loads(path.read_text()))
    print('PASS schema structure:', path.name)
PY
```

backend는 저장/API와 nullable 표현을, recommendation은 memory pool·관찰 시각·unknown과 작업별 판정을 검토합니다. 두 역할의 HW-01 리뷰가 반영되어 #35/#12는 완료했습니다. 이후 HW-02 보강에 대한 backend/infrastructure 리뷰와 실제 장비 증적은 별도이며, frontend는 값의 출처·상태·실패 이유를 보존합니다.

## 공식 근거

- [llama.cpp build guide](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md): CPU/Metal/CUDA/HIP/Vulkan 등은 개별 backend이며 모델·build별 검증 필요
- [MLX unified memory](https://ml-explore.github.io/mlx/build/html/usage/unified_memory.html): Apple CPU/GPU 공유 메모리
- [NVIDIA DGX Spark porting overview](https://docs.nvidia.com/dgx/dgx-spark-porting-guide/latest/overview.html): ARM64 SoC와 CPU/GPU 공유 메모리
- [AMD WSL support matrices](https://rocm.docs.amd.com/projects/radeon-ryzen/en/latest/docs/compatibility/compatibilityrad/wsl/wsl_compatibility.html): 특정 GPU·OS·driver·runtime 조합을 버전별 확인; AMD iGPU 전체를 일괄 지원/미지원 처리하지 않음
- [JSON Schema 2020-12 validation](https://json-schema.org/draft/2020-12/json-schema-validation): format assertion의 지원·활성화 여부 확인
