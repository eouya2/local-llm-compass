// Response and request shapes of the backend API (`/api/v1`), mirrored by hand from the
// components.schemas of backend/openapi.json. Field names and enums are kept verbatim.

export type Workload = 'inference' | 'lora' | 'qlora'
export type Priority = 'quality' | 'speed' | 'memory'
export type Purpose = 'chat' | 'coding' | 'reasoning' | 'docs'
export type HistoricalPurpose = Purpose | 'chat_ko'
export type Confidence = 'high' | 'medium' | 'low' | 'unknown'
export type ExecutionValidation = 'PASSED' | 'FAILED' | 'NOT_TESTED'
export type RuntimeBackend = 'cpu' | 'mlx' | 'metal' | 'cuda' | 'vulkan'

// Error, ErrorDetail
export type ErrorDetail = { field: string; code: string }
export type ErrorBody = {
  code: 'INVALID_REQUEST' | 'UNAUTHENTICATED' | 'FORBIDDEN' | 'NOT_FOUND' | 'CONFLICT' | 'NOT_IMPLEMENTED' | 'UNAVAILABLE'
  message: string
  request_id: string
  details?: ErrorDetail[]
}

// Host, HostCreate
export type Host = {
  name: string
  host_id: string
  owner_id: string
  connection: 'online' | 'offline' | 'never_connected'
  latest_report_id: string | null
}

// InstallCommand (POST /hosts/{host_id}/install-command, C14): a one-time install code (10 min) and one
// shell line per OS that downloads and runs the server's install script; the runner is created when the
// script exchanges the code, so the web never sees an enrollment secret.
export type InstallOs = 'macos' | 'linux' | 'wsl'
export type InstallCommand = { host_id?: string; install_code: string; expires_at: string; commands: Record<InstallOs, string>; downloads: Record<InstallOs, string>; limitations: string[] }

// Diagnostic
export type DiagnosticStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'timed_out'
export type Diagnostic = {
  diagnostic_id: string
  host_id: string
  status: DiagnosticStatus
  report_id: string | null
  error_code?: string | null
}

// HardwareReport (HW-01 v0.1.0/v0.2.0): only the parts the web shows are typed precisely.
export type FactStatus = 'observed' | 'reported' | 'reference' | 'synthetic' | 'unknown' | 'not_applicable'
export type Fact<T> = {
  value: T | null
  status: FactStatus
  evidence_id: string | null
  confidence: Confidence
  reason: string | null
}
export type MemoryPool = {
  id: string
  kind: 'system_ram' | 'shared_system' | 'dedicated_vram' | 'unknown'
  scope: string
  total_bytes: Fact<number>
  available_bytes: Fact<number>
  evidence_ids: string[]
}
export type GpuDevice = {
  id: string
  vendor: Fact<string>
  model: Fact<string>
  device_kind: Fact<string>
  architecture: Fact<string>
  driver_version: Fact<string>
  memory_pool_ids: string[]
  addressable_memory_limit_bytes: Fact<number>
}
export type StorageVolume = {
  id: string
  role: 'user_data' | 'system'
  scope: 'physical_host' | 'execution_environment' | 'unknown'
  total_bytes: Fact<number>
  available_bytes: Fact<number>
  medium: Fact<'ssd' | 'hdd'>
  evidence_ids: string[]
}
export type HardwareReport = {
  schema_version: '0.1.0' | '0.2.0'
  report_id: string
  report_kind: 'example' | 'observation'
  created_at: string
  system: {
    os: Fact<string>
    os_version: Fact<string>
    architecture: Fact<string>
    execution_context: Fact<string>
    [key: string]: Fact<unknown>
  }
  cpu: { model: Fact<string>; physical_cores: Fact<number>; logical_cores: Fact<number>; memory_pool_ids: string[] }
  memory: { environment_total_bytes: Fact<number>; environment_available_bytes: Fact<number>; pools: MemoryPool[] }
  gpu_inventory: { status: 'complete' | 'partial' | 'unknown'; evidence_ids: string[]; devices: GpuDevice[] }
  // Present from v0.2.0.
  storage?: { evidence_ids: string[]; volumes: StorageVolume[] }
}

