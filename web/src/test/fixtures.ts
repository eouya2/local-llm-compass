// Test-only API payloads shaped like backend/openapi.json responses (Apple Silicon host, Metal first).
import type {
  Candidate, CapabilityReport, ChatMessage, Consent, DiscoveredModel, Discovery, Fact, HardwareReport, Host, Job, JobResult, LeaseExtraArtifact, LogEntry, Plan, Recommendation, WorkloadAvailability,
} from '../api/types'

const GIB = 1024 ** 3
const REV = 'afe8ad3577aa22500b3cd1c880f153b3b0e1cae8'
const DIGEST = 'sha256:' + 'a'.repeat(64)

function fact<T>(value: T): Fact<T> {
  return { value, status: 'observed', evidence_id: 'probe', confidence: 'high', reason: null }
}
function unknown<T>(): Fact<T> {
  return { value: null, status: 'unknown', evidence_id: null, confidence: 'unknown', reason: 'not_collected' }
}

export const host: Host = { name: '내 맥', host_id: 'host_1', owner_id: 'owner', connection: 'never_connected', latest_report_id: null }
export const onlineHost: Host = { ...host, connection: 'online' }

export const report: HardwareReport = {
  schema_version: '0.2.0', report_id: 'report_1', report_kind: 'observation', created_at: '2026-11-14T10:00:00Z',
  system: { os: fact('macos'), os_version: fact('27.2'), architecture: fact('aarch64'), execution_context: unknown() },
  cpu: { model: fact('Apple M5 Max'), physical_cores: fact(18), logical_cores: fact(18), memory_pool_ids: ['shared-0'] },
  memory: {
    environment_total_bytes: fact(128 * GIB), environment_available_bytes: fact(96 * GIB),
    pools: [{ id: 'shared-0', kind: 'shared_system', scope: 'execution_environment', total_bytes: fact(128 * GIB), available_bytes: fact(96 * GIB), evidence_ids: [] }],
  },
  gpu_inventory: {
    status: 'complete', evidence_ids: [],
    devices: [{ id: 'gpu-0', vendor: fact('apple'), model: fact('Apple M5 Max'), device_kind: unknown(), architecture: unknown(), driver_version: unknown(), memory_pool_ids: ['shared-0'], addressable_memory_limit_bytes: unknown() }],
  },
  storage: { evidence_ids: [], volumes: [{ id: 'home', role: 'user_data', scope: 'execution_environment', total_bytes: fact(2000 * GIB), available_bytes: fact(512 * GIB), medium: fact('ssd'), evidence_ids: [] }] },
}
export const capability: CapabilityReport = { diagnostic_id: 'diag_1', report, host_id: 'host_1', received_at: '2026-11-14T10:00:01Z' }
export const workloadAvailability: WorkloadAvailability = {
  host_id: 'host_1', report_id: 'report_1',
  dataset: { dataset_id: 'compass-ko-sample-v1', revision: 'a'.repeat(40), format: 'jsonl-chat-v1', checksum: `sha256:${'b'.repeat(64)}`, source: 'https://github.com/eouya2/local-llm-compass', split: 'train', license: 'CC0-1.0' },
  training: {
    lora: { available: true, reason: null, detail: '현재 진단에서 실측 지원 후보 1개를 확인했습니다.', candidate_count: 1 },
    qlora: { available: false, reason: 'insufficient_resources', detail: '실측 지원 설정이 있으나 현재 가용 메모리가 부족합니다.', candidate_count: 0 },
  },
  local_agent: { connected: true, model_chat: true, local_tools: false, detail: '런타임 에이전트 연결됨. 모델이 로드된 상태를 뜻하지 않습니다.' },
}

const configuration = {
  schema_version: 'config-v1', backend: 'llama.cpp', backend_version: 'b12110', model_id: 'qwen3-0-6b', model_revision: REV,
  workload: 'inference', context_length: 8192, batch_size: 512, quantization: 'Q8_0',
} as const
export const metalCandidate: Candidate = {
  candidate_id: 'cand_metal', configuration, estimated_memory_bytes: 2 * GIB, confidence: 'low', reasons: ['GPU 메모리 예산 안에서 실행 가능'],
  execution_validation: 'NOT_TESTED', runtime: { profile_id: 'llama-cpp-b12110-metal-macos-aarch64', backend: 'metal', device_id: 'gpu-0' },
}
export const cpuCandidate: Candidate = {
  ...metalCandidate, candidate_id: 'cand_cpu', reasons: ['CPU 메모리 예산 안에서 실행 가능'],
  runtime: { profile_id: 'llama-cpp-b12110-cpu-macos-aarch64', backend: 'cpu', device_id: 'cpu' },
}
const recommendationBase = {
  recommendation_id: 'rec_1', input: { host_id: 'host_1', report_id: 'report_1', workload: 'inference', priority: 'quality', purpose: 'chat', live_search: true, min_context_tokens: 2048 },
  algorithm_revision: 'b'.repeat(40), catalog_revision: 'c'.repeat(40),
} as const
export const readyRecommendation: Recommendation = { ...recommendationBase, status: 'ready', missing_fields: [], candidates: [metalCandidate, cpuCandidate] }
export const needsInformation: Recommendation = { ...recommendationBase, status: 'needs_information', missing_fields: ['memory_reservation_policy'], candidates: [] }
export const noCandidates: Recommendation = { ...recommendationBase, status: 'no_candidates', missing_fields: [], candidates: [] }

