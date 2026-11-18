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

| REC-06 플랫폼 | 대상 | 런타임 (option `backend`) |
| --- | --- | --- |
| `apple-metal` | macOS arm64 Apple GPU | mlx-lm 0.32.2 (`mlx`), llama.cpp b12110 Metal (`metal`) |
| `nvidia-spark` | Linux arm64 NVIDIA GB10 (통합 메모리) | llama.cpp b12110 CUDA 13 arm64 (`cuda`) |
| `nvidia-linux` / `nvidia-wsl` | Linux·WSL2 x86_64 NVIDIA 외장 GPU | llama.cpp b12110 CUDA 13/12 x64 (`cuda`) |
| `cpu-apple` | macOS arm64 (Apple Silicon) | llama.cpp b12110 macOS arm64 |
| `cpu-linux-aarch64` | Linux arm64 (예: DGX Spark) | b12110 Ubuntu arm64 |
| `cpu-linux` | Linux x86_64 | b12110 Ubuntu x64 |
| `cpu-wsl` | Windows의 WSL2 (x86_64) | b12110 Ubuntu x64 |

서버는 GPU 대상(MLX → Metal → CUDA)을 먼저, CPU 대상을 마지막에 평가합니다. 같은 장비·프롬프트·생성 토큰 수의 HW-05 실측이 있으면 speed 우선순위는 엔진 사이에서도 실제 tok/s 순이며, quality는 같은 모델·문맥에서 더 빠른 실측 엔진을 먼저 둡니다. 비교 근거가 없을 때만 MLX를 우선하므로 MLX가 항상 빠르다고 단정하지 않습니다.

Windows 네이티브는 HW-04 실행기가 지원하지 않아 option이 없습니다(REC-06 `cpu-windows` 조건). Windows 사용자는 WSL2에서 agent를 실행합니다. 컨테이너 안의 agent는 어댑터가 막습니다.

### 값의 출처

| 값 | 출처 |
| --- | --- |
| 포함 조건 | 모든 표본이 종료 코드 0이고, llama가 보고한 `n_ctx`가 요청 문맥과 같고, 토큰을 생성한 측정만 사용 |
| `memory_bytes` | 같은 아키텍처에서 측정한 최대 필요량 × 1.2를 0.5 GiB 단위로 올림(**휴리스틱**). 필요량은 CPU는 피크 RSS, 통합 메모리 GPU는 RSS(MLX는 RSS와 MLX 피크 중 큰 값) + GPU 장치 버퍼, 외장 GPU는 CUDA 장치 버퍼 + 512 MiB. mlx-lm은 KV를 처리한 토큰만큼만 잡으므로 MLX는 문맥 전체의 KV(모델별 토큰당 바이트 × 문맥)를 더함. 같은 아키텍처·메모리 모델 측정이 없으면 다른 장비 값을 쓰고 `memory_confidence: low` |
| 긴 문맥(16384, 32768) | 그 장비 계열이 측정한 문맥이면 위와 같음. 측정하지 않은 문맥은 그 아래 가장 큰 측정 문맥의 필요량 + 늘어난 토큰 수 × KV 바이트/토큰(모델의 고정된 config.json: 2 × 레이어 × KV 헤드 × head_dim × 2바이트, draft 모델 포함, `docs/evidence/hw05/KV_BYTES_PER_TOKEN.json`)으로 외삽하고 `memory_confidence: low`. `speed`는 외삽 출발점인 같은 장비 계열 측정값을 유지하고, 다른 계열 값을 빌린 경우에는 없음 |
| `model_*` | 측정 파일 sha256과 `backend/examples/demo-models.json`의 `checksum` 대조. spec의 `excluded_models`(도구 모델 id, 제품에서 뺀 모델)는 건너뛰고, 그 밖의 카탈로그에 없는 모델은 생성 실패 |
| `runtime_checksum` | `contracts/runtime-profiles.json`에서 그 플랫폼·`backend`의 프로필. 측정에 쓴 런타임이 프로필과 다르면 생성 실패 |
| `max_context_tokens` | spec의 `max_context_tokens`(Qwen3 기본 문맥 32768, 모델 카드). spec에 없으면 그 모델로 측정한 가장 큰 문맥 |
| `quality_rank` / `speed_rank` | 파일이 큰 순 / 작은 순. 실측이 아닌 정책 순위 |
| `speed` | 그 플랫폼과 같은 아키텍처·메모리 모델 장비에서 잰 생성 tok/s와 비교군(장비·backend·프롬프트·토큰 수). speed 우선순위는 한 대상의 후보가 모두 같은 비교군이면 이 값으로 정렬하고, 아니면 `speed_rank`를 씀. 다른 장비 값을 빌린 option에는 없음 |
| `quality` | `tools/eval_quality.py`로 그 option의 모델 파일(GGUF 양자화 또는 MLX 스냅샷) 자체를 고정·버전 관리된 평가 세트(Global-MMLU ko+en 표본)로 우리 장비에서 잰 정답률 `score`(0~1)와 비교군, 근거 URL. 파일이 같으면 모든 플랫폼에서 같은 값. quality 우선순위는 한 대상의 후보가 모두 같은 비교군이면 score 내림차순(`measured_quality`), 하나라도 없거나 비교군이 다르면 `quality_rank`를 씀 |
| `platform_conditions` | REC-06 `<플랫폼>-inference` 행의 조건 전부. 근거는 런타임 실행 증적(HW-04), 작업 E2E, 런타임 프로필, 해당 측정 |
| `collected` / `expires` | 측정 기록 시각의 UTC 날짜 / `valid_days` 이후 |
| `reserved_bytes` | 모든 host에 같은 값 적용(OS·다른 앱 여유) |
| `speculative` | 같은 모델·문맥을 draft 있음/없음으로 모두 측정했고 draft 쪽 생성 속도가 더 빠를 때만 붙음. 메모리는 draft를 포함한 측정값. 현재는 MLX·CUDA의 Qwen3 8B/14B(draft Qwen3-0.6B)만 해당 |