// Report (GET /hosts/{host_id}/capabilities/{report_id})
export type CapabilityReport = { diagnostic_id: string; report: HardwareReport; host_id: string; received_at: string }

// Dataset
export type Dataset = { dataset_id: string; revision: string; format: 'jsonl-text-v1' | 'jsonl-chat-v1'; checksum: string; license: string; source: string; split: 'train' | 'validation' | 'test' }
export type DatasetRecord = Dataset & { active: boolean }

export type TrainingAvailability = { available: boolean; reason: string | null; detail: string; candidate_count: number }
export type WorkloadAvailability = {
  host_id: string
  report_id: string
  dataset: Dataset | null
  training: { lora: TrainingAvailability; qlora: TrainingAvailability }
  local_agent: { connected: boolean; model_chat: boolean; local_tools: false; detail: string }
}
export type Guidebook = {
  schema_version: 'guidebook-v1'
  title: string
  chapters: { chapter_id: string; title: string; markdown: string }[]
}

// RecommendationCreate, Recommendation, Candidate, CandidateRuntime, Configuration
export type RecommendationCreate = {
  host_id: string
  report_id: string
  workload: Workload
  priority: Priority
  purpose?: Purpose
  live_search?: boolean
  card_repo?: string | null
  dataset?: Dataset | null
  min_context_tokens?: number | null
}
// Manual hardware input: user-reported values, null = unknown (never 0). A snapshot only
// yields a non-executable recommendation preview; plans, consent and jobs need a diagnosis.
export type ManualHardware = {
  os: 'windows' | 'linux' | 'macos' | null
  architecture: 'x86_64' | 'aarch64' | null
  ram_total_bytes: number | null
  gpu_name: string | null
  provenance: 'user_report'
}
export type Snapshot = { snapshot_id: string; owner_id: string; manual: ManualHardware; executable: false }
export type SnapshotRecommendationCreate = Omit<RecommendationCreate, 'host_id' | 'report_id'> & { snapshot_id: string }
export type Configuration = {
  schema_version: 'config-v1'
  backend: 'llama.cpp' | 'mlx' | 'pytorch'
  backend_version: string
  model_id: string
  model_revision: string
  workload: Workload
  context_length: number
  batch_size: number
  quantization: string | null
  training?: { dataset_revision: string; lora_rank: number; iters: number; max_seq_length: number; num_layers: number }
}
export type CandidateRuntime = { profile_id: string; backend: RuntimeBackend; device_id: string }
// Read-time measurement from this host's most recent succeeded job with the same model revision,
// runtime backend and context (parsed from its `Performance:` log line); never part of ranking.
export type ObservedPerformance = {
  generation_tokens_per_second: number
  prompt_tokens_per_second: number | null
  job_id: string
  measured_at: string
}
// Where a candidate's memory, speed and quality figures come from (C8): measured on our hardware
// (REC08 evidence) or estimated; null = the field has no value. memory_basis says how memory was
// obtained: measured at this context, extrapolated from a shorter measured context, borrowed from
// another machine class, or fitted from parameters + quantization (absent on older servers).
export type EvidenceKind = 'measured' | 'estimated'
export type MemoryBasis = 'measured' | 'extrapolated' | 'borrowed' | 'fitted'
export type CandidateEvidence = {
  memory: EvidenceKind | null; memory_basis?: MemoryBasis | null; speed: EvidenceKind | null; quality: EvidenceKind | null
}
export type MetricSource = 'measured' | 'leaderboard' | 'model_card'
export type PerformanceMetric = { benchmark: string; value: number; source: MetricSource; url: string; comparison_group: string }
export type GenerationDefaults = {
  temperature?: number | null; top_p?: number | null; top_k?: number | null; min_p?: number | null
  repetition_penalty?: number | null; presence_penalty?: number | null; max_new_tokens_hint?: number | null; source: string
}
export type Candidate = {
  candidate_id: string
  configuration: Configuration
  estimated_memory_bytes: number | null
  confidence: Confidence
  reasons: string[]
  execution_validation: ExecutionValidation
  runtime: CandidateRuntime
  // The server-paired draft model for speculative decoding; absent when the candidate runs without one.
  speculative?: CandidateSpeculative | null
  observed_performance?: ObservedPerformance | null
  evidence?: CandidateEvidence | null
  source?: 'curated' | 'live'
  model_info?: { name: string; repo: string | null; artifact_source?: string | null; parameters: number | null; active_parameters: number | null; size_bytes: number; quantization: string | null } | null
  metrics?: PerformanceMetric[]
  purpose_score?: { value: number; source: MetricSource; comparison_group: string; benchmarks: string[]; coverage?: number } | null
  generation_defaults?: GenerationDefaults | null
}
// Stored recommendations retain the original signed input; only a new request normalizes old chat_ko.
export type HistoricalRecommendationInput = Omit<RecommendationCreate, 'purpose'> & { purpose?: HistoricalPurpose; snapshot_id?: string | null }
export type Recommendation = {
  recommendation_id: string
  input: HistoricalRecommendationInput
  status: 'ready' | 'needs_information' | 'no_candidates'
  missing_fields: string[]
  candidates: Candidate[]
  algorithm_revision: string
  catalog_revision: string
  notices?: string[]
  exclusions?: { model_id?: string | null; repo?: string | null; reason: string; backend?: RuntimeBackend | null; detail?: string }[]
  live_search?: { status: 'completed' | 'partial' | 'disabled' | 'unavailable'; formats: ModelFormat[]; fetched_at: string | null; message: string | null; searched?: number; inspected?: number; accepted?: number; failed?: number; cached?: number; truncated?: boolean }
}