export const plan: Plan = {
  host_id: 'host_1', recommendation_id: 'rec_1', candidate_id: 'cand_metal', configuration, version: 1, plan_id: 'plan_1', digest: DIGEST,
  expires_at: '2026-11-14T10:30:00Z',
  changes: [
    { kind: 'package', name: 'llama.cpp', version: 'b12110', download_bytes: 9 * 1024 ** 2, privilege: 'user', description: 'Pinned llama.cpp runtime',
      runtime: { profile_id: 'llama-cpp-b12110-metal-macos-aarch64', name: 'llama.cpp', version: 'b12110', backend: 'metal', source: 'https://example.com/llama.tar.gz',
        checksum: DIGEST, download_bytes: 9 * 1024 ** 2, installed_bytes: 30 * 1024 ** 2, format: 'tar.gz', entrypoint: 'llama-completion', source_revision: 'd'.repeat(40),
        license: 'MIT', accelerator: { backend: 'metal', vendors: ['apple'], device: 'gpu-0' }, extra_artifacts: [] } },
    { kind: 'model', name: 'qwen3-0-6b', version: REV, download_bytes: 804753632, privilege: 'user', description: 'Pinned GGUF model',
      model: { model_id: 'qwen3-0-6b', revision: REV, source: 'https://example.com/model.gguf', checksum: DIGEST, size_bytes: 804753632, format: 'gguf', license: 'apache-2.0', gated: false } },
  ],
}
export const consent: Consent = { plan_version: 1, plan_digest: DIGEST, consent_id: 'consent_1', plan_id: 'plan_1', owner_id: 'owner', status: 'active', expires_at: '2026-11-14T10:30:00Z' }

export const queuedJob: Job = {
  host_id: 'host_1', recommendation_id: 'rec_1', candidate_id: 'cand_metal', plan_id: 'plan_1', consent_id: 'consent_1', configuration, dataset: null,
  input: { prompt: 'p', max_tokens: 128 }, job_id: 'job_1', owner_id: 'owner', status: 'queued', cancel_requested: false, retry_of_job_id: null,
}
export const runningJob: Job = { ...queuedJob, status: 'running' }
export const succeededJob: Job = { ...queuedJob, status: 'succeeded' }

// Chat mode (C3): the job's first prompt is message #1; replies carry their own timings.
export const chatJob: Job = { ...queuedJob, input: { prompt: '안녕하세요', max_tokens: 128, mode: 'chat', idle_timeout_seconds: 300 } }
export function userMessage(n: number, content: string): ChatMessage {
  return { message_id: `msg_${n}`, job_id: 'job_1', role: 'user', content, status: 'pending', reply_to: null, max_tokens: 128, performance: null, created_at: '2026-11-14T10:02:00Z' }
}
export function assistantMessage(n: number, replyTo: number, content: string, tokensPerSecond: number | null = 143.27): ChatMessage {
  return {
    message_id: `msg_${n}`, job_id: 'job_1', role: 'assistant', content, status: 'answered', reply_to: `msg_${replyTo}`, max_tokens: null, created_at: '2026-11-14T10:02:01Z',
    performance: tokensPerSecond === null ? null : { generation_tokens_per_second: tokensPerSecond, prompt_tokens_per_second: 812.4, generated_tokens: 42 },
  }
}

// Read-time measurement on this host (C4).
export const observedMetal: Candidate = {
  ...metalCandidate, observed_performance: { generation_tokens_per_second: 143.27, prompt_tokens_per_second: 812.4, job_id: 'job_0', measured_at: '2026-11-14T10:01:00Z' },
}

