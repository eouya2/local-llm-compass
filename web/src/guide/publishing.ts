// Guide publishing (FE-06): every guide section, configuration key and failure code carries revision
// records with status, publish date, applicability, verification labels and per-role reviews.
// Reviews are written only by the reviewer of that role: nothing here is approved on anyone's behalf.
// An automated reproduction check (a command run by the author, with date and result) is evidence
// for the hardware reviewer, not a review. docs/GUIDE_PUBLISHING.ko.md describes the process.
import type { CandidateRuntime, Configuration, RuntimeBackend, Workload } from '../api/types'
import { FAILURES } from './content'

export type VerificationLabel = 'verified' | 'estimated' | 'NOT_TESTED' | 'unsupported'
export type ReviewRole = 'hardware' | 'recommendation'
export type Review = { role: ReviewRole; status: 'pending' | 'approved'; reviewer: string | null; reviewedAt: string | null; record: string | null }
export type ReproductionCheck = { command: string; checkedAt: string; result: 'pass' | 'fail'; observed: string; evidence: string }
export type VerificationClaim = { label: VerificationLabel; scope: string; source: string; evidenceDate: string | null }
export type Applicability = { os: string; runner: string; modelRevision: string; configVersion: string }
export type RevisionBody = { title: string; text: string; action: string }
export type Revision = {
  id: string
  key: string
  number: number
  status: 'published' | 'withdrawn'
  publishedAt: string
  // Commit that introduced the text; null = this change (FE-06 publishing), not yet merged.
  commit: string | null
  withdrawn: { at: string; reason: string; replacedBy: string | null } | null
  applicability: Applicability
  verification: VerificationClaim[]
  reviews: Review[]
  reproduction: ReproductionCheck[]
  // Section revisions have no body: their text is the Guide component of this build.
  body: RevisionBody | null
}

export const verificationLabels: Record<VerificationLabel, string> = {
  verified: '실측 검증 (verified)', estimated: '정책·계산 기반 추정 (estimated)', NOT_TESTED: '미검증 (NOT_TESTED)', unsupported: '지원하지 않음 (unsupported)' }
export const reviewRoleLabels: Record<ReviewRole, string> = { hardware: '하드웨어 재현 검수', recommendation: '추천 용어·설정 검수' }

const WORKER = 'agent/src/compass_agent/job_worker.py'
const PROFILES_DOC = 'docs/RUNTIME_PROFILES.ko.md'
const REPRODUCTION = 'docs/evidence/fe06/GUIDE_REPRODUCTION.json'
const CONFIG_VERSION = 'config-v1'
const PINNED_REVISION = '추천 후보가 고정한 model_revision과 같아야 함'
const ANY_REVISION = '모든 고정 model_revision'

function pendingReviews(): Review[] {
  return (['hardware', 'recommendation'] as const).map(role => ({ role, status: 'pending', reviewer: null, reviewedAt: null, record: null }))
}

// Commands run on the author's Apple M5 Max Mac on the date shown; outputs are in REPRODUCTION.
// Stack checks used a disposable Compose stack and a private temporary agent workspace.
const CHECKED = '2026-11-16'
function check(command: string, observed: string): ReproductionCheck {
  return { command, checkedAt: CHECKED, result: 'pass', observed, evidence: REPRODUCTION }
}
const DEMO_HELP = check('python3 tools/demo_flow.py --help', '종료 코드 0 · 하위 명령 register·run·discover')
const DEMO_REGISTER_HELP = check('python3 tools/demo_flow.py register --help', '종료 코드 0 · --name, --secret-file')
const DEMO_RUN_HELP = check('python3 tools/demo_flow.py run --help',
  '종료 코드 0 · --host-id, --priority, --yes, --chat, --prompt, --message, --workload, --dataset, --backend, --model')
const AGENT_CONNECT_HELP = check('PYTHONPATH=agent/src python3 -m compass_agent connect --help',
  '종료 코드 0 · --job-workspace, --job-timeout(기본 600, 1..3600), --job-download-timeout(512 KiB/s 기준)')
const STACK_REGISTER = check('WEB_PORT=19417 python3 tools/demo_flow.py register --name fd-guide-repro --secret-file <임시 파일>',
  '종료 코드 0 · 호스트·runner 생성, secret은 소유자 전용 파일에만 기록, --enrollment-secret-stdin과 --job-workspace를 쓰는 연결 명령 출력')
const STACK_RUN = check('WEB_PORT=19417 python3 tools/demo_flow.py run --host-id <host> --priority speed --backend metal --model qwen3-0-6b --max-tokens 64 --yes',
  '종료 코드 0 · 계획(llama.cpp b12110 16 MiB, 모델 767 MiB) 동의 → 작업 succeeded · PASSED · GPU offload: device MTL0, 29/29 layers · Performance 줄 기록')
const STACK_WORKSPACE = check('위 작업 뒤 --job-workspace 폴더 확인',
  'cache/(런타임·모델 2개 항목)와 jobs/<작업>/(manifest.json, prompt.txt, stdout.log, stderr.log만 남음, 런타임·모델 사본 삭제)')

