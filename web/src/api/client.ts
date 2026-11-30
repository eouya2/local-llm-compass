// Browser client for the backend API, mirroring tools/demo_flow.py: relative `/api/v1` base,
// JSON in and out, fresh POST keys by default, and no Authorization header (the web
// container's nginx adds the local owner credential to header-less requests).
import type {
  CapabilityReport, ChatMessage, ChatMessageCreate, ChatMessages, Consent, Diagnostic, Discovery, DiscoveryCreate, DiscoveryImport, ErrorBody,
  DatasetRecord, ErrorDetail, EvidenceBundle, Host, InstallCommand, Job, JobCreate, JobResult, LogEntry, ManualHardware, Plan, PlanSpeculative, Recommendation, RecommendationCreate,
  Guidebook, Snapshot, SnapshotRecommendationCreate, WorkloadAvailability,
} from './types'

export const API_BASE = '/api/v1'

// Polling cadence and limits (demo_flow.py defaults). Tests shorten pollMs.
export const timing = {
  pollMs: 2000,
  chatPollMs: 1000,
  connectTimeoutMs: 10 * 60_000,
  diagnosticTimeoutMs: 180_000,
  jobTimeoutMs: 1_800_000,
}

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly serverMessage: string | null
  readonly details: ErrorDetail[]
  readonly requestId: string | null

  constructor(status: number, code: string, serverMessage: string | null, details: ErrorDetail[] = [], requestId: string | null = null) {
    super(`${code}${status ? ` (HTTP ${status})` : ''}${serverMessage ? `: ${serverMessage}` : ''}`)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.serverMessage = serverMessage
    this.details = details
    this.requestId = requestId
  }
}

export function idempotencyKey() {
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
}

/** Keep the exact wire body and key together until job creation is confirmed. */
export type JobCreationRequest = Readonly<{ body: string; idempotencyKey: string }>
export function prepareJobCreation(value: JobCreate): JobCreationRequest {
  return Object.freeze({ body: JSON.stringify(value), idempotencyKey: idempotencyKey() })
}

async function errorFrom(response: Response) {
  let body: Partial<ErrorBody> | null = null
  try { body = await response.json() as Partial<ErrorBody> } catch { body = null }
  const details = Array.isArray(body?.details) ? body.details.filter(d => d && typeof d.code === 'string') : []
  return new ApiError(response.status, typeof body?.code === 'string' ? body.code : 'HTTP_ERROR',
    typeof body?.message === 'string' ? body.message : null, details, typeof body?.request_id === 'string' ? body.request_id : null)
}

async function call<T>(method: 'GET' | 'POST', path: string, body?: unknown, signal?: AbortSignal, request?: JobCreationRequest): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  let payload: string | undefined
  if (method === 'POST') {
    headers['Idempotency-Key'] = request?.idempotencyKey ?? idempotencyKey()
    headers['Content-Type'] = 'application/json'
    payload = request?.body ?? JSON.stringify(body ?? {})
  }
  let response: Response
  try {
    response = await fetch(API_BASE + path, { method, headers, body: payload, signal, credentials: 'same-origin' })
  } catch (error) {
    if (signal?.aborted) throw error
    throw new ApiError(0, 'NETWORK', null)
  }
  if (!response.ok) throw await errorFrom(response)
  const text = await response.text()
  return (text ? JSON.parse(text) : null) as T
}

const id = encodeURIComponent

/** Job references, never prompts, tokens or local paths, are safe to keep in navigation URLs. */
export function isJobId(value: string | null): value is string {
  return value !== null && /^job_[A-Za-z0-9_-]{1,128}$/.test(value)
}