### 추정식 (`estimators`, C8)

최상위 `estimators`(`version: estimate-v1`)는 같은 생성기가 같은 증적에서 맞춘 추정식이다. C6 `architecture`가 있는 실행 가능 모델의 미측정 문맥에 서버가 메모리 option을 보충한다(`backend/RECOMMENDATIONS.md`). 유효한 동일 설정의 기존 실측은 보존하며 성능 수치가 없어도 메모리 적합성을 평가한다.

| 값 | 내용 |
| --- | --- |
| `memory["<platform_id>/<backend>"]` | 전체 파일 상주량 + attention KV + hybrid recurrent state + 보정 overhead. `margin`(1.2) 후 `round_bytes`(0.5 GiB) 올림. MoE도 전체 expert 파일을 사용하며 미확인 cache layout은 추측하지 않음 |
| `speed["<platform_id>/<backend>"]` | 보정 범위의 dense·검증된 비트 설정에만 적용. MoE/hybrid·대형·미보정 FP4/IQ/Q2/Q3의 tok/s는 null |
| `quality` | 보정 범위의 dense 모델에만 로그 파라미터 추정식을 적용. 전체 파라미터 크기를 MoE 품질 실측으로 바꾸지 않음 |
| `validation` | 식마다 leave-one-model-out 오차(선택한 식과 다른 후보 식). 모든 행은 `docs/evidence/hw05/ESTIMATOR_VALIDATION.json` |

식의 형태는 leave-one-out 평균 절대 오차가 가장 작은 것을 고른다. 근거(`reference`)는 검증 보고서다. 생성 시 spec의 `architectures`(`docs/evidence/hw05/MODEL_ARCHITECTURE.json`)와 `estimator_validation`이 필요하다.

측정 장비: [`docs/evidence/hw05/MODEL_MATRIX.ko.md`](../docs/evidence/hw05/MODEL_MATRIX.ko.md).

## `model-discovery.json`

백엔드가 `MODEL_DISCOVERY_POLICY`로 읽는 Hugging Face 모델 찾기 정책(`model-discovery-policy-v1`)입니다. compose는 이 파일을 api 컨테이너의 `/etc/compass/model-discovery.json`에 읽기 전용으로 마운트합니다. 다른 파일을 쓰려면 `.env`에 `MODEL_DISCOVERY_POLICY_FILE=경로`를 지정합니다. 파일이 없거나 형식이 틀리면 검색 API가 503을 돌려줍니다.