type Draft = Omit<Revision, 'id' | 'key' | 'number' | 'reviews' | 'withdrawn'> & { withdrawn?: { at: string; reason: string } }
type Origin = { at: string; commit: string | null }
const FE06: Origin = { at: '2026-11-16', commit: '37fbcd1' }
// DGX Spark GB10 product-runtime CUDA LoRA/QLoRA measurement (95d796e), published in db246a6.
const GB10: Origin = { at: '2026-11-16', commit: 'db246a6' }
// Server-leased GB10 CUDA training jobs (1404356); revisions of this change.
const GB10_JOB: Origin = { at: '2026-11-16', commit: null }
const GB10_JOB_REASON = 'DGX Spark GB10에서 서버가 임대한 제품 학습 작업이 PASSED(CUDA_TRAINING_SPARK_JOB.json)되어 “로컬 측정 도구 범위이며 서버 lease 작업 증적은 아님” 단서가 사실과 달라졌고, 비-mmap 로더 수정 뒤 “첫 작업은 JIT로 약 10분 더 걸림” 설명이 실측(JIT 캐시가 빈 LoRA 작업 111초)과 맞지 않습니다.'

function history(key: string, drafts: Draft[]): Revision[] {
  // drafts are oldest first; ids are `<key>@r<n>`; a withdrawn revision is replaced by the next one.
  return drafts.map((draft, index) => ({ ...draft, key, number: index + 1, id: `${key}@r${index + 1}`, reviews: pendingReviews(),
    withdrawn: draft.withdrawn ? { ...draft.withdrawn, replacedBy: index + 1 < drafts.length ? `${key}@r${index + 2}` : null } : null })).reverse()
}

function withdraw(draft: Draft, reason: string, at = GB10.at): Draft {
  return { ...draft, status: 'withdrawn', withdrawn: { at, reason } }
}

function republish(draft: Draft, origin: Origin): Draft {
  return { ...draft, status: 'published', publishedAt: origin.at, commit: origin.commit }
}

// --- Guide sections (Guide.tsx, last changed in 4d3ff87) ---------------------------------------
export const SECTION_IDS = ['summary', 'terms', 'install', 'run', 'results', 'errors', 'verification'] as const
export type SectionId = typeof SECTION_IDS[number]
const ALL_HOSTS: Applicability = { os: 'macOS aarch64 · Linux aarch64 · Linux x86_64(WSL2 포함)', runner: '모든 runner', modelRevision: ANY_REVISION, configVersion: CONFIG_VERSION }
const sectionDrafts: Record<SectionId, Draft> = {
  summary: { status: 'published', publishedAt: '2026-11-16', commit: '4d3ff87', applicability: ALL_HOSTS, reproduction: [], body: null,
    verification: [{ label: 'estimated', scope: '예상 메모리·속도·품질은 서버 추천이 보낸 값입니다. 후보 근거가 measured여도 이 PC에서 잰 값이 아닌 예상치입니다.', source: 'backend/openapi.json (Candidate.evidence)', evidenceDate: null }] },
  terms: { status: 'published', publishedAt: '2026-11-16', commit: '4d3ff87', applicability: ALL_HOSTS, reproduction: [], body: null,
    verification: [{ label: 'verified', scope: '문맥 길이 범위, 전체 GPU 오프로드 확인, 초안 모델 측정 범위', source: 'docs/evidence/hw05/MODEL_MATRIX.ko.md', evidenceDate: '2026-11-15' }] },
  install: { status: 'published', publishedAt: '2026-11-16', commit: '4d3ff87', applicability: ALL_HOSTS, reproduction: [AGENT_CONNECT_HELP, STACK_WORKSPACE], body: null,
    verification: [{ label: 'verified', scope: '작업 폴더 cache/jobs 배치, 크기·SHA-256 확인 뒤 사용', source: 'docs/evidence/hw04/JOB_E2E.json', evidenceDate: '2026-11-13' }] },
  run: { status: 'published', publishedAt: '2026-11-16', commit: '4d3ff87', applicability: ALL_HOSTS, body: null,
    reproduction: [DEMO_HELP, DEMO_REGISTER_HELP, DEMO_RUN_HELP, AGENT_CONNECT_HELP, STACK_REGISTER, STACK_RUN],
    verification: [
      { label: 'verified', scope: '웹·터미널 도구로 진단 → 계획 동의 → 추론 작업 실행 (macOS·Linux 에이전트)', source: 'docs/evidence/hw04/JOB_E2E.json', evidenceDate: '2026-11-13' },
      { label: 'verified', scope: 'Apple M5 Max MLX LoRA·QLoRA 제품 작업 실행', source: 'docs/evidence/hw04/TRAINING_JOB_M5.json', evidenceDate: '2026-11-15' },
    ] },
  results: { status: 'published', publishedAt: '2026-11-16', commit: '4d3ff87', applicability: ALL_HOSTS, reproduction: [STACK_RUN], body: null,
    verification: [
      { label: 'verified', scope: 'Performance·GPU offload·Draft acceptance 로그 줄 (llama.cpp Metal)', source: 'docs/evidence/hw04/LLAMA_SPEC_M5_METAL_JOB.json', evidenceDate: '2026-11-14' },
      { label: 'verified', scope: 'MLX peak memory·speculative 기록 (MLX)', source: 'docs/evidence/hw04/MLX_M5_MAX_JOB.json', evidenceDate: '2026-11-14' },
    ] },
  errors: { status: 'published', publishedAt: '2026-11-16', commit: '4d3ff87', applicability: ALL_HOSTS, reproduction: [], body: null,
    verification: [{ label: 'NOT_TESTED', scope: '실패 코드는 에이전트·서버 소스와 대조했습니다. 각 실패를 실기기에서 일부러 재현하지는 않았습니다.', source: WORKER, evidenceDate: null }] },
  verification: { status: 'published', publishedAt: '2026-11-16', commit: '4d3ff87', applicability: ALL_HOSTS, reproduction: [], body: null,
    verification: [{ label: 'verified', scope: '표의 각 행이 자기 상태와 근거 파일을 따로 표시합니다.', source: 'docs/evidence/hw05/MODEL_MATRIX.ko.md', evidenceDate: '2026-11-15' }] },
}