// Hugging Face discovery (C6 catalog record extension, C7 /model-discovery).
export type ModelFormat = 'gguf' | 'mlx'
export type ModelArchitecture = {
  family: string
  parameters: number
  layers: number
  kv_heads: number
  head_dim: number
  context_length: number
  bits_per_weight: number
  // MoE only: parameters one token runs through; null for a dense model.
  active_parameters?: number | null
  attention_layers?: number | null
  recurrent_state_bytes?: number | null
  cache_type?: 'attention' | 'hybrid' | 'unknown'
  is_moe?: boolean
  tensor_types?: number[]
}
export type HfSource = { repo: string; url: string; downloads: number; likes: number; fetched_at: string }
// Estimator output for the report's platform/backend (C8); every figure is an estimate, never a run on this PC.
export type DiscoveryEstimate = {
  context_length: number
  memory_bytes: number | null
  generation_tokens_per_second: number | null
  quality_score: number | null
  platform_id: string
  backend: string
}
export type DiscoveredModel = {
  model_id: string
  revision: string
  format: ModelFormat
  quantization: string | null
  size_bytes: number
  license: string
  gated: boolean
  source: string
  checksum: string
  access_conditions?: string | null
  support_evidence?: unknown[]
  origin?: 'curated' | 'discovered'
  architecture?: ModelArchitecture | null
  hf?: HfSource | null
  files?: LeaseModelFile[] | null
  in_catalog: boolean
  estimate?: DiscoveryEstimate | null
}
export type ExclusionReason = 'license_not_allowed' | 'gated' | 'architecture_unsupported' | 'moe_not_estimated' | 'split_gguf_unsupported'
  | 'no_allowed_quant' | 'no_chat_template' | 'too_large' | 'metadata_unreadable'
export type DiscoveryExclusion = { repo: string; file: string | null; reason: ExclusionReason }
// report_id: the owner's capability report, for estimates; context_length 512..131072 (server default 8192).
export type DiscoveryCreate = { format: ModelFormat; query?: string; limit?: number; report_id?: string; context_length?: number }
export type Discovery = {
  discovery_id: string
  format: ModelFormat
  query: string
  publishers: string[]
  found: DiscoveredModel[]
  excluded: DiscoveryExclusion[]
  status: 'completed' | 'partial'
  errors: string[]
  fetched_at: string
}
export type DiscoveryImport = { imported: string[] }

