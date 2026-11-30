import type { CandidateRuntime, Fact, HardwareReport, LeaseModel, LeaseRuntime, LogEntry, ModelFormat, RuntimeBackend } from './types'

const GIB = 1024 ** 3
const MIB = 1024 ** 2

export function formatBytes(value: number | null | undefined) {
  if (value === null || value === undefined) return '확인되지 않음'
  if (value >= GIB) return `${(value / GIB).toFixed(1)} GiB`
  if (value >= MIB) return `${Math.round(value / MIB).toLocaleString('ko-KR')} MiB`
  return `${value.toLocaleString('ko-KR')} bytes`
}

export function formatTime(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('ko-KR')
}

export const backendLabels: Record<RuntimeBackend, string> = { mlx: 'MLX', metal: 'Metal', cuda: 'CUDA', vulkan: 'Vulkan', cpu: 'CPU' }

/** A measured tokens-per-second figure for display: one decimal, e.g. "143.3". */
export function formatTokensPerSecond(value: number) {
  return value.toFixed(1)
}

export function runtimeLabel(runtime: Pick<CandidateRuntime, 'backend'>) {
  return runtime.backend === 'cpu' ? 'CPU' : `GPU · ${backendLabels[runtime.backend]}`
}

export function deviceLabel(runtime: CandidateRuntime) {
  return runtime.backend === 'cpu' ? 'CPU' : `${backendLabels[runtime.backend]} · 장치 ${runtime.device_id}`
}

/** Count and download size of a lease runtime's Python wheels (the MLX profile's extra artifacts):
 * a breakdown only — the plan's package change already counts them in its byte totals. */
export function pythonWheels(runtime: LeaseRuntime) {
  const wheels = runtime.extra_artifacts.filter(artifact => artifact.role === 'python_wheel' || artifact.format === 'wheel')
  return { count: wheels.length, bytes: wheels.reduce((sum, wheel) => sum + (wheel.download_bytes ?? 0), 0) }
}

/** Count and total size of a model's files: the MLX manifest's file list, else the single GGUF file. */
export function modelFiles(model: LeaseModel) {
  if (!model.files?.length) return { count: 1, bytes: model.size_bytes }
  return { count: model.files.length, bytes: model.files.reduce((sum, file) => sum + file.size_bytes, 0) }
}

/** The value of an observed (or user-reported) fact; null for unknown/not applicable facts. */
export function factValue<T>(fact: Fact<T> | undefined): T | null {
  if (!fact || (fact.status !== 'observed' && fact.status !== 'reported')) return null
  return fact.value
}

const poolKinds = { system_ram: '시스템 RAM', shared_system: 'CPU·GPU 공유 메모리', dedicated_vram: '전용 VRAM', unknown: '종류 미확인' }
const volumeRoles = { user_data: '사용자 데이터', system: '시스템' }
const os = { macos: 'macOS', linux: 'Linux', windows: 'Windows' } as Record<string, string>

export type HardwareSummary = {
  system: string
  cpu: string
  cores: string
  ram: string
  ramAvailable: string
  gpuStatus: HardwareReport['gpu_inventory']['status']
  gpus: { id: string; name: string; driver: string; memory: string }[]
  storage: { id: string; label: string; value: string }[]
}

const unknown = '확인되지 않음'