// --- Configuration keys: workload × runtime backend --------------------------------------------
export const WORKLOADS: Workload[] = ['inference', 'lora', 'qlora']
export const BACKENDS: RuntimeBackend[] = ['cpu', 'metal', 'mlx', 'cuda', 'vulkan']
// REC-07 Choice.runner -> runtime backend (recommendation/REC-07.md, "runner 열거형 확장").
export const RUNNER_BACKENDS: Record<string, RuntimeBackend> = { 'cpu-native': 'cpu', 'metal-native': 'metal', 'mlx-native': 'mlx', 'cuda-worker': 'cuda' }

export function configKey(workload: Workload, backend: RuntimeBackend) {
  return `config.${workload}.${backend}`
}

/** The configuration key of a candidate; without a runtime the engine decides only for MLX and PyTorch. */
export function configKeyFor(configuration: Configuration, runtime: CandidateRuntime | null) {
  const backend = runtime?.backend ?? (configuration.backend === 'mlx' ? 'mlx' : configuration.backend === 'pytorch' ? 'cuda' : null)
  return backend ? configKey(configuration.workload, backend) : null
}

const OTHER_APPLE: VerificationClaim = { label: 'NOT_TESTED', scope: 'M5 Max 외 Apple Silicon', source: 'docs/evidence/hw05/MODEL_MATRIX.ko.md', evidenceDate: null }
const TRAINING_REFUSED = '에이전트는 MLX·PyTorch 학습 런타임으로만 학습을 실행하며, 이 조합은 실행 전에 JOB_WORKLOAD_UNSUPPORTED 또는 JOB_BACKEND_UNSUPPORTED로 거절합니다.'
const TRAINING_ELSEWHERE_FE06 = 'Apple Silicon에서는 MLX 학습 후보를 고르세요. NVIDIA Linux x86_64·WSL2의 CUDA 학습 후보는 아직 미검증입니다. 같은 장비에서 추론은 실행할 수 있습니다.'
const TRAINING_ELSEWHERE = 'Apple Silicon에서는 MLX 학습 후보를, NVIDIA DGX Spark(GB10)에서는 CUDA 학습 후보를 고르세요. Linux x86_64·WSL2 외장 NVIDIA GPU의 CUDA 학습은 아직 미검증입니다. 같은 장비에서 추론은 실행할 수 있습니다.'
const GB10_ELSEWHERE_REASON = '다음 행동의 “NVIDIA CUDA 학습 후보는 아직 미검증”이 DGX Spark GB10 제품 런타임 실측(95d796e)으로 사실과 달라졌습니다.'
const GB10_CUDA_REASON = 'DGX Spark GB10(Linux aarch64)에서 고정 제품 런타임으로 LoRA·QLoRA를 실측(95d796e)해 “NVIDIA 학습 실측 없음·Spark 제품 경로 거절” 설명이 사실과 달라졌습니다.'

