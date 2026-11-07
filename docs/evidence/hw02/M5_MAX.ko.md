# HW-02 — M5 Max 로컬 감지 실측

검증일: **2026-11-07 UTC**. 이 문서와 함께 추가한 `agent/` 구현에서 실행했습니다. 감지 소스 파일별 SHA-256, 실제 시각·보고서 ID·검사 결과는 [validation.json](validation.json)에 남겼습니다. 동적 값은 해당 관측 시점의 값이며 현재 자원 예산으로 재사용하지 않습니다.

## 실행 범위

- Fastfetch **2.61.0 (aarch64)**, Python **3.12.13**의 설치된 CLI로 3회 연속 수집.
- macOS 기본 Python **3.9.6**에서도 `PYTHONPATH=agent/src python3 -m compass_agent detect ...`로 정상 저장 확인.
- `--config - --format json` + 프로젝트 소유의 OS/Kernel/CPU/Memory/GPU 설정 사용. Docker·관리자 권한·패키지/드라이버 자동 설치·원격 접속·모델 다운로드 없음.
- [Fastfetch 선택 필드](fastfetch-selected.json), [정규화한 HW-01 보고서](m5-max-report.json), [검사 기록](validation.json)을 분리. 전체 kernel build 문자열·deviceId·사용자 경로 등은 보관하지 않음.

## 실제 결과

| 항목 | 관측값 |
| --- | --- |
| OS / kernel | macOS 27.2 / Darwin 27.2.0 |
| CPU architecture | `arm64` → `aarch64` |
| CPU | Apple M5 Max, physical 18 / logical 18 |
| 현재 환경이 조회한 RAM | `137438953472` bytes = **128 GiB** |
| GPU | vendor `apple`, 모델 Apple M5 Max |
| GPU driver | `com.apple.AGXG17X 362.5.1` |
| GPU 열거 | `partial`: 장치 확인, 전체 장치 목록의 완전성은 미확정 |
| 수집 오류 | 3회 모두 `errors=[]`, CLI 종료 0 |

별도 `sysctl -n hw.memsize hw.physicalcpu hw.logicalcpu`의 `137438953472 / 18 / 18`과 RAM·코어 수가 일치했습니다. 두 도구가 같은 OS 정보를 사용할 수 있으므로 독립 센서 두 개의 확인이라고 주장하지 않습니다.

Fastfetch의 Metal `shared.total=115448725504`는 **권장 working set**에 해당할 수 있어 HW-01 RAM·가용 메모리·GPU 할당 한도로 복사하지 않았습니다. CPU와 GPU 메모리 관계도 별도 probe 전에는 연결하지 않습니다. 이 구현에서 가용 RAM·GPU VRAM·할당 한도·물리 host 정보·native 여부·runtime 설치/실행 상태는 아직 미확인입니다.

## 검증 결과

- 세 보고서 모두 JSON Schema Draft 2020-12 검사 통과. `date-time`·`uri` format checker 활성화.
- 세 보고서 모두 HW-01 의미 검사 통과: 출처·시각·scope·메모리·ID 참조·오류 경로.
- 보고서 ID와 관측 시각을 제외한 정규화 값이 3회 모두 동일.
- 저장값을 Fastfetch 선택 필드와 대조하고, serial·deviceId·사용자 경로·전체 kernel build 문자열이 보고서에 없는지 검사.
- 로컬 전체 테스트 **292개 통과**: 감지기 258개 + 기존 계약/의존성 34개. Ruff 통과.

재현 명령(저장소 루트):

```sh
mkdir -p artifacts/hardware
agent/.venv/bin/llm-compass-agent detect --output artifacts/hardware/m5-max.json
agent/.venv/bin/python tools/check_hardware_semantics.py artifacts/hardware/m5-max.json
agent/.venv/bin/python -m pytest agent/tests tests -q
agent/.venv/bin/python -m ruff check agent/src agent/tests
```

## GitHub Actions

[Agent tests 실행 기록](https://github.com/eouya2/local-llm-compass/actions/runs/42383788972)에서 구현 커밋 `2283a4f724c21a14f5d967f66528d0e7850f68b4`를 검증했습니다. Python 3.13의 Ubuntu·macOS·Windows에서 **각각 286개 테스트 + Ruff 통과**, OS별 JUnit artifact 업로드를 확인했습니다. CI는 감지기 258개 + HW-01 계약 28개를 실행합니다. 로컬 292개에는 Issue 의존성 검사 6개도 포함됩니다. 실제 GPU 없는 runner의 fixture 테스트이며 Workflow는 1종입니다.

## 아직 증명하지 않은 것

이 M5 Max 검증 당시 DGX Spark·x86_64 WSL·일반 NVIDIA/AMD/Intel의 **실제 장비** 감지는 `NOT_TESTED`였습니다. DGX Spark와 WSL2+AMD는 이후 2026-11-08 [별도 원격 검증](REMOTE.ko.md)에서 실제 감지를 확인했습니다. 일반 NVIDIA dGPU·AMD dGPU·Intel 실측은 여전히 후속입니다. 이 환경들의 합성 fixture 테스트와 구분합니다. CUDA·Metal·MLX·ROCm 장치 접근이나 추론·LoRA·QLoRA, API/DB 저장, 인증·lifecycle·Docker 통합도 이 실측의 범위가 아닙니다. 따라서 HW-02 전체 Issue는 닫지 않습니다.

이 문서는 M5 Max 관측 기록을 유지합니다. 후속 원격 검증의 정제 보고서·버전·OS/kernel/driver 대조는 [별도 기록](REMOTE.ko.md)을 따릅니다.