function log(sequence: number, message: string, level: LogEntry['level'] = 'info'): LogEntry {
  return { log_id: `log_${sequence}`, sequence, recorded_at: '2026-11-14T10:01:00Z', level, message }
}
export const logs: LogEntry[] = [
  log(1, 'GPU (metal, MTL0) inference succeeded: runtime llama-cpp-b12110-metal-macos-aarch64, model qwen3-0-6b'),
  log(2, 'GPU offload: device MTL0, 29/29 layers'),
  log(3, 'Performance: backend=metal device=MTL0 offloaded_layers=29/29 prompt_tokens=31 prompt_tokens_per_second=812.40 generated_tokens=96 generation_tokens_per_second=143.27 load_ms=412.00 prompt_format=chat thinking=off speculative=none'),
  log(4, 'Output preview (52 characters of 52 bytes):\nGPU는 수천 개의 연산을 동시에 처리해 행렬 곱을 빠르게 수행합니다.'),
]
export const succeededResult: JobResult = {
  job_id: 'job_1', status: 'succeeded', execution_validation: 'PASSED', failure_code: null,
  artifacts: [{ artifact_id: 'output_1', kind: 'output', checksum: DIGEST, size_bytes: 52, media_type: 'text/plain', file_name: null, stored: false }],
}
export const failedResult: JobResult = { job_id: 'job_1', status: 'failed', execution_validation: 'NOT_TESTED', failure_code: 'RUNNER_START_FAILED', artifacts: [] }

// MLX on the same Apple Silicon host (mlx-lm 0.32.2 profile: standalone CPython + pinned wheels).
const MIB = 1024 ** 2
const mlxConfiguration = { ...configuration, backend: 'mlx', backend_version: '0.32.2', model_id: 'qwen3-0-6b-mlx', quantization: '8bit' } as const
export const mlxCandidate: Candidate = {
  ...metalCandidate, candidate_id: 'cand_mlx', configuration: mlxConfiguration,
  runtime: { profile_id: 'mlx-lm-0.32.2-macos-aarch64', backend: 'mlx', device_id: 'gpu-0' },
}
function wheel(name: string, bytes: number): LeaseExtraArtifact {
  return { role: 'python_wheel', source: `https://files.pythonhosted.org/packages/${name}`, checksum: DIGEST, download_bytes: bytes, installed_bytes: bytes, format: 'wheel' }
}
const mlxFiles = [
  { path: 'config.json', size_bytes: 1000 },
  { path: 'tokenizer.json', size_bytes: 11 * MIB },
  { path: 'model.safetensors', size_bytes: 619 * MIB },
].map(file => ({ ...file, source: `https://huggingface.co/mlx-community/Qwen3-0.6B-8bit/resolve/${REV}/${file.path}`, checksum: DIGEST }))
const mlxModelBytes = mlxFiles.reduce((sum, file) => sum + file.size_bytes, 0)
export const mlxPlan: Plan = {
  ...plan, candidate_id: 'cand_mlx', configuration: mlxConfiguration,
  changes: [
    // The package totals include the wheels (24.4 MiB CPython + 32 MiB wheels; 80 MiB + 32 MiB installed).
    { kind: 'package', name: 'mlx-lm', version: '0.32.2', download_bytes: 25598083 + 32 * MIB, installed_bytes: 112 * MIB, privilege: 'user', description: 'Pinned mlx-lm runtime',
      runtime: { profile_id: 'mlx-lm-0.32.2-macos-aarch64', name: 'mlx-lm', version: '0.32.2', backend: 'mlx',
        source: 'https://github.com/astral-sh/python-build-standalone/releases/download/20261110/cpython-3.13.18+20261110-aarch64-apple-darwin-install_only.tar.gz',
        checksum: DIGEST, download_bytes: 25598083, installed_bytes: 80 * MIB, format: 'tar.gz', entrypoint: 'python/bin/python3.13', source_revision: 'e'.repeat(40),
        license: 'MIT', accelerator: { backend: 'mlx', vendors: ['apple'], execution_contexts: ['native_host'], min_driver_version: null, device: 'gpu' },
        extra_artifacts: [wheel('mlx', 20 * MIB), wheel('mlx_metal', 10 * MIB), wheel('mlx_lm', 2 * MIB)] } },
    { kind: 'model', name: 'qwen3-0-6b-mlx', version: REV, download_bytes: mlxModelBytes, privilege: 'user', description: 'Pinned MLX model files',
      model: { model_id: 'qwen3-0-6b-mlx', revision: REV, source: `https://huggingface.co/mlx-community/Qwen3-0.6B-8bit/tree/${REV}`, checksum: DIGEST,
        size_bytes: mlxModelBytes, format: 'mlx', license: 'apache-2.0', gated: false, files: mlxFiles } },
  ],
}
export const mlxLogs: LogEntry[] = [
  log(1, 'GPU (mlx, gpu) inference succeeded: runtime mlx-lm-0.32.2-macos-aarch64, model qwen3-0-6b-mlx'),
  log(2, 'Performance: backend=mlx device=gpu offloaded_layers=unknown prompt_tokens=31 prompt_tokens_per_second=1204.55 generated_tokens=96 generation_tokens_per_second=450.20 load_ms=unknown prompt_format=chat_template thinking=disabled speculative=none'),
  log(3, 'MLX peak memory: 0.689 GB'),
  log(4, 'Output preview (52 characters of 52 bytes):\nGPU는 수천 개의 연산을 동시에 처리해 행렬 곱을 빠르게 수행합니다.'),
]