/** Display text for the parts of an HW-01 report the flow shows; unknown facts stay unknown. */
export function summarizeReport(report: HardwareReport): HardwareSummary {
  const osName = factValue(report.system.os)
  const system = [osName ? os[osName] ?? osName : null, factValue(report.system.os_version), factValue(report.system.architecture)]
    .filter(Boolean).join(' ') || unknown
  const physical = factValue(report.cpu.physical_cores)
  const logical = factValue(report.cpu.logical_cores)
  const pools = new Map(report.memory.pools.map(pool => [pool.id, pool]))
  return {
    system,
    cpu: factValue(report.cpu.model) ?? unknown,
    cores: physical || logical ? [physical && `물리 ${physical}코어`, logical && `논리 ${logical}코어`].filter(Boolean).join(' · ') : unknown,
    ram: formatBytes(factValue(report.memory.environment_total_bytes)),
    ramAvailable: formatBytes(factValue(report.memory.environment_available_bytes)),
    gpuStatus: report.gpu_inventory.status,
    gpus: report.gpu_inventory.devices.map(device => {
      const vendor = factValue(device.vendor)
      const model = factValue(device.model)
      const memory = device.memory_pool_ids.map(poolId => pools.get(poolId)).filter(pool => pool !== undefined)
        .map(pool => `${poolKinds[pool.kind]} · 사용 가능 ${formatBytes(factValue(pool.available_bytes))} / ${formatBytes(factValue(pool.total_bytes))}`)
      return {
        id: device.id,
        name: [model ?? 'GPU 모델 미확인', vendor ? `(${vendor})` : null].filter(Boolean).join(' '),
        driver: factValue(device.driver_version) ?? unknown,
        memory: memory.join(', ') || unknown,
      }
    }),
    storage: (report.storage?.volumes ?? []).map(volume => {
      const medium = factValue(volume.medium)
      return {
        id: volume.id,
        label: `저장공간 (${volumeRoles[volume.role]})`,
        value: `사용 가능 ${formatBytes(factValue(volume.available_bytes))} / ${formatBytes(factValue(volume.total_bytes))}${medium ? ` · ${medium.toUpperCase()}` : ''}`,
      }
    }),
  }
}

/** Model formats this host's runtimes can run: GGUF (llama.cpp) everywhere, MLX on Apple Silicon macOS only. */
export function hostModelFormats(report: HardwareReport): ModelFormat[] {
  const appleSilicon = factValue(report.system.os) === 'macos' && ['aarch64', 'arm64'].includes(factValue(report.system.architecture) ?? '')
  // Apple Silicon runs MLX first (measured faster than llama.cpp Metal): search MLX by default.
  return appleSilicon ? ['mlx', 'gguf'] : ['gguf']
}

/** Total parameter count in a short form: 596M, 1.0B, 8.2B (999.9M rounds up to 1.0B, not 1,000M). */
export function formatParameters(value: number | null | undefined) {
  if (value === null || value === undefined) return '확인되지 않음'
  const millions = Math.round(value / 1e6)
  return millions >= 1000 ? `${(value / 1e9).toFixed(1)}B` : `${millions}M`
}

export type Performance = Record<string, string>
export type Offload = { device: string; offloaded: string; total: string }

// Agent log lines (compass_agent job_worker): one "Performance: key=value ..." line (llama.cpp's or
// mlx_lm's own counters; a value the runtime does not report, e.g. MLX load_ms/offloaded_layers, is
// "unknown"), "GPU offload: device MTL0, 29/29 layers" (llama.cpp GPU only), "MLX peak memory: 0.689 GB"
// (mlx_lm's own figure) and an "Output preview (...):\n<text>" entry.
const PERFORMANCE = /^Performance: (.+)$/m
const OFFLOAD = /GPU offload: device (\S+), (\w+)\/(\w+) layers/
const PREVIEW = /^Output preview \(([^)]*)\):\n([\s\S]*)$/
const PEAK_MEMORY = /^MLX peak memory: (\S+) GB$/m

export function parsePerformance(logs: LogEntry[]): Performance | null {
  for (const entry of logs) {
    const match = PERFORMANCE.exec(entry.message)
    if (match) return Object.fromEntries(match[1].split(/\s+/).filter(item => item.includes('='))
      .map(item => [item.slice(0, item.indexOf('=')), item.slice(item.indexOf('=') + 1)]))
  }
  return null
}

export function parseOffload(logs: LogEntry[]): Offload | null {
  for (const entry of logs) {
    const match = OFFLOAD.exec(entry.message)
    if (match) return { device: match[1], offloaded: match[2], total: match[3] }
  }
  return null
}

/** mlx_lm's reported peak memory in GB (10^9 bytes), verbatim; null when no such line was logged. */
export function parsePeakMemory(logs: LogEntry[]): string | null {
  for (const entry of logs) {
    const match = PEAK_MEMORY.exec(entry.message)
    if (match) return match[1]
  }
  return null
}