// Plan, PlanChange, LeaseModel, LeaseModelFile, LeaseRuntime, LeaseExtraArtifact, Consent
// MLX, safetensors snapshots and split GGUF use pinned file sets; single GGUF keeps `files` null.
export type LeaseModelFile = { path: string; source: string; checksum: string; size_bytes: number }
export type LeaseModel = {
  model_id: string
  revision: string
  source: string
  checksum: string
  size_bytes: number
  format: 'gguf' | 'mlx' | 'safetensors-snapshot'
  license: string
  gated: boolean
  files?: LeaseModelFile[] | null
  generation_defaults?: GenerationDefaults | null
}
export type LeaseRuntime = {
  profile_id: string
  name: 'llama.cpp' | 'mlx-lm' | 'pytorch'
  version: string
  backend: RuntimeBackend
  source: string
  checksum: string
  download_bytes: number
  installed_bytes: number
  format: 'tar.gz'
  entrypoint: string
  source_revision: string
  license: string
  accelerator: { backend: RuntimeBackend; vendors?: string[]; device?: string; [key: string]: unknown } | null
  extra_artifacts: LeaseExtraArtifact[]
}
// python_wheel belongs to fixed mlx-lm or pytorch Python-wheel profiles; never system pip.
export type LeaseExtraArtifact = {
  role: 'cuda_runtime' | 'python_wheel'
  source: string
  checksum: string
  download_bytes: number
  installed_bytes: number
  format: 'tar.gz' | 'wheel'
}
export type PlanChange = {
  kind: 'package' | 'image' | 'model' | 'configuration'
  name: string
  version: string
  download_bytes: number | null
  // Package changes: the runtime's installed size including its extra artifacts (wheels, cudart).
  installed_bytes?: number | null
  privilege: 'user' | 'administrator'
  description: string
  model?: LeaseModel | null
  runtime?: LeaseRuntime | null
  // Server plans only: the draft model change carries the Lease.speculative it grants.
  speculative?: LeaseSpeculative | null
}
export type Plan = {
  host_id: string
  recommendation_id: string
  candidate_id: string
  configuration: Configuration
  version: number
  changes: PlanChange[]
  plan_id: string
  digest: string
  expires_at: string
}
export type Consent = {
  plan_version: number
  plan_digest: string
  consent_id: string
  plan_id: string
  owner_id: string
  status: 'active' | 'revoked' | 'expired' | 'superseded'
  expires_at: string
}

// JobCreate, Job, LogEntry, JobResult, Artifact
export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'timed_out'
// mode "chat" keeps the model loaded: `prompt` is the first user message, `max_tokens` the per-reply
// cap, and the session ends after `idle_timeout_seconds` (60..3600, default 600) without a message.
export type JobMode = 'single' | 'chat'
export type JobInput = { prompt: string; max_tokens: number; mode?: JobMode; idle_timeout_seconds?: number }
export type JobCreate = {
  host_id: string
  recommendation_id: string
  candidate_id: string
  plan_id: string
  consent_id: string
  configuration: Configuration
  dataset: Dataset | null
  input: JobInput | null
}
export type Job = JobCreate & {
  job_id: string
  owner_id: string
  status: JobStatus
  cancel_requested: boolean
  retry_of_job_id: string | null
}
export type LogEntry = {
  log_id: string
  sequence: number
  recorded_at: string
  level: 'info' | 'warning' | 'error'
  message: string
}
export type Artifact = { artifact_id: string; kind: 'adapter' | 'output' | 'metrics'; checksum: string; size_bytes: number; media_type: string }
// Result artifacts: adapters are uploaded by the agent and served by GET /jobs/{job_id}/artifacts/{artifact_id}
// (`stored`); output/metrics stay metadata-only (`file_name` null, `stored` false).
export type ResultArtifact = Artifact & { file_name: string | null; stored: boolean }
type TrainingMetricsSummary = {
  workload: 'lora' | 'qlora'; iters: number; lora_rank: number; num_layers: number; batch_size: number; max_seq_length: number
  seconds: number; seconds_per_iter: number; peak_memory_bytes: number; peak_rss_bytes: number
  validation_loss_before: number; validation_loss_after: number
  keyword_hits_before: number; keyword_hits_after: number; eval_items: number; adapter_bytes: number
  // validation_prompt_responses: no prompt has expected keywords, so nothing is scored.
  evaluation_scope: 'training_facts_memorization' | 'validation_prompt_responses'
}
export type TrainingMetrics = TrainingMetricsSummary & {
  eval_results: { prompt: string; expected_keywords: string[]; before: string; after: string }[]
}
export type JobResult = {
  job_id: string
  status: 'succeeded' | 'failed' | 'cancelled' | 'timed_out'
  execution_validation: ExecutionValidation
  failure_code: string | null
  artifacts: ResultArtifact[]
  training_metrics?: TrainingMetrics | null
}