function training(workload: 'lora' | 'qlora'): Record<RuntimeBackend, Draft[]> {
  const qlora = workload === 'qlora'
  const name = qlora ? 'QLoRA' : 'LoRA'
  const unsupported = (engine: string): Draft[] => {
    const fe06: Draft = { status: 'published', publishedAt: FE06.at, commit: FE06.commit, reproduction: [],
      applicability: { os: '모든 OS', runner: `${engine} (학습 런타임 아님)`, modelRevision: ANY_REVISION, configVersion: CONFIG_VERSION },
      verification: [{ label: 'unsupported', scope: `${engine}로 ${name} 학습`, source: WORKER, evidenceDate: null }],
      body: { title: `${engine} ${name} 학습은 지원하지 않음`, text: TRAINING_REFUSED, action: TRAINING_ELSEWHERE_FE06 } }
    return [withdraw(fe06, GB10_ELSEWHERE_REASON), { ...republish(fe06, GB10), body: { ...fe06.body!, action: TRAINING_ELSEWHERE } }]
  }
  const cudaFe06: Draft = { status: 'published', publishedAt: FE06.at, commit: FE06.commit, reproduction: [],
    applicability: { os: 'Linux x86_64 · WSL2 (NVIDIA 드라이버 580.65.06 이상, compute capability 8.0 이상)', runner: 'cuda-worker · PyTorch 2.9.1+cu130', modelRevision: PINNED_REVISION, configVersion: CONFIG_VERSION },
    verification: [
      { label: 'NOT_TESTED', scope: `Linux x86_64·WSL2 제품 작업 경로의 ${name} 학습 실측 없음`, source: PROFILES_DOC, evidenceDate: null },
      { label: 'unsupported', scope: 'Linux aarch64(DGX Spark) 제품 작업 경로 — 에이전트가 거절. Spark 컨테이너 개발 실험은 다른 PyTorch 빌드라 제품 검증이 아님',
        source: `docs/evidence/hw04/CUDA_TRAINING_SPARK_${qlora ? 'QLORA' : 'LORA'}.json`, evidenceDate: '2026-11-15' },
    ],
    body: { title: `NVIDIA CUDA ${name} 학습 (미검증)`,
      text: `PyTorch로 ${qlora ? 'NF4 4bit로 불러온' : 'BF16'} 기반 모델에 LoRA 어댑터를 학습하는 경로입니다. 제품 작업 경로에서 실제 NVIDIA 학습을 측정한 기록이 아직 없습니다.`,
      action: '서버가 TRAINING_NOT_MEASURED로 막으면 우회하지 마세요. Apple Silicon의 MLX 학습 후보를 쓰거나 실측 증적이 발행될 때까지 기다리세요.' } }
  const cudaGb10: Draft = { status: 'published', publishedAt: GB10.at, commit: GB10.commit, reproduction: [],
    applicability: { os: 'Linux aarch64 · NVIDIA GB10(DGX Spark, 통합 메모리) · Linux x86_64 · WSL2 (NVIDIA 드라이버 580.65.06 이상, compute capability 8.0 이상)',
      runner: 'cuda-worker · PyTorch 2.9.1+cu130 (linux-aarch64 · linux-x86-64 고정 프로필)', modelRevision: PINNED_REVISION, configVersion: CONFIG_VERSION },
    verification: [
      { label: 'verified', scope: `Linux aarch64 · NVIDIA GB10(DGX Spark, 드라이버 615.71.09, CUDA 13, 네이티브 호스트) · 제품 런타임 pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64로 ${qlora ? 'QLoRA NF4' : 'LoRA bf16'} 성공, 새 기반 모델에 어댑터 재로드 검증 (로컬 측정 도구 범위이며 서버 lease 작업 증적은 아님)`,
        source: `docs/evidence/hw04/CUDA_TRAINING_SPARK_PRODUCT_${qlora ? 'QLORA' : 'LORA'}.json`, evidenceDate: '2026-11-16' },
      { label: 'NOT_TESTED', scope: 'Linux x86_64 · WSL2 외장 NVIDIA GPU — 측정 장비 없음', source: PROFILES_DOC, evidenceDate: null },
    ],
    body: { title: `NVIDIA CUDA ${name} 학습`,
      text: `PyTorch 2.9.1+cu130으로 ${qlora ? 'NF4 4bit로 불러온' : 'BF16'} 기반 모델에 LoRA 어댑터를 학습합니다. DGX Spark GB10에서 고정 제품 런타임으로 측정했습니다(평가 키워드 0/8 → 8/8, 검증 손실 ${qlora ? '4.62 → 0.21' : '4.43 → 0.12'}). Linux x86_64·WSL2 외장 GPU는 아직 미검증입니다. GB10은 고정 PyTorch에 sm_121용 컴파일 코드가 없어 첫 작업에서 드라이버가 PTX를 JIT 컴파일하므로 약 10분이 더 걸리고, 에이전트는 그 JIT 캐시를 런타임 묶음별로 유지해 다음 작업부터 재사용합니다.`,
      action: 'GB10의 첫 학습 작업이 오래 걸리는 것은 정상입니다. x86_64·WSL2에서 서버가 TRAINING_NOT_MEASURED로 막으면 우회하지 마세요. 작업 상세에서 전후 검증 손실·평가 출력·어댑터 checksum을 확인하세요. 샘플 평가는 학습 사실 암기 확인이며 일반 능력 향상을 뜻하지 않습니다.' } }
  const cudaJob: Draft = { ...cudaGb10, publishedAt: GB10_JOB.at, commit: GB10_JOB.commit,
    verification: [
      { label: 'verified', scope: `Linux aarch64 · NVIDIA GB10(DGX Spark, 드라이버 615.71.09, CUDA 13, 네이티브 호스트) · 서버가 임대한 제품 ${name} 작업(진단 → 추천 → 계획 → 동의 → 오프라인 설치 → 학습 → 어댑터 업로드 → 소유자 다운로드 SHA-256 일치) 실행 검증 PASSED`,
        source: 'docs/evidence/hw04/CUDA_TRAINING_SPARK_JOB.json', evidenceDate: '2026-11-16' },
      { label: 'verified', scope: `같은 GB10 · 제품 런타임 pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64의 ${qlora ? 'QLoRA NF4' : 'LoRA bf16'} 자원 실측(비-mmap 로더) · 새 기반 모델에 어댑터 재로드 검증`,
        source: `docs/evidence/hw04/CUDA_TRAINING_SPARK_PRODUCT_${qlora ? 'QLORA' : 'LORA'}.json`, evidenceDate: '2026-11-16' },
      { label: 'NOT_TESTED', scope: 'Linux x86_64 · WSL2 외장 NVIDIA GPU — 측정 장비 없음', source: PROFILES_DOC, evidenceDate: null },
    ],
    body: { title: `NVIDIA CUDA ${name} 학습`,
      text: `PyTorch 2.9.1+cu130으로 ${qlora ? 'NF4 4bit로 불러온' : 'BF16'} 기반 모델에 LoRA 어댑터를 학습합니다. DGX Spark GB10에서 서버가 임대한 제품 작업으로 실행해 실행 검증 PASSED를 받았습니다(평가 키워드 0/8 → 8/8, 검증 손실 ${qlora ? '4.62 → 0.21' : '4.43 → 0.12'}). Linux x86_64·WSL2 외장 GPU는 아직 미검증입니다. GB10은 고정 PyTorch에 sm_121용 컴파일 코드가 없어 JIT 캐시가 빈 첫 작업에서 드라이버가 PTX를 JIT 컴파일하고, 에이전트는 그 캐시를 런타임 묶음별로 유지합니다${qlora
        ? '(QLoRA는 NF4 커널을 더 컴파일해 캐시가 603 MB에서 835 MB로 늘었습니다).'
        : '(LoRA 작업 할당부터 결과까지 실측: 캐시가 빈 경우 111초, 캐시 사용 88초).'}`,
      action: '첫 작업이 조금 더 걸리는 것은 정상입니다. x86_64·WSL2에서 서버가 TRAINING_NOT_MEASURED로 막으면 우회하지 마세요. 작업 상세에서 전후 검증 손실·평가 출력을 확인하고, 어댑터 파일을 내려받아 SHA-256이 표시된 값과 같은지 확인하세요. 샘플 평가는 학습 사실 암기 확인이며 일반 능력 향상을 뜻하지 않습니다.' } }
  return {
    cpu: unsupported('llama.cpp CPU'),
    metal: unsupported('llama.cpp Metal'),
    vulkan: unsupported('llama.cpp Vulkan'),
    mlx: [{ status: 'published', publishedAt: FE06.at, commit: FE06.commit, reproduction: [],
      applicability: { os: 'macOS 26 이상 · Apple Silicon', runner: 'mlx-native · mlx-lm 0.32.2', modelRevision: PINNED_REVISION, configVersion: CONFIG_VERSION },
      verification: [
        { label: 'verified', scope: `Apple M5 Max 제품 작업 경로 ${name} (${qlora ? 'qwen3-1-7b-mlx 4bit' : 'qwen3-0-6b-mlx 8bit'})`, source: 'docs/evidence/hw04/TRAINING_JOB_M5.json', evidenceDate: '2026-11-15' },
        OTHER_APPLE,
      ],
      body: { title: `Apple Silicon MLX ${name} 학습`,
        text: `mlx-lm 0.32.2로 고정 데이터셋(compass-ko-sample-v1)에 ${qlora ? '4bit 양자화 모델 위의 ' : ''}LoRA 어댑터를 학습합니다. 반복 수·rank·레이어·시퀀스 길이는 실측된 설정을 그대로 씁니다.`,
        action: '작업 상세에서 전후 검증 손실·평가 출력·어댑터 checksum을 확인하세요. 샘플 평가는 학습 사실 암기 확인이며 일반 능력 향상을 뜻하지 않습니다.' } }],
    cuda: [withdraw(cudaFe06, GB10_CUDA_REASON), withdraw(cudaGb10, GB10_JOB_REASON), cudaJob],
  }
}

