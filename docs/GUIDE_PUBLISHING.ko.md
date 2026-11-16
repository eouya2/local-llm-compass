# 가이드 콘텐츠 발행 절차 (FE-06)

웹 가이드(`web/src/components/Guide.tsx`, `web/src/pages/GuidePage.tsx`)의 모든 안내는 **콘텐츠 키**별 revision 기록을 가진다. 기록은 `web/src/guide/publishing.ts`에 있고, 실패 코드 본문은 `web/src/guide/content.ts`의 `FAILURES`가 현재 revision이다.

## 콘텐츠 키

| 키 | 대상 | 본문 |
| --- | --- | --- |
| `section.<summary·terms·install·run·results·errors·verification>` | 가이드의 각 절 | 이 빌드의 `Guide.tsx` (기록에는 메타데이터만) |
| `config.<inference·lora·qlora>.<cpu·metal·mlx·cuda·vulkan>` | REC-07 출력의 작업 유형 × runner | `publishing.ts`의 제목·설명·다음 행동 |
| `failure.<CODE>` | 작업 결과의 실패 코드 | `content.ts` `FAILURES` (이전 revision은 `publishing.ts`) |

REC-07 runner와 키의 backend는 `cpu-native`=cpu, `metal-native`=metal, `mlx-native`=mlx, `cuda-worker`=cuda로 대응한다. runtime이 없는 후보는 엔진이 MLX(→mlx) 또는 PyTorch(→cuda)일 때만 키를 정하고, llama.cpp는 "검수된 안내 없음(NOT_TESTED)"으로 표시한다.

## revision 기록 항목

- `id`(`<키>@r<번호>`), `status`(`published`·`withdrawn`), `publishedAt`, 근거 `commit`(병합 전 변경은 "이번 변경")
- 철회: `withdrawn.at`, `withdrawn.reason`, `withdrawn.replacedBy`
- 적용 조건: OS · runner/backend · 모델 revision · 설정 버전(`config-v1`)
- 검증 표기: `verified`(실기기 실측) · `estimated`(정책·계산) · `NOT_TESTED` · `unsupported`, 각각 범위·출처 파일·근거일. `verified`에는 항상 근거일이 있다.
- 역할별 검수: `hardware`(명령·경로·버전 재현), `recommendation`(추천 용어·설정 설명). 상태는 `pending`·`approved`.
- 자동 재현 확인: 작성자가 실행한 명령·날짜·결과·기록 파일. **검수 승인이 아니다.**

## 절차

1. **revision 작성** — 본문을 고치면 같은 키에 새 revision을 추가한다(번호 +1). 기존 revision은 지우지 않는다. 검증 표기는 `docs/evidence`의 파일과 날짜로만 `verified`를 쓰고, 근거가 없으면 `NOT_TESTED`로 둔다. 검수 두 건은 `pending`으로 시작한다.
2. **자동 재현 확인** — 작성자는 시스템을 바꾸지 않는 명령(예: `python3 tools/demo_flow.py run --help`, `PYTHONPATH=agent/src python3 -m compass_agent connect --help`, 일회용 Compose 스택에서 `register`)을 실행해 `docs/evidence/fe06/GUIDE_REPRODUCTION.json`에 명령·날짜·종료 코드·관측값을 남기고 revision의 `reproduction`에 연결한다. vitest가 명시한 플래그가 실제 도구에 있는지 대조한다.
3. **검수** — 하드웨어 역할과 추천 역할의 검수자가 각자 검토한 뒤 **자기 역할의 기록만** `approved`로 바꾸고 `reviewer`, `reviewedAt`, `record`(PR 리뷰·이슈 댓글 링크)를 함께 적는다. 작성자나 다른 역할이 대신 승인하지 않는다. 승인이 없는 항목은 화면에 "검수 대기(pending)"로 보인다.
4. **발행** — 병합된 revision이 `published`다. 화면은 키마다 가장 최근 `published` revision을 보여 준다. 가이드 페이지의 "가이드 발행·검수 현황"에서 모든 키의 현재 revision과 대기 중인 검수를 확인한다.
5. **철회** — 안내가 틀리거나 안전하지 않으면 그 revision의 `status`를 `withdrawn`으로 바꾸고 날짜·사유를 적는다. 대체 revision을 함께 발행하면 `replacedBy`에 그 id를 적는다. 대체가 없으면 화면은 철회 사유와 함께 직전 발행 revision으로 가는 링크를 보여 주고, 그것도 없으면 "이 안내를 따르지 마세요"라고 표시한다.
6. **복구** — 독자는 각 항목의 "revision 기록"에서 이전 revision을 골라 그 화면에서만 복구해 볼 수 있다(서버·다른 화면은 바뀌지 않음). 철회된 revision을 다시 발행하려면 새 revision으로 같은 본문을 추가해 1–4단계를 다시 거친다.

## 현재 기록 (2026-11-16)

