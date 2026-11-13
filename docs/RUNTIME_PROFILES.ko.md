# 런타임 프로필 고정 표

서버가 설치 계획의 `changes`를 만들 때 쓰는 HW 소유 고정 표입니다(D4). 서버는 런타임 URL·해시·크기를 직접 정하지 않고 이 표에서 그대로 가져옵니다.

- 데이터: [`contracts/runtime-profiles.json`](../contracts/runtime-profiles.json)
- 스키마: [`contracts/runtime-profiles.schema.json`](../contracts/runtime-profiles.schema.json) (JSON Schema Draft 2020-12)
- 검사: [`agent/tests/test_runtime_profiles.py`](../agent/tests/test_runtime_profiles.py) (`agent-test.yml`에서 실행)

## 대상

[llama.cpp b12110](https://github.com/ggml-org/llama.cpp/releases/tag/b12110)(commit `cd959bae99ff4bed22bef2604f45241c09bbb8c8`) 공식 CPU prebuilt만 담습니다. 라이선스는 MIT입니다([LICENSE](https://github.com/ggml-org/llama.cpp/blob/b12110/LICENSE)).

| 프로필 id | HW-01 `system.os` | HW-01 `system.architecture` | upstream asset |
| --- | --- | --- | --- |
| `llama-cpp-b12110-cpu-macos-aarch64` | `macos` | `aarch64` | `llama-b12110-bin-macos-arm64.tar.gz` |
| `llama-cpp-b12110-cpu-linux-x86-64` | `linux` | `x86_64` | `llama-b12110-bin-ubuntu-x64.tar.gz` |
| `llama-cpp-b12110-cpu-linux-aarch64` | `linux` | `aarch64` | `llama-b12110-bin-ubuntu-arm64.tar.gz` |

네이티브 Windows는 데모 범위 밖이라 프로필이 없습니다. WSL은 HW-01에서 `system.os = linux`이므로 Linux x86_64 프로필에 해당합니다.

## 선택 규칙

HW-01 보고서의 `system.os.value`와 `system.architecture.value`가 프로필 `platform`과 **정확히 같을 때만** 그 프로필을 고릅니다. 두 쌍은 표 안에서 유일합니다.

- 값이 `null`(unknown), `other`, `windows`, `x86`, `armv7l`이거나 표에 없는 조합이면 프로필이 없습니다. 이 경우 계획을 만들지 않고 "지원 런타임 없음"으로 처리합니다.
- 비슷한 플랫폼으로 대체하거나 기본 프로필을 고르지 않습니다. 예: OS가 unknown인 DGX Spark 예시는 `aarch64`라도 Linux 프로필로 추측하지 않습니다.

## 필드

| 필드 | 의미 |
| --- | --- |
| `id` | 안정적인 프로필 id. BE id 패턴의 부분집합(`^[a-z0-9][a-z0-9-]{0,127}$`) |
| `platform.os`, `platform.architecture` | 선택 키(HW-01 값) |
| `runtime.kind/name/version/backend` | `package` / `llama.cpp` / `b12110` / `cpu` |
| `runtime.source_revision` | release tag가 가리키는 upstream commit |
| `artifact.source` | GitHub release asset HTTPS URL |
| `artifact.checksum` | `sha256:<hex>` (GitHub asset digest와 일치) |
| `artifact.download_bytes` | 압축 파일 크기 |
| `artifact.installed_bytes` | 압축 해제 후 payload 합계 크기 |
| `artifact.format` | `tar.gz` |
| `entrypoint` | 압축 해제 루트 기준 CPU 실행 파일 상대 경로 |
| `privilege` | `user`(관리자 권한 없음, 격리 작업 공간에만 설치) |
| `description` | 동의 화면에 보일 변경 설명 |
| `license.spdx_id`, `license.url` | `MIT`, tag 고정 LICENSE URL |
| `verified[]` | 저장소에 있는 실제 실행 증적만 인용. 빈 배열은 미검증 |

필드 이름은 runner 요청(`agent/examples/cpu-smoke-b12110-*.json`)의 `runtime_artifact`와 같게 맞췄습니다.

## 계획 `changes` 항목 매핑

프로필 하나는 BE `PlanChange` 하나가 됩니다. 아래 외의 값을 서버가 만들어 넣지 않습니다.

| `PlanChange` | 프로필 |
| --- | --- |
| `kind` | `runtime.kind` |
| `name` | `runtime.name` |
| `version` | `runtime.version` |
| `download_bytes` | `artifact.download_bytes` |
| `privilege` | `privilege` |
| `description` | `description` |

`artifact.*`, `entrypoint`, `runtime.source_revision`은 계획 항목에 들어가지 않지만, 같은 프로필 id로 작업 claim 응답(D5)에 실어 agent가 내려받은 파일을 검증·실행할 때 씁니다. 테스트는 세 프로필의 매핑 결과를 agent에 고정된 BE `PlanChange` 스키마로 검증합니다.

## `verified`의 의미와 한계

각 항목은 `docs/evidence/hw04/`의 실제 기록과 runner 요청 예시를 가리킵니다. 테스트는 증적의 기록 시각, 해당 host 기록 안의 요청 경로·런타임 SHA-256·OS/아키텍처·성공 종료(`state = succeeded`, `returncode = 0`)·`execution_context`를 대조합니다.

| 프로필 | 증적 | 실행 환경 |
| --- | --- | --- |
| macOS aarch64 | `M5_MAX.json` | Apple M5 Max, 실행 환경 필드 미기록(`null`) |
| Linux x86_64 | `REMOTE_LINUX.json#/hosts/wsl2_linux_x86_64` | WSL2(`wsl`). 네이티브 Linux x86_64 실행은 미검증 |
| Linux aarch64 | `REMOTE_LINUX.json#/hosts/dgx_spark_linux_aarch64` | DGX Spark 계열 네이티브 host, CPU 경로만 |

세 기록 모두 개발자용 CPU smoke(`--device none`, GPU layer 0, upstream CI 전용 260K 모델, 16 token)입니다. 서버 동의, 모델 품질, 성능, GPU 가속 근거가 아닙니다.

## 갱신 절차

런타임 버전이나 asset을 바꿀 때는 runner 고정값(`runner_contract.py`의 `SOURCE_REVISION`·버전 상수, `agent/examples/cpu-smoke-*.json`)과 이 표를 같은 PR에서 바꿉니다. 둘이 다르거나, 예시와 프로필의 플랫폼 집합이 다르면 테스트가 실패합니다. 새 실행 증적이 없으면 `verified`는 비워 둡니다.

```bash
PYTHONUTF8=1 python -m pytest agent/tests/test_runtime_profiles.py -q
```