const inference: Record<RuntimeBackend, Draft> = {
  cpu: { status: 'published', publishedAt: FE06.at, commit: FE06.commit, reproduction: [],
    applicability: { os: 'macOS aarch64 · Linux aarch64 · Linux x86_64(WSL2 포함)', runner: 'cpu-native · llama.cpp b12110 CPU', modelRevision: PINNED_REVISION, configVersion: CONFIG_VERSION },
    verification: [
      { label: 'verified', scope: 'macOS Apple Silicon (M5 Max)', source: 'docs/evidence/hw04/JOB_E2E.json', evidenceDate: '2026-11-13' },
      { label: 'verified', scope: 'Linux aarch64 (DGX Spark 네이티브 Ubuntu)', source: 'docs/evidence/hw04/REMOTE_LINUX.json', evidenceDate: '2026-11-13' },
      { label: 'verified', scope: 'Linux x86_64 — WSL2에서만', source: 'docs/evidence/hw05/MODEL_MATRIX_WSL2.json', evidenceDate: '2026-11-14' },
      { label: 'NOT_TESTED', scope: 'Linux x86_64 네이티브', source: PROFILES_DOC, evidenceDate: null },
    ],
    body: { title: 'CPU llama.cpp 추론 (최소 필수 경로)', text: 'GGUF 모델을 llama.cpp CPU 빌드로 실행합니다. GPU가 없거나 GPU 후보가 맞지 않을 때도 쓸 수 있는 기본 경로이며, 같은 모델의 GPU 후보보다 느립니다.',
      action: '설치 계획의 다운로드 크기를 확인하고 동의한 뒤 한 번 실행으로 결과의 생성 속도(tok/s)를 확인하세요.' } },
  metal: { status: 'published', publishedAt: FE06.at, commit: FE06.commit, reproduction: [STACK_RUN],
    applicability: { os: 'macOS · Apple Silicon', runner: 'metal-native · llama.cpp b12110 Metal', modelRevision: PINNED_REVISION, configVersion: CONFIG_VERSION },
    verification: [{ label: 'verified', scope: 'Apple M5 Max 전체 레이어 오프로드', source: 'docs/evidence/hw04/GPU_M5_MAX_METAL.json', evidenceDate: '2026-11-14' }, OTHER_APPLE],
    body: { title: 'Apple Silicon llama.cpp Metal 추론', text: 'GGUF 모델의 모든 레이어를 Metal GPU에 올려 실행합니다. 로그에서 전체(N/N) 오프로드를 확인하지 못하면 실패로 처리합니다.',
      action: '결과의 GPU offload 줄이 N/N인지 확인하세요. GPU_OFFLOAD_INCOMPLETE면 같은 모델의 CPU 후보로 실행하세요.' } },
  mlx: { status: 'published', publishedAt: FE06.at, commit: FE06.commit, reproduction: [],
    applicability: { os: 'macOS 26 이상 · Apple Silicon', runner: 'mlx-native · mlx-lm 0.32.2', modelRevision: PINNED_REVISION, configVersion: CONFIG_VERSION },
    verification: [{ label: 'verified', scope: 'Apple M5 Max 에이전트 작업 경로', source: 'docs/evidence/hw04/MLX_M5_MAX_JOB.json', evidenceDate: '2026-11-14' }, OTHER_APPLE],
    body: { title: 'Apple Silicon MLX 추론', text: 'MLX 모델 파일을 mlx-lm으로 통합 메모리 GPU에서 실행합니다. 레이어 오프로드 개념이 없고 MLX 최대 메모리를 기록합니다.',
      action: 'macOS 26 미만이면 GPU_UNAVAILABLE로 거절됩니다. 그때는 llama.cpp Metal 또는 CPU 후보를 고르세요.' } },
  cuda: { status: 'published', publishedAt: FE06.at, commit: FE06.commit, reproduction: [],
    applicability: { os: 'Linux aarch64 · Linux x86_64 · WSL2 (NVIDIA)', runner: 'cuda-worker · llama.cpp b12110 CUDA 13 / 12', modelRevision: PINNED_REVISION, configVersion: CONFIG_VERSION },
    verification: [
      { label: 'verified', scope: 'Linux aarch64 · DGX Spark GB10 · CUDA 13', source: 'docs/evidence/hw05/MODEL_MATRIX_SPARK_CUDA_1.json', evidenceDate: '2026-11-14' },
      { label: 'NOT_TESTED', scope: 'Linux x86_64 · WSL2 · CUDA 13 / 12 (프로필·파일 검사만 있음)', source: PROFILES_DOC, evidenceDate: null },
    ],
    body: { title: 'NVIDIA llama.cpp CUDA 추론', text: 'GGUF 모델의 모든 레이어를 NVIDIA GPU에 올려 실행합니다. 실기기 실측은 DGX Spark(aarch64)뿐이며 x86_64·WSL2 GPU 추론은 미검증입니다.',
      action: 'CUDA 13 프로필은 드라이버 580.65.06 이상, CUDA 12는 570.26 이상이 필요합니다. 맞출 수 없거나 실패하면 CPU 후보로 실행하세요.' } },
  vulkan: { status: 'published', publishedAt: FE06.at, commit: FE06.commit, reproduction: [],
    applicability: { os: 'Linux (AMD·Intel GPU)', runner: 'REC-07 runner 없음 · llama.cpp b12110 Vulkan', modelRevision: PINNED_REVISION, configVersion: CONFIG_VERSION },
    verification: [{ label: 'NOT_TESTED', scope: '실제 Vulkan GPU 추론 기록 없음', source: PROFILES_DOC, evidenceDate: null }],
    body: { title: 'Vulkan 추론 (미검증)', text: '실제 GPU 추론 기록이 없는 조합입니다. 실행 결과를 실측 지원으로 해석하지 마세요.',
      action: '가능하면 CPU 후보로 먼저 실행해 결과를 비교하세요.' } },
}

