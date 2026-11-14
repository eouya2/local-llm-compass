// Test-only API payloads shaped like backend/openapi.json responses (Apple Silicon host, Metal first).
import type {
  Candidate, CapabilityReport, Consent, Fact, HardwareReport, Host, Job, JobResult, LogEntry, Plan, Recommendation,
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

const configuration = {
  schema_version: 'config-v1', backend: 'llama.cpp', backend_version: 'b12110', model_id: 'qwen3-0-6b', model_revision: REV,
  workload: 'inference', context_length: 4096, batch_size: 512, quantization: 'Q8_0',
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
  recommendation_id: 'rec_1', input: { host_id: 'host_1', report_id: 'report_1', workload: 'inference', priority: 'quality', min_context_tokens: 4096 },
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
      runtime: { profile_id: 'llama-cpp-b12110-metal-macos-aarch64', name: 'llama.cpp', version: 'b12110', backend: 'metal', source: 'https://example.com/llama.zip',
        checksum: DIGEST, download_bytes: 9 * 1024 ** 2, installed_bytes: 30 * 1024 ** 2, format: 'zip', entrypoint: 'llama-completion', source_revision: 'd'.repeat(40),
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

function log(sequence: number, message: string, level: LogEntry['level'] = 'info'): LogEntry {
  return { log_id: `log_${sequence}`, sequence, recorded_at: '2026-11-14T10:01:00Z', level, message }
}
export const logs: LogEntry[] = [
  log(1, 'GPU (metal, MTL0) inference succeeded: runtime llama-cpp-b12110-metal-macos-aarch64, model qwen3-0-6b'),
  log(2, 'GPU offload: device MTL0, 29/29 layers'),
  log(3, 'Performance: backend=metal device=MTL0 offloaded_layers=29/29 prompt_tokens=31 prompt_tokens_per_second=812.40 generated_tokens=96 generation_tokens_per_second=143.27 load_ms=412.00 prompt_format=chat thinking=off'),
  log(4, 'Output preview (52 characters of 52 bytes):\nGPU는 수천 개의 연산을 동시에 처리해 행렬 곱을 빠르게 수행합니다.'),
]
export const succeededResult: JobResult = {
  job_id: 'job_1', status: 'succeeded', execution_validation: 'PASSED', failure_code: null,
  artifacts: [{ artifact_id: 'output_1', kind: 'output', checksum: DIGEST, size_bytes: 52, media_type: 'text/plain' }],
}
export const failedResult: JobResult = { job_id: 'job_1', status: 'failed', execution_validation: 'NOT_TESTED', failure_code: 'RUNNER_START_FAILED', artifacts: [] }
