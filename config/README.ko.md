# 서버 설정 파일

## `rec08-cpu-inputs.demo.json`

백엔드가 `REC08_CPU_INPUTS`로 읽는 `rec08-cpu-inputs-v1` 파일입니다(`backend/RECOMMENDATIONS.md`, `backend/recommendation_adapter.py`의 `CPUInputs`). compose는 이 파일을 api 컨테이너의 `/etc/compass/rec08-cpu-inputs.json`에 읽기 전용으로 마운트합니다. 다른 파일을 쓰려면 `.env`에 `REC08_CPU_INPUTS_FILE=경로`를 지정합니다.

**직접 고치지 않습니다.** HW-05 실측 증적으로부터 생성합니다.

```bash
python3 tools/build_rec08_cpu_inputs.py \
  --spec docs/evidence/hw05/rec08-targets.json \
  --output config/rec08-cpu-inputs.demo.json
```

### 어떤 장비에 적용되나

option은 **CPU 모델이 아니라 실행 플랫폼 단위**입니다(`cpu_model` 없음). 지원 플랫폼의 어떤 장비든 보고서의 관측 가용 메모리에서 `reserved_bytes`를 뺀 예산 안에 들어가는 모델이 후보가 됩니다. 메모리가 많은 장비일수록 큰 모델을 받습니다.

| REC-06 플랫폼 | 대상 | 런타임 |
| --- | --- | --- |
| `cpu-apple` | macOS arm64 (Apple Silicon) | llama.cpp b12110 macOS arm64 |
| `cpu-linux-aarch64` | Linux arm64 (예: DGX Spark) | b12110 Ubuntu arm64 |
| `cpu-linux` | Linux x86_64 | b12110 Ubuntu x64 |
| `cpu-wsl` | Windows의 WSL2 (x86_64) | b12110 Ubuntu x64 |

Windows 네이티브는 HW-04 실행기가 지원하지 않아 option이 없습니다(REC-06 `cpu-windows` 조건). Windows 사용자는 WSL2에서 agent를 실행합니다. 컨테이너 안의 agent는 어댑터가 막습니다.

### 값의 출처

| 값 | 출처 |
| --- | --- |
| 포함 조건 | 모든 표본이 종료 코드 0이고, llama가 보고한 `n_ctx`가 요청 문맥과 같고, 토큰을 생성한 측정만 사용 |
| `memory_bytes` | 같은 아키텍처에서 측정한 최대 피크 RSS × 1.2를 0.5 GiB 단위로 올림(**휴리스틱**). 같은 아키텍처 측정이 없으면 다른 아키텍처의 최댓값을 쓰고 `memory_confidence: low` |
| `model_*` | 측정 파일 sha256과 `backend/examples/demo-models.json`의 `checksum` 대조 |
| `runtime_checksum` | `contracts/runtime-profiles.json`의 플랫폼 CPU 프로필. 측정에 쓴 런타임이 프로필과 다르면 생성 실패 |
| `max_context_tokens` | 그 모델로 측정한 가장 큰 문맥(모델의 학습 문맥이 아님) |
| `quality_rank` / `speed_rank` | 파일이 큰 순 / 작은 순 |
| `platform_conditions` | REC-06 `<플랫폼>-inference` 행의 조건 전부. 근거는 런타임 실행 증적(HW-04), 작업 E2E, 런타임 프로필, 해당 측정 |
| `collected` / `expires` | 측정 기록 시각의 UTC 날짜 / `valid_days` 이후 |
| `reserved_bytes` | 모든 host에 같은 값 적용(OS·다른 앱 여유) |

측정 장비: [`docs/evidence/hw05/MODEL_MATRIX.ko.md`](../docs/evidence/hw05/MODEL_MATRIX.ko.md).