// --- Failure codes ------------------------------------------------------------------------------
const A39C739: Origin = { at: '2026-11-15', commit: 'a39c739' }
const R4D3FF87: Origin = { at: '2026-11-16', commit: '4d3ff87' }
const ARTIFACT_UPLOAD: Origin = { at: '2026-11-16', commit: '12c0efa' }
const ADDED_IN_4D3FF87: readonly string[] = ['TRAINING_NOT_MEASURED', 'TRAINING_NON_FINITE', 'ADAPTER_RELOAD_FAILED']
// Codes of an MLX chat that loads a trained adapter, first explained with that feature.
const ADAPTER_CHAT: Origin = { at: '2026-11-23', commit: null }
const ADDED_WITH_ADAPTER_CHAT: readonly string[] = ['ADAPTER_DOWNLOAD_FAILED', 'ADAPTER_VERIFICATION_FAILED', 'ADAPTER_NOT_ALLOWED', 'ADAPTER_GRANT_INVALID']
// Codes the agent emits that the guide first explained in FE06 (37fbcd1).
const ADDED_IN_FE06: readonly string[] = [
  'DATASET_DOWNLOAD_FAILED', 'DATASET_VERIFICATION_FAILED', 'MODEL_PRECISION_UNSUPPORTED', 'CUDA_DRIVER_UNAVAILABLE', 'CUDA_DRIVER_TOO_OLD',
  'CUDA_BF16_UNSUPPORTED', 'CUDA_DEVICE_UNSUPPORTED', 'CUDA_OUT_OF_MEMORY', 'CUDA_NF4_UNAVAILABLE', 'CUDA_TRAINING_FAILED',
  'RUNTIME_WHEEL_PLATFORM_MISMATCH', 'RUNTIME_WHEEL_CLOSURE_INVALID', 'RUNTIME_GLIBC_UNSUPPORTED', 'RUNTIME_CXXABI_UNSUPPORTED',
  'RUNTIME_NATIVE_DEPENDENCY_MISSING', 'RUNTIME_NATIVE_DEPENDENCY_UNSUPPORTED', 'RUNTIME_NATIVE_LIBRARY_COLLISION', 'RUNTIME_LIBRARY_PATH_UNSAFE',
  'RUNTIME_PROJECTION_INVALID',
]
// Texts of a39c739 replaced in 4d3ff87 because they became wrong or unsafe.
const WITHDRAWN_FAILURE_TEXT: Record<string, { body: RevisionBody; reason: string }> = {
  JOB_WORKLOAD_UNSUPPORTED: {
    body: { title: '실행할 수 없는 작업 유형', text: '에이전트는 추론(inference) 작업만 실행합니다. LoRA·QLoRA 학습 작업은 받지 않습니다.', action: '작업 유형을 모델 실행(추론)으로 골라 다시 추천받으세요.' },
    reason: 'MLX LoRA·QLoRA 학습 작업 경로가 추가되어 “에이전트는 추론만 실행” 설명이 사실과 달라졌습니다.' },
  JOB_BACKEND_UNSUPPORTED: {
    body: { title: '지원하지 않는 실행 엔진', text: '설정의 실행 엔진이 llama.cpp 또는 MLX가 아니거나, 런타임 프로필의 백엔드가 그 엔진과 맞지 않습니다(llama.cpp는 CPU·Metal·CUDA·Vulkan, MLX는 MLX만).', action: '추천 결과에서 다른 후보를 고르거나 하드웨어를 다시 진단해 새로 추천받으세요.' },
    reason: 'PyTorch(CUDA 학습) 실행 엔진이 추가되어 “llama.cpp 또는 MLX만” 설명이 사실과 달라졌습니다.' },
  LEASE_EXPIRED: {
    body: { title: '작업 임대 만료', text: '에이전트가 작업 임대(lease)를 기한 안에 갱신하지 못해 서버가 작업을 시간 초과로 처리했습니다. 에이전트는 임대를 잃으면 결과를 보내지 않고 서버의 만료 처리에 맡깁니다. 프로세스가 실제로 멈췄는지는 확인되지 않은 상태입니다.',
      action: '에이전트 연결을 복구한 뒤 같은 설정으로 다시 실행하세요(다시 진단 → 계획 동의 → 실행). 중지가 확인되지 않은 작업이라 서버의 재시도 기능은 거부됩니다.' },
    reason: '프로세스 중지가 확인되지 않은 작업을 같은 설정으로 다시 실행하라는 조치는 이전 프로세스가 아직 실행 중일 수 있어 안전하지 않습니다.' },
}
// Texts replaced by this change because the DGX Spark GB10 measurement made them wrong.
const GB10_FAILURE_TEXT: Record<string, { body: RevisionBody; reason: string }> = {
  TRAINING_NOT_MEASURED: {
    body: { title: '학습 실측 지원 없음', text: '해당 학습 설정이 승인된 실측 설정과 고정 런타임 recipe에 맞지 않습니다. NVIDIA 실제 학습 실측은 아직 0건입니다.',
      action: '차단을 우회하지 마세요. 승인과 실제 학습 실측 증적이 확보되기 전에는 이 조합을 실행할 수 없습니다.' },
    reason: 'DGX Spark GB10 제품 런타임 LoRA·QLoRA 실측(95d796e)으로 “NVIDIA 실제 학습 실측은 아직 0건”이 사실과 달라졌습니다.' },
  RUNTIME_WHEEL_PLATFORM_MISMATCH: {
    body: { title: 'Python wheel 플랫폼 불일치', text: '고정 Python wheel의 태그가 대상 Python 버전·Linux x86_64(manylinux 2.28 이하) 플랫폼과 맞지 않습니다.',
      action: '사용자가 고칠 수 있는 입력이 아닙니다. 서버와 에이전트의 런타임 프로필 버전이 같은지 확인하고 다시 추천받으세요.' },
    reason: 'CUDA 학습 런타임에 Linux aarch64(GB10) 프로필이 추가되어 wheel 태그 검사가 x86_64·aarch64를 모두 받으므로 “x86_64” 설명이 사실과 달라졌습니다.' },
}
const GB10_APPLICABILITY_REASON = '적용 조건에 DGX Spark GB10(Linux aarch64) CUDA 학습 경로가 빠져 있었습니다(제품 런타임 실측 95d796e).'
const MODEL_LIMIT_UPDATE: Origin = { at: '2026-11-18', commit: null }
const MODEL_LIMIT_REASON = '모델 파일 상한은 runner_contract.MAX_MODEL_BYTES의 256 GiB이며 런타임 아카이브 상한 48 GiB와 다릅니다.'
const OLD_MODEL_LIMIT_TEXT: Record<string, RevisionBody> = {
  MODEL_TOO_LARGE: { title: '모델 파일이 너무 큼', text: '모델 파일이 에이전트의 상한 48 GiB(51,539,607,552 bytes)를 넘습니다.',
    action: '48 GiB 이하인 더 작은 모델이나 더 낮은 양자화 후보를 고르세요. 이 상한은 메모리에 들어간다는 보장이 아닙니다.' },
  DRAFT_MODEL_NOT_ALLOWED: { title: '허용되지 않은 초안 모델', text: '초안 모델의 형식이 본 모델과 다르거나(MLX↔MLX, GGUF↔GGUF여야 함), 고정 정보가 규칙에 맞지 않거나 48 GiB를 넘습니다.',
    action: '다시 추천받아 같은 형식의 초안 모델이 붙은 후보를 고르거나, 초안 모델이 없는 후보를 고르세요.' },
}