|키|내용|
|---|---|
|`publishers`|형식별 명시적 허용 게시자. GGUF에는 검토한 NVFP4 변환 게시자 CodeFault·RecursiveSI도 포함하며 임의의 fork를 허용하지 않음|
|`licenses`|허용 라이선스 태그(apache-2.0, mit, bsd-2-clause, bsd-3-clause)|
|`quantizations`|GGUF의 검증 가능한 양자화 대안. MLX는 이름 접미사가 아니라 config와 실제 safetensors의 mode/bits/group/scale을 검증|
|`max_artifact_bytes`|모델 전체 256 GiB 상한. 런타임 archive의 48 GiB 상한과 별개이며 장비 메모리 적합성을 뜻하지 않음|
|`runtimes`|고정 llama.cpp·mlx-lm의 아키텍처, MoE·hybrid cache layout, 제외 계열과 근거 URL|

아키텍처 목록은 고정 소스에 근거하며 알려진 hybrid는 attention layer와 recurrent state를 별도로 계산합니다. 구체적인 생성·검증 절차와 분할 GGUF/NVFP4 경계는 [`backend/MODEL_DISCOVERY.md`](../backend/MODEL_DISCOVERY.md), [`backend/RECOMMENDATIONS.md`](../backend/RECOMMENDATIONS.md)를 참고합니다.

## 실시간 목적 추천과 HF 토큰 (C11/C12)

추천은 `purpose`(`chat` 기본, `coding`, `reasoning`, `docs`)와 `live_search`(기본 true)를 받습니다. 대화는 한국어·일반 대화를 합친 하나의 용도이며 새 요청에 `chat_ko`를 쓰지 않습니다. 기존 이력의 `chat_ko` 입력은 읽기 전용으로 보존하고 다시 실행할 때만 새 `chat` 요청을 만듭니다. 공식 HF API에서 실행 가능한 형식의 다운로드·인기·목적·가용 메모리별 파라미터 구간·NVFP4/MXFP4 쿼리를 검색합니다. 목록당 최대 80개, 형식당 최대 64개 허용 저장소의 제한 표본이며 양자화·게시자 대안을 하나로 줄이지 않습니다. 품질·속도 수치가 없어도 검증된 파일과 메모리 근거가 있으면 후보입니다. `live_search.status`/카운터/`message`가 제한·부분 완료·장애를 표시하며 전체 HF 최적 모델을 보장하지 않습니다.

토큰 없이 공개 모델을 검색할 수 있습니다. 필요하면 https://huggingface.co/join 에서 가입한 다음 Settings → Access Tokens(https://huggingface.co/settings/tokens) → New token → Read를 선택합니다. `.env`에 `HF_TOKEN=...`을 넣고 `docker compose up -d --force-recreate api`로 API 컨테이너를 재시작합니다. 공식 단계 확인: https://huggingface.co/docs/hub/security-tokens . 토큰은 서버의 HF 요청에만 쓰며 웹·agent에는 보내지 않습니다. 토큰이 있어도 gated·비허용 라이선스 모델은 제외합니다.

공유 수집 기한은 90초이며 검색·메타데이터·성능 자료의 상한 있는 캐시는 최대 5분 유지합니다. 개별 요청 timeout과 이미 진행 중인 요청의 마무리 때문에 응답이 기한보다 조금 늦을 수 있습니다. 완료된 모델 검증은 `partial`에서도 보존·등록하고 선택적 성능 자료 장애로 지우지 않습니다. 리더보드는 공식 archived Parquet의 revision·LFS SHA256을 검증해 DuckDB로 조회합니다(4MiB 상한, 1 thread/64MB, 확장 자동 설치·로드 없음). 점수는 출처·비교군·벤치마크 집합이 같은 범위에서만 비교합니다. 사용자 최소 문맥은 유지하면서 큰 모델의 짧은 문맥과 작은 모델의 긴 문맥을 함께 남깁니다. 상세 근거는 [`backend/RECOMMENDATIONS.md`](../backend/RECOMMENDATIONS.md)에 있습니다.