// Hugging Face discovery (C7) and evidence-labelled candidates (C8). Repos, sizes and estimates are
// made-up test values, not Hugging Face or measurement data.
const GEMMA_REV = 'b'.repeat(40)
const gemmaHf = { repo: 'ggml-org/gemma-3-1b-it-GGUF', url: 'https://huggingface.co/ggml-org/gemma-3-1b-it-GGUF', downloads: 12000, likes: 40, fetched_at: '2026-11-15T09:00:00Z' }
const gemmaEstimate = { context_length: 8192, memory_bytes: 1.6 * GIB, generation_tokens_per_second: 180.44, quality_score: 0.412, platform_id: 'apple-m5-max', backend: 'metal' }
export const discoveredGemma: DiscoveredModel = {
  model_id: 'hf-ggml-org-gemma-3-1b-it-gguf-gemma-3-1b-it-q8-0', revision: GEMMA_REV, format: 'gguf', quantization: 'Q8_0', size_bytes: 1069 * MIB,
  license: 'apache-2.0', gated: false, source: `https://huggingface.co/ggml-org/gemma-3-1b-it-GGUF/resolve/${GEMMA_REV}/gemma-3-1b-it-Q8_0.gguf`, checksum: DIGEST,
  access_conditions: null, support_evidence: [], origin: 'discovered',
  architecture: { family: 'gemma3', parameters: 999_885_952, layers: 26, kv_heads: 1, head_dim: 256, context_length: 32768, bits_per_weight: 8.97 },
  hf: gemmaHf, files: null, in_catalog: false, estimate: gemmaEstimate,
}
export const discoveredQwen: DiscoveredModel = {
  ...discoveredGemma, model_id: 'hf-qwen-qwen3-4b-gguf-qwen3-4b-q4-k-m', quantization: 'Q4_K_M', size_bytes: 2381 * MIB,
  source: `https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/${GEMMA_REV}/Qwen3-4B-Q4_K_M.gguf`,
  architecture: { family: 'qwen3', parameters: 4_022_468_096, layers: 36, kv_heads: 8, head_dim: 128, context_length: 40960, bits_per_weight: 4.97 },
  hf: { ...gemmaHf, repo: 'Qwen/Qwen3-4B-GGUF', url: 'https://huggingface.co/Qwen/Qwen3-4B-GGUF' },
  in_catalog: true, estimate: { ...gemmaEstimate, memory_bytes: 3.1 * GIB, generation_tokens_per_second: null, quality_score: null },
}
export const discovery: Discovery = {
  discovery_id: 'disc_1', format: 'gguf', query: 'gemma', publishers: ['ggml-org', 'Qwen'], fetched_at: '2026-11-15T09:00:00Z',
  status: 'completed', errors: [],
  found: [discoveredGemma, discoveredQwen],
  excluded: [
    { repo: 'google/gemma-3-27b-it-qat-q4_0-gguf', file: null, reason: 'gated' },
    { repo: 'Qwen/Qwen3-30B-A3B-GGUF', file: 'Qwen3-30B-A3B-Q4_K_M.gguf', reason: 'moe_not_estimated' },
  ],
}
// The discovered model ranked with estimated speed/quality next to a measured curated candidate.
export const measuredMetal: Candidate = { ...metalCandidate, evidence: { memory: 'measured', speed: 'measured', quality: 'measured' } }
export const estimatedGemma: Candidate = {
  ...metalCandidate, candidate_id: 'cand_gemma', configuration: { ...configuration, model_id: discoveredGemma.model_id, model_revision: GEMMA_REV, quantization: 'Q8_0' },
  reasons: ['측정값이 없어 속도·품질은 추정치를 사용했습니다'], evidence: { memory: 'estimated', speed: 'estimated', quality: 'estimated' },
}
export const evidenceRecommendation: Recommendation = { ...readyRecommendation, recommendation_id: 'rec_2', candidates: [measuredMetal, estimatedGemma] }