export function failureKey(code: string) {
  return `failure.${code}`
}

const isCudaTrainingCode = (code: string) => code.startsWith('CUDA_') || (code.startsWith('RUNTIME_') && ADDED_IN_FE06.includes(code)) || code === 'MODEL_PRECISION_UNSUPPORTED'
const isTrainingCode = (code: string) => code.startsWith('DATASET_') || code.startsWith('TRAINING_') || code === 'ADAPTER_RELOAD_FAILED'

/** Applicability of a failure code; `beforeGb10` = as published before the GB10 measurement. */
function failureApplicability(code: string, beforeGb10 = false): Applicability {
  if (isCudaTrainingCode(code)) {
    return { os: beforeGb10 ? 'Linux x86_64 · WSL2 (NVIDIA)' : 'Linux aarch64 (NVIDIA GB10) · Linux x86_64 · WSL2 (NVIDIA)',
      runner: 'cuda-worker · PyTorch 2.9.1+cu130 학습', modelRevision: ANY_REVISION, configVersion: CONFIG_VERSION }
  }
  if (isTrainingCode(code)) {
    return { os: beforeGb10 ? 'macOS Apple Silicon · Linux x86_64 · WSL2' : 'macOS Apple Silicon · Linux aarch64 (NVIDIA GB10) · Linux x86_64 · WSL2',
      runner: 'mlx-native · cuda-worker 학습', modelRevision: ANY_REVISION, configVersion: CONFIG_VERSION }
  }
  if (ADDED_WITH_ADAPTER_CHAT.includes(code)) {
    return { os: 'macOS Apple Silicon', runner: 'mlx-native · 학습 어댑터 대화', modelRevision: ANY_REVISION, configVersion: CONFIG_VERSION }
  }
  return ALL_HOSTS
}