export const api = {
  listHosts: (signal?: AbortSignal) => call<Host[]>('GET', '/hosts', undefined, signal),
  getHost: (hostId: string, signal?: AbortSignal) => call<Host>('GET', `/hosts/${id(hostId)}`, undefined, signal),
  createHost: (name: string) => call<Host>('POST', '/hosts', { name }),
  /** A fresh one-time install code and per-OS commands; earlier unused codes of the host stop working. */
  createInstallCommand: (hostId: string) => call<InstallCommand>('POST', `/hosts/${id(hostId)}/install-command`, {}),
  startDiagnostic: (hostId: string) => call<Diagnostic>('POST', `/hosts/${id(hostId)}/diagnostics`),
  getDiagnostic: (hostId: string, diagnosticId: string, signal?: AbortSignal) =>
    call<Diagnostic>('GET', `/hosts/${id(hostId)}/diagnostics/${id(diagnosticId)}`, undefined, signal),
  getCapabilityReport: (hostId: string, reportId: string, signal?: AbortSignal) =>
    call<CapabilityReport>('GET', `/hosts/${id(hostId)}/capabilities/${id(reportId)}`, undefined, signal),
  getWorkloadAvailability: (hostId: string, reportId: string, signal?: AbortSignal) =>
    call<WorkloadAvailability>('GET', `/hosts/${id(hostId)}/workload-availability?report_id=${id(reportId)}`, undefined, signal),
  getGuidebook: (signal?: AbortSignal) => call<Guidebook>('GET', '/guidebook', undefined, signal),
  listDatasets: (signal?: AbortSignal) => call<DatasetRecord[]>('GET', '/datasets', undefined, signal),
  /** Manual, user-reported hardware for a non-executable preview (never an observation). */
  createSnapshot: (manual: ManualHardware) => call<Snapshot>('POST', '/hardware-snapshots', { manual }),
  createRecommendation: (value: RecommendationCreate | SnapshotRecommendationCreate, signal?: AbortSignal) =>
    call<Recommendation>('POST', '/recommendations', value, signal),
  /** `speculative`: plan with the recommendation's draft grant (default), without a draft (off) or with a measurement draft (probe);
   * `draftTokens` leases the draft with that many draft tokens (409 when the plan has no draft). */
  generatePlan: (hostId: string, recommendationId: string, candidateId: string, signal?: AbortSignal, speculative: PlanSpeculative = 'default', draftTokens: number | null = null) =>
    call<Plan>('POST', '/installation-plans/generate',
      { host_id: hostId, recommendation_id: recommendationId, candidate_id: candidateId, ...(speculative === 'default' ? {} : { speculative }),
        ...(draftTokens === null ? {} : { draft_tokens: draftTokens }) }, signal),
  createConsent: (plan: Plan, signal?: AbortSignal) =>
    call<Consent>('POST', `/installation-plans/${id(plan.plan_id)}/consents`, { plan_version: plan.version, plan_digest: plan.digest }, signal),
  createJob: (request: JobCreationRequest, signal?: AbortSignal) => call<Job>('POST', '/jobs', undefined, signal, request),
  getJob: (jobId: string, signal?: AbortSignal) => call<Job>('GET', `/jobs/${id(jobId)}`, undefined, signal),
  cancelJob: (jobId: string, signal?: AbortSignal) => call<Job | JobResult>('POST', `/jobs/${id(jobId)}/cancel`, undefined, signal),
  getJobLogs: (jobId: string, afterSequence: number, signal?: AbortSignal) =>
    call<LogEntry[]>('GET', `/jobs/${id(jobId)}/logs?limit=100&after_sequence=${afterSequence}`, undefined, signal),
  /** One page of this owner's jobs in job-id order (the backend's order; jobs carry no creation time). */
  listJobs: (afterId: string | null, signal?: AbortSignal) =>
    call<Job[]>('GET', `/jobs?limit=100${afterId ? `&after_id=${id(afterId)}` : ''}`, undefined, signal),
  getRecommendation: (recommendationId: string, signal?: AbortSignal) =>
    call<Recommendation>('GET', `/recommendations/${id(recommendationId)}`, undefined, signal),
  getPlan: (planId: string, signal?: AbortSignal) => call<Plan>('GET', `/installation-plans/${id(planId)}`, undefined, signal),
  /** BE-06 evidence bundle of one job (an audited export, hence POST). */
  exportEvidenceBundle: (jobId: string) => call<EvidenceBundle>('POST', `/jobs/${id(jobId)}/evidence-bundle`),
  /** Owner download of a server-stored adapter file (plain navigation: nginx adds the owner credential). */
  artifactDownloadUrl: (jobId: string, artifactId: string) => `${API_BASE}/jobs/${id(jobId)}/artifacts/${id(artifactId)}`,
  getJobResult: (jobId: string, signal?: AbortSignal) => call<JobResult>('GET', `/jobs/${id(jobId)}/result`, undefined, signal),
  sendChatMessage: (jobId: string, value: ChatMessageCreate, signal?: AbortSignal) => call<ChatMessage>('POST', `/jobs/${id(jobId)}/chat/messages`, value, signal),
  /** Chat messages oldest first; only those after `afterMessageId` when given. */
  getChatMessages: (jobId: string, afterMessageId: string | null, signal?: AbortSignal) =>
    call<ChatMessages>('GET', `/jobs/${id(jobId)}/chat/messages${afterMessageId ? `?after=${id(afterMessageId)}` : ''}`, undefined, signal),
  /** Search allowlisted Hugging Face publishers (C7); nothing is written to the catalog. */
  discoverModels: (value: DiscoveryCreate, signal?: AbortSignal) => call<Discovery>('POST', '/model-discovery', value, signal),
  /** Add records of a discovery to the catalog as active `origin: discovered` models. */
  importDiscoveredModels: (discoveryId: string, modelIds: string[]) =>
    call<DiscoveryImport>('POST', `/model-discovery/${id(discoveryId)}/import`, { model_ids: modelIds }),
}

/** All log entries after `afterSequence`, following pages of 100. */
export async function fetchLogsAfter(jobId: string, afterSequence: number, signal?: AbortSignal) {
  const entries: LogEntry[] = []
  let after = afterSequence
  for (;;) {
    const page = await api.getJobLogs(jobId, after, signal)
    entries.push(...page)
    if (page.length < 100) return entries
    after = page[page.length - 1].sequence
  }
}

/** Every job of this owner, following pages of 100. */
export async function fetchAllJobs(signal?: AbortSignal) {
  const jobs: Job[] = []
  let after: string | null = null
  for (;;) {
    const page = await api.listJobs(after, signal)
    jobs.push(...page)
    if (page.length < 100) return jobs
    after = page[page.length - 1].job_id
  }
}

export function sleep(ms: number, signal?: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal?.aborted) { reject(signal.reason); return }
    const timer = setTimeout(() => { signal?.removeEventListener('abort', abort); resolve() }, ms)
    function abort() { clearTimeout(timer); reject(signal?.reason) }
    signal?.addEventListener('abort', abort, { once: true })
  })
}

export class PollTimeout extends Error {
  constructor() { super('poll timed out'); this.name = 'PollTimeout' }
}

/** Call `fetchValue` every timing.pollMs until `done` holds; throws PollTimeout after `timeoutMs`. */
export async function poll<T>(fetchValue: () => Promise<T>, done: (value: T) => boolean, timeoutMs: number, signal?: AbortSignal,
  onValue?: (value: T) => void) {
  const deadline = Date.now() + timeoutMs
  for (;;) {
    const value = await fetchValue()
    onValue?.(value)
    if (done(value)) return value
    if (Date.now() >= deadline) throw new PollTimeout()
    await sleep(timing.pollMs, signal)
  }
}