- 철회 36건(모두 다음 revision으로 연결되고, 각 키의 마지막 revision은 발행 상태).
  - `a39c739` → `4d3ff87` 3건: `failure.JOB_WORKLOAD_UNSUPPORTED@r1`(학습 경로 추가로 "추론만" 설명이 틀림), `failure.JOB_BACKEND_UNSUPPORTED@r1`(PyTorch 엔진 추가), `failure.LEASE_EXPIRED@r1`(중지 미확인 작업을 같은 설정으로 다시 실행하라는 조치가 안전하지 않음).
  - DGX Spark GB10 제품 런타임 CUDA LoRA·QLoRA 실측(`95d796e`, 2026-11-16)으로 31건: `config.{lora,qlora}.cuda@r1`("NVIDIA 학습 실측 없음·Spark 제품 경로 거절"), `config.{lora,qlora}.{cpu,metal,vulkan}@r1`(다음 행동의 "CUDA 학습 후보는 아직 미검증"), `section.summary@r1`(학습 안내의 "NVIDIA 학습 실측은 아직 0건"), `failure.TRAINING_NOT_MEASURED@r1`(같은 0건 문장), `failure.RUNTIME_WHEEL_PLATFORM_MISMATCH@r1`("x86_64만" 설명, wheel 검사가 aarch64도 받음), 그리고 CUDA 학습·학습 공통 실패 코드 20건(`CUDA_*` 7, CUDA 런타임 `RUNTIME_*` 8, `MODEL_PRECISION_UNSUPPORTED`, `DATASET_*` 2, `TRAINING_NON_FINITE`, `ADAPTER_RELOAD_FAILED`)의 적용 조건에 Linux aarch64(GB10)가 빠져 있던 r1.
  - 서버 lease 제품 학습 작업 증적(`1404356`, 2026-11-16)으로 2건: `config.{lora,qlora}.cuda@r2`("로컬 측정 도구 범위이며 서버 lease 작업 증적은 아님" 단서와 "첫 작업은 JIT로 약 10분 더 걸림" 설명이 사실과 달라짐).
- 검수 승인 0건. 모든 revision의 하드웨어·추천 검수는 `pending`이다.
- 자동 재현 확인(2026-11-16, Apple M5 Max, `docs/evidence/fe06/GUIDE_REPRODUCTION.json`): `tools/demo_flow.py`·에이전트 `connect`의 `--help`(문서의 플래그·기본값 확인), 일회용 Compose 스택 `fd-guide-publish`에서 `register` → 에이전트 `connect --job-workspace` → `run --priority speed --backend metal --model qwen3-0-6b --max-tokens 64 --yes`가 성공(PASSED, `GPU offload: device MTL0, 29/29 layers`)했고 작업 폴더가 `cache/`·`jobs/<작업>/`(manifest·prompt·로그만) 구조임을 확인했다. 가이드 예시의 `--priority quality`(14B 후보, 약 9 GB 다운로드)와 MLX·CUDA·학습·대화 모드·실패 코드는 이 확인에 포함되지 않는다. `section.run`·`section.install`·`section.results`·`config.inference.metal`에 연결돼 있다.
- `config.lora.cuda`·`config.qlora.cuda`(r3): Linux aarch64 · NVIDIA GB10(DGX Spark, 드라이버 615.71.09, CUDA 13, 네이티브 호스트)에서 서버가 임대한 제품 작업(진단 → 추천 → 계획 → 동의 → 오프라인 설치 → LoRA bf16·QLoRA NF4 학습 → 어댑터 업로드 → 소유자 다운로드 SHA-256 일치)이 실행 검증 PASSED → `verified`(근거 `docs/evidence/hw04/CUDA_TRAINING_SPARK_JOB.json`). 같은 장비·제품 런타임 `pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64`의 비-mmap 로더 자원 실측과 새 기반 모델 어댑터 재로드 검증도 `verified`(근거 `CUDA_TRAINING_SPARK_PRODUCT_LORA.json`·`_QLORA.json`). Linux x86_64·WSL2 외장 NVIDIA GPU 학습은 장비가 없어 `NOT_TESTED`다. JIT 안내는 실측으로 고쳤다: JIT 캐시가 빈 LoRA 작업은 할당부터 결과까지 111초, 캐시 사용 시 88초이며, QLoRA는 NF4 커널로 캐시가 603 MB에서 835 MB로 늘었다.
- `config.inference.cuda`는 Spark GB10만 `verified`, x86_64·WSL2는 `NOT_TESTED`다.

## 검사

`scripts/test-local.sh web`의 vitest가 다음을 확인한다.

- `web/src/guide/publishing.test.ts`: 에이전트(`job_worker.py`)와 서버(`job_control.py`)가 낼 수 있는 모든 실패 코드에 발행 revision이 있고 반대로 쓰이지 않는 코드가 없음, REC-07 runner 열거형과 `recommendation/fixtures/rec07·rec08` 출력이 모두 키에 대응, 학습 조합의 표기 구분, revision 번호·철회 사유·대체 연결, 대리 승인 없음, 재현 확인 플래그 실존, 출처·증적 파일 실존.
- `web/src/components/Guide.test.tsx`: 절마다 revision·발행일·상태·적용 조건·검수 대기 표시, 후보별 콘텐츠 키, 철회 revision 복구와 대체 revision 링크·현재 revision 복귀.
- `web/src/pages/GuidePage.test.tsx`: 모든 링크가 `https://` 또는 페이지 안의 실제 요소, 링크·버튼·선택 상자의 포커스와 이름, id 중복 없음, 제목 수준을 건너뛰지 않음, 목차와 절의 읽기 순서 일치, 발행·검수 현황 표.