// ChatMessage (chat-mode jobs; message #1 is the job's first prompt)
export type ChatPerformance = { generation_tokens_per_second: number; prompt_tokens_per_second: number | null; generated_tokens: number; first_content_ms?: number | null }
export type ChatMessage = {
  message_id: string
  job_id: string
  role: 'user' | 'assistant'
  content: string
  status: 'pending' | 'answered' | 'failed'
  reply_to: string | null
  max_tokens: number | null
  performance: ChatPerformance | null
  created_at: string
}
export type ChatMessageCreate = { content: string; max_tokens?: number }
export type ChatMessages = { messages: ChatMessage[] }

// Speculative decoding (llama.cpp --draft / mlx-lm draft model): the draft is a pinned model of the target's format.
export type CandidateSpeculative = { draft_model_id: string; num_draft_tokens: number }
export type LeaseSpeculative = { draft_model: LeaseModel; num_draft_tokens: number }
// POST /installation-plans/generate `speculative`: `default` keeps the recommendation's draft grant, `off` plans
// without a draft, `probe` pairs a measurement draft with a candidate that has none (409 when none fits).
export type PlanSpeculative = 'default' | 'off' | 'probe'

// POST /jobs/{job_id}/evidence-bundle (BE-06): an allowlisted manifest whose checksum
// `python -m evidence_bundle bundle.json` (backend) verifies. No per-example evaluation content.
export type EvidenceManifest = {
  job: { id: string; status: JobStatus; workload: Workload; backend: string; backend_version: string; quantization: string | null; context_length: number; batch_size: number }
  model: { id: string; revision: string; checksum: string; format: string; license: string | null }
  runtime: { profile_id: string; name: string; version: string; backend: string; checksum: string; source_revision: string; license: string | null } | null
  training: { dataset_revision: string; lora_rank: number; iters: number; max_seq_length: number; num_layers: number } | null
  dataset: { id: string; revision: string; format: string; checksum: string; license: string | null; manifest_checksum: string | null } | null
  training_metrics: TrainingMetricsSummary | null
  performance: { backend: string; generation_tokens_per_second: number; prompt_tokens_per_second: number | null } | null
  artifacts: { kind: Artifact['kind']; file_name: string | null; checksum: string; size_bytes: number; stored: boolean }[]
  artifacts_absent_reason: 'none_recorded' | 'result_pending' | null
  reproduce: {
    cli: { command: 'python tools/demo_flow.py'; args: string[]; placeholders: Record<string, string> }
    api_steps: { method: 'GET' | 'POST' | 'PUT'; path: string; purpose: string }[]
    compare: string[]
    notes: string[]
  }
  [key: string]: unknown
}
export type EvidenceBundle = { schema_version: 'evidence-bundle-v3'; checksum: string; manifest: EvidenceManifest }