export function parseOutputPreview(logs: LogEntry[]) {
  for (const entry of logs) {
    const match = PREVIEW.exec(entry.message)
    if (match) return { note: match[1], text: match[2] }
  }
  return null
}

// "Draft acceptance: 96/120 drafted tokens accepted (80.0%)": llama-server's own draft_n /
// draft_n_accepted for a speculative run (a chat session logs the session totals).
const DRAFT_ACCEPTANCE = /^Draft acceptance: (\d+)\/(\d+) drafted tokens accepted \(([\d.]+)%\)$/m

export function parseDraftAcceptance(logs: LogEntry[]) {
  for (const entry of logs) {
    const match = DRAFT_ACCEPTANCE.exec(entry.message)
    if (match) return { accepted: Number(match[1]), drafted: Number(match[2]), percent: match[3] }
  }
  return null
}

// "Progress: phase=download stage=model done_bytes=… total_bytes=…": the agent's current step while a job
// runs; the latest line is the current state. Bytes are summed over the whole stage. Agents that predate
// the line send none, and phases or keys this client does not know are ignored.
const PROGRESS = 'Progress: '
const PHASES = ['download', 'verify', 'load', 'ready', 'generate', 'train', 'upload'] as const
const stageLabels = { runtime: '런타임', model: '모델', draft: '초안 모델', dataset: '학습 데이터', adapter: '어댑터' }
export type Progress = {
  phase: typeof PHASES[number]
  stage?: keyof typeof stageLabels
  doneBytes?: number
  totalBytes?: number
  iteration?: number
  iterations?: number
}

export function isProgressLine(entry: LogEntry) {
  return entry.message.startsWith(PROGRESS)
}

export function parseProgress(logs: LogEntry[]): Progress | null {
  const latest = logs.findLast(isProgressLine)
  if (!latest) return null
  const values = new Map(latest.message.slice(PROGRESS.length).split(/\s+/).filter(item => item.includes('='))
    .map((item): [string, string] => [item.slice(0, item.indexOf('=')), item.slice(item.indexOf('=') + 1)]))
  const phase = PHASES.find(item => item === values.get('phase'))
  if (!phase) return null
  const integer = (key: string) => /^\d+$/.test(values.get(key) ?? '') ? Number(values.get(key)) : undefined
  const stage = values.get('stage') ?? ''
  return {
    phase, stage: stage in stageLabels ? stage as Progress['stage'] : undefined,
    doneBytes: integer('done_bytes'), totalBytes: integer('total_bytes'), iteration: integer('iteration'), iterations: integer('iterations'),
  }
}

/** A Korean status line, e.g. "모델 받는 중 2,113 / 4,410 MiB (48%)". */
export function formatProgress(progress: Progress) {
  const { phase, doneBytes, totalBytes, iteration, iterations } = progress
  const stage = progress.stage ? stageLabels[progress.stage] : null
  const mib = (value: number) => Math.round(value / MIB).toLocaleString('ko-KR')
  const bytes = doneBytes === undefined ? ''
    : totalBytes ? ` ${mib(doneBytes)} / ${mib(totalBytes)} MiB (${Math.min(100, Math.round(doneBytes / totalBytes * 100))}%)` : ` ${mib(doneBytes)} MiB`
  switch (phase) {
    case 'download': return `${stage ?? '파일'} 받는 중${bytes}`
    case 'verify': return `받아 둔 ${stage ? `${stage} ` : ''}파일 확인 중${bytes}`
    // A single answer stays in this phase until the job ends.
    case 'load': return progress.stage === 'dataset' ? '학습 런타임과 데이터를 준비하는 중' : '모델을 메모리에 올려 실행하는 중'
    case 'ready': return '모델 준비 완료 · 메시지를 기다리는 중'
    case 'generate': return '답변 생성 중'
    case 'train': return iteration !== undefined && iterations ? `학습 ${iteration.toLocaleString('ko-KR')} / ${iterations.toLocaleString('ko-KR')} 스텝`
      : iterations ? `학습 중 · ${iterations.toLocaleString('ko-KR')} 스텝 (학습 전후 평가 포함)` : '학습 중'
    case 'upload': return `${stage ?? '결과'} 올리는 중${bytes}`
  }
}