function failureHistory(entry: typeof FAILURES[number]): Revision[] {
  const code = entry.code
  const verification: VerificationClaim[] = [{ label: 'NOT_TESTED', scope: '소스 코드와 대조해 작성했고 이 실패를 실기기에서 재현하지 않았습니다.', source: entry.source, evidenceDate: null }]
  const draft = (origin: Origin, body: RevisionBody, applicability: Applicability): Draft =>
    ({ status: 'published', publishedAt: origin.at, commit: origin.commit, body, applicability, verification, reproduction: [] })
  const current = { title: entry.title, text: entry.cause, action: entry.action }
  const replaced = WITHDRAWN_FAILURE_TEXT[code]
  const gb10Text = GB10_FAILURE_TEXT[code]
  const gb10Changed = gb10Text !== undefined || isCudaTrainingCode(code) || isTrainingCode(code)
  const first = ADDED_IN_FE06.includes(code) ? FE06 : ADDED_IN_4D3FF87.includes(code) ? R4D3FF87 : code === 'ARTIFACT_UPLOAD_FAILED' ? ARTIFACT_UPLOAD
    : ADDED_WITH_ADAPTER_CHAT.includes(code) ? ADAPTER_CHAT : A39C739
  if (OLD_MODEL_LIMIT_TEXT[code]) return history(failureKey(code), [
    withdraw(draft(first, OLD_MODEL_LIMIT_TEXT[code], failureApplicability(code)), MODEL_LIMIT_REASON, MODEL_LIMIT_UPDATE.at),
    draft(MODEL_LIMIT_UPDATE, current, failureApplicability(code)),
  ])
  const drafts: Draft[] = replaced ? [withdraw(draft(A39C739, replaced.body, failureApplicability(code, true)), replaced.reason, R4D3FF87.at)] : []
  const beforeGb10 = draft(replaced ? R4D3FF87 : first, gb10Text?.body ?? current, failureApplicability(code, true))
  drafts.push(...gb10Changed
    ? [withdraw(beforeGb10, gb10Text?.reason ?? GB10_APPLICABILITY_REASON), draft(GB10, current, failureApplicability(code))]
    : [beforeGb10])
  return history(failureKey(code), drafts)
}

// --- Registry ------------------------------------------------------------------------------------
const SUMMARY_GB10_REASON = '학습 안내의 “NVIDIA 학습 실측은 아직 0건” 문장이 DGX Spark GB10 제품 런타임 실측(95d796e)으로 사실과 달라졌습니다.'
const REGISTRY = new Map<string, Revision[]>()
for (const id of SECTION_IDS) {
  const drafts = id === 'summary' ? [withdraw(sectionDrafts[id], SUMMARY_GB10_REASON), republish(sectionDrafts[id], GB10)] : [sectionDrafts[id]]
  REGISTRY.set(`section.${id}`, history(`section.${id}`, drafts))
}
const CONFIG_DRAFTS: Record<Workload, Record<RuntimeBackend, Draft[]>> = {
  inference: Object.fromEntries(BACKENDS.map(backend => [backend, [inference[backend]]])) as Record<RuntimeBackend, Draft[]>,
  lora: training('lora'), qlora: training('qlora'),
}
for (const workload of WORKLOADS) {
  for (const backend of BACKENDS) REGISTRY.set(configKey(workload, backend), history(configKey(workload, backend), CONFIG_DRAFTS[workload][backend]))
}
for (const entry of FAILURES) REGISTRY.set(failureKey(entry.code), failureHistory(entry))

export const GUIDE_KEYS = [...REGISTRY.keys()]

/** Every revision of a key, newest first (empty when the key has no reviewed content). */
export function revisionsOf(key: string): Revision[] {
  return REGISTRY.get(key) ?? []
}

/** The revision a reader sees by default: the newest published one, else the newest (withdrawn) one. */
export function currentOf(revisions: Revision[]): Revision | null {
  return revisions.find(revision => revision.status === 'published') ?? revisions[0] ?? null
}

export function currentRevision(key: string) {
  return currentOf(revisionsOf(key))
}

/** Where a withdrawn revision sends the reader: its replacement, else the newest earlier published one. */
export function fallbackOf(revision: Revision, revisions: Revision[]): Revision | null {
  if (revision.withdrawn?.replacedBy) return revisions.find(item => item.id === revision.withdrawn?.replacedBy) ?? null
  return revisions.find(item => item.number < revision.number && item.status === 'published') ?? null
}

export function revisionAnchor(key: string) {
  return `guide-rev-${key.replaceAll('.', '-')}`
}
