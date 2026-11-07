# HW-01·HW-02 — DGX Spark·WSL 실기기 검증

검증일: **2026-11-08 KST**. 사용자가 제공한 `ssh spark`, `ssh wsl` 접속으로 두 장비에서 직접 수집했습니다. 기존 합성 fixture와 구분되는 실측 자료입니다.

**결과: 두 장비 모두 HW-01 계약 검사와 HW-02 로컬 감지·저장·오류 처리가 통과했습니다.** 제품 코드 수정은 필요하지 않았습니다. HW-01 팀원 리뷰와 HW-02 vendor별 메모리 보강·등록/인증/lifecycle은 별도 남은 작업입니다.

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
