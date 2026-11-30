// Auto-tuning (자동 튜닝) v2: measure one model per GPU engine with and without a draft model on this PC,
// one chat session per setting on prompts of the owner's purpose, and let the speculative decoding theory
// (Leviathan, Kalman, Matias, ICML 2023, Theorem 3.8, https://arxiv.org/abs/2211.17192) pick one extra
// draft-token count per engine. A port of the terminal app (agent/src/compass_agent/owner_api.py
// `tuning_variants`, tui.py `tune`); the wording of the result is kept identical to it.
import { api, fetchLogsAfter, PollTimeout, prepareJobCreation, sleep, timing, ApiError } from './client'
import { needsFreshReport } from './errors'
import { formatProgress, parseProgress } from './format'
import type { Candidate, ChatMessage, Job, JobStatus, LogEntry, Plan, PlanSpeculative, Purpose, Recommendation, RuntimeBackend } from './types'

export const TUNE_PROMPTS: Record<Purpose, readonly [string, string, string, string]> = {
  chat: [
    '로컬에서 언어 모델을 실행할 때의 장점과 주의할 점을 각각 세 가지씩 자세히 설명해 줘.',
    '비 오는 주말에 집에서 할 만한 활동 다섯 가지를 이유와 함께 자세히 추천해 줘.',
    '처음 운동을 시작하는 사람이 일주일 동안 따라 할 수 있는 계획을 요일별로 자세히 짜 줘.',
    '좋은 수면 습관을 만드는 방법을 구체적인 예와 함께 자세히 설명해 줘.',
  ],
  docs: [
    '다음 메모를 회의록 형식(안건, 결정, 할 일)으로 정리해 줘.\n'
      + '메모: 다음 주 화요일 출시 확정. QA는 금요일까지 회귀 테스트 완료. 디자인은 아이콘 교체안 두 가지 준비. '
      + '마케팅은 보도자료 초안 작성.',
    '아래 글을 세 문장으로 요약하고, 핵심 용어 다섯 개를 골라 각각 한 줄로 설명해 줘.\n\n'
      + '도시의 빈 옥상을 텃밭으로 바꾸는 시도가 늘고 있다. 옥상 텃밭은 여름철 건물 온도를 낮추고 빗물이 한꺼번에 '
      + '하수도로 몰리는 것을 줄인다. 주민들은 함께 작물을 기르며 이웃과 교류할 기회를 얻는다. 다만 건물의 하중을 미리 '
      + '계산해야 하고, 방수층이 손상되지 않도록 배수 설계를 꼼꼼히 해야 한다. 일부 지자체는 설치비 일부를 지원하고, '
      + '수확한 채소를 지역 푸드뱅크에 기부하는 프로그램도 운영한다. 전문가들은 작은 화분부터 시작해 관리 경험을 쌓은 '
      + '뒤 규모를 늘리라고 조언한다.',
    '아래 공지문을 더 정중하고 읽기 쉬운 문장으로 다시 써 줘. 날짜와 시간, 장소 같은 정보는 빠짐없이 그대로 유지해 줘.\n\n'
      + '공지: 엘리베이터 점검함. 11월 28일 오전 10시부터 오후 2시까지 사용 못 함. 무거운 짐 옮길 사람은 미리 하기 바람. '
      + '점검 중 비상 상황 생기면 관리사무소 내선 120으로 연락. 주차장 B2 출입구도 같은 시간에 막힘. 불편해도 협조 바람.',
    '아래 내용을 표(항목 | 담당 | 기한)로 정리하고, 표 아래에 주의할 점을 두 줄로 덧붙여 줘.\n\n'
      + '발표 자료 초안은 지수가 다음 주 월요일까지 만든다. 시연 영상은 민수가 수요일까지 찍고 편집한다. 예산표 검토는 '
      + '하은이 목요일까지 끝낸다. 리허설 장소 예약은 도윤이 내일까지 한다. 최종 자료 취합은 지수가 금요일 오전까지 한다.',
  ],
  coding: [
    'Python으로 문자열이 회문인지 확인하는 함수를 작성해 줘.',
    'Python으로 리스트에서 중복을 제거하되 처음 등장한 순서를 유지하는 함수를 작성해 줘.\n'
      + '입력이 [3, 1, 3, 2, 1]일 때의 실행 예시와 시간 복잡도도 적어 줘.',
    'JavaScript로 배열을 지정한 크기로 나누는 chunk 함수를 작성하고, 사용 예시와 간단한 테스트 코드도 함께 써 줘.',
    'Python dataclass로 할 일(Todo) 항목을 표현하고, 마감일 순으로 정렬해 출력하는 짧은 프로그램을 작성해 줘.',
  ],
  reasoning: [
    '17 × 24를 단계별로 계산해 줘.',
    '일반 표는 12,000원, 학생 표는 7,000원이야. 8장을 사서 76,000원을 냈다면 각각 몇 장일까?\n'
      + '계산 과정을 짧게 설명하고 합계로 검산해 줘.',
    '기차 A는 시속 80km, 기차 B는 시속 100km로 360km 떨어진 두 역에서 서로를 향해 동시에 출발했어. '
      + '언제, 어디에서 만나는지 단계별로 풀어 줘.',
    '1부터 100까지의 자연수 중 3의 배수이거나 5의 배수인 수의 합을 구하는 과정을 단계별로 설명해 줘.',
  ],
}
export const tunePurposeLabels: Record<Purpose, string> = { chat: '대화', docs: '문서 작업', coding: '코딩', reasoning: '추론·수학' }
export const TUNE_MAX_TOKENS = 128
export const TUNE_IDLE_SECONDS = 600
/** Closer medians cannot be told apart. */
export const TUNE_TIE = 0.05
/** An extra draft-token setting only when predicted at least 3% faster than the measured draft setting. */
export const TUNE_MIN_GAIN = 0.03
export const MIN_DRAFT_COST = 0.005
export const MAX_DRAFT_TOKENS = 8
const STORAGE_PREFIX = 'llm-compass.tuning-v2'
const MESSAGE_PAGE_SIZE = 200

export const engineLabels: Record<RuntimeBackend, string> = { mlx: 'MLX', metal: 'llama.cpp Metal', cuda: 'llama.cpp CUDA', vulkan: 'llama.cpp Vulkan', cpu: 'llama.cpp CPU' }
const TERMINAL: JobStatus[] = ['succeeded', 'failed', 'cancelled', 'timed_out']
const statusLabels: Record<JobStatus, string> = { queued: '대기', running: '실행 중', succeeded: '완료', failed: '실패', cancelled: '취소됨', timed_out: '시간 초과' }
// Trailing name parts that only say how a file was packaged, not which model it is.
const PACKAGING = /^(?:gguf|mlx|\d+bit|i?q\d\w*|[kmsl]|x+[sl]|[a-z]*fp\d+|b?f\d+|mixed)$/
const ACCEPTANCE = /Draft acceptance: (\d+)\/(\d+) drafted tokens accepted/

/** `draftTokens` is set only on the extra setting the theory step adds. */
export type TuningVariant = { engine: RuntimeBackend; draft: boolean; mode: PlanSpeculative; candidate: Candidate; draftTokens: number | null }
/** How a chat is planned: the plan mode, the draft-token override and the purpose it was tuned for. */
export type ChatSetting = { speculative: PlanSpeculative; draftTokens: number | null; purpose: Purpose }

/** The purpose the owner picked in the flow ('chat_ko' of older recommendations is 대화). */
export function flowPurpose(recommendation: Pick<Recommendation, 'input'>): Purpose {
  const purpose = recommendation.input.purpose
  return purpose === 'chat_ko' || !purpose ? 'chat' : purpose
}

/** The model's name without publisher, file format and quantization parts ('qwen3-8b'). */
export function modelStem(candidate: Candidate) {
  const name = (candidate.model_info?.repo || candidate.model_info?.name || candidate.configuration.model_id).split('/').at(-1) ?? ''
  const parts = name.toLowerCase().split(/[-_]+/).filter(Boolean)
  while (parts.length > 1 && PACKAGING.test(parts[parts.length - 1])) parts.pop()
  return parts.join('-')
}

/** The leading bit width a quantization name states (Q4_K_M and 4bit are both 4), or null. */
export function weightBits(candidate: Candidate) {
  const match = /\d+/.exec(candidate.configuration.quantization ?? '')
  return match ? Number(match[0]) : null
}

/** The settings to measure for the chosen model on this host.
 *
 * The chosen configuration's engine first, then the same model (name stem and weight bits) on every
 * other GPU engine of the recommendation at the same context; a CPU choice is tuned alone. Each engine
 * runs with a draft model (`mode` is the plan's speculative mode: the granted draft, or a probe the
 * server may refuse) and without one. */
export function tuningVariants(recommendation: Pick<Recommendation, 'candidates'>, candidate: Candidate): TuningVariant[] {
  const backend = candidate.runtime.backend
  const engines = new Map<RuntimeBackend, Candidate>([[backend, candidate]])
  if (backend !== 'cpu') {
    const same = (item: Candidate) => modelStem(item) === modelStem(candidate) && weightBits(item) === weightBits(candidate)
      && item.configuration.context_length === candidate.configuration.context_length
    const key = (item: Candidate): [number, number, string] => [item.source !== candidate.source ? 1 : 0, item.estimated_memory_bytes ?? 0, item.candidate_id]
    const siblings = recommendation.candidates
      .filter(item => item.runtime.backend !== 'cpu' && item.runtime.backend !== backend && item.configuration.workload === 'inference' && same(item))
      .sort((a, b) => {
        const [x, y] = [key(a), key(b)]
        return x[0] - y[0] || x[1] - y[1] || (x[2] < y[2] ? -1 : x[2] > y[2] ? 1 : 0)
      })
    for (const item of siblings) if (!engines.has(item.runtime.backend)) engines.set(item.runtime.backend, item)
  }
  return [...engines].flatMap(([engine, item]): TuningVariant[] => {
    const granted = item.speculative != null
    return [
      { engine, draft: true, mode: granted ? 'default' : 'probe', candidate: item, draftTokens: null },
      { engine, draft: false, mode: granted ? 'off' : 'default', candidate: item, draftTokens: null },
    ]
  })
}

function draftChange(plan?: Plan | null) {
  return plan?.changes.find(change => change.speculative) ?? null
}

/** 'MLX · 초안 qwen3-0-6b-mlx (3토큰)' once a plan names the draft; a probe without one is still only an attempt. */
export function tuneLabel(variant: Pick<TuningVariant, 'engine' | 'draft' | 'candidate' | 'draftTokens'>, plan?: Plan | null) {
  const engine = engineLabels[variant.engine]
  if (!variant.draft) return `${engine} · 초안 없음`
  const change = draftChange(plan)
  const draft = change?.name ?? variant.candidate.speculative?.draft_model_id
  const tokens = variant.draftTokens ?? change?.speculative?.num_draft_tokens ?? variant.candidate.speculative?.num_draft_tokens
  return engine + (draft ? ` · 초안 ${draft}${tokens ? ` (${tokens}토큰)` : ''}` : ' · 초안 시도')
}

export function totalDownload(plan: Plan) {
  return plan.changes.reduce((sum, change) => sum + (change.download_bytes ?? 0), 0)
}

// Theory (paper Eq. 1 and Theorem 3.8): α = per-token draft acceptance probability, γ = draft tokens per
// target run, c = cost of one draft run relative to one target run, o = fixed cost per step (0 in the paper).

/** Expected tokens per target run, S(α, γ) = (1 − α^(γ+1)) / (1 − α). */
export function expectedTokens(alpha: number, gamma: number) {
  return alpha >= 1 ? gamma + 1 : (1 - alpha ** (gamma + 1)) / (1 - alpha)
}

/** Expected speedup over decoding without a draft, F(α, γ, c, o) = S(α, γ) / (1 + o + γc). */
export function expectedSpeedup(alpha: number, gamma: number, cost: number, fixed = 0) {
  return expectedTokens(alpha, gamma) / (1 + fixed + gamma * cost)
}

/** α from the observed accepted/drafted ratio r: every step drafts γ tokens and stops at the first
 * rejection, so r = (S(α, γ) − 1) / γ, inverted by bisection on [0, 1]. */
export function acceptanceProbability(ratio: number, gamma: number) {
  if (ratio >= 1) return 1
  if (ratio <= 0) return 0
  let [low, high] = [0, 1]
  for (let step = 0; step < 60; step++) {
    const middle = (low + high) / 2
    if ((expectedTokens(middle, gamma) - 1) / gamma < ratio) low = middle
    else high = middle
  }
  return (low + high) / 2
}

/** Theorem 3.8 solved for c with the measured speedup `ratio`; it absorbs the real overheads. */
export function effectiveCost(alpha: number, gamma: number, ratio: number) {
  return Math.max(MIN_DRAFT_COST, (expectedTokens(alpha, gamma) / ratio - 1) / gamma)
}

/** The γ in 1..8 with the largest expected speedup (ties: the smaller γ). */
export function bestDraftTokens(alpha: number, cost: number, fixed = 0) {
  let best = 1
  for (let gamma = 2; gamma <= MAX_DRAFT_TOKENS; gamma++) if (expectedSpeedup(alpha, gamma, cost, fixed) > expectedSpeedup(alpha, best, cost, fixed)) best = gamma
  return best
}

/** The per-step fixed cost o and per-draft-token cost c that fit two measured [γ, speedup] pairs, least squares
 * under o, c ≥ 0: a negative exact fit (measurement noise around zero) moves to the best fit on that boundary. */
export function stepCosts(alpha: number, [gammaA, ratioA]: [number, number], [gammaB, ratioB]: [number, number]) {
  const [stepA, stepB] = [expectedTokens(alpha, gammaA) / ratioA - 1, expectedTokens(alpha, gammaB) / ratioB - 1]
  const cost = (stepA - stepB) / (gammaA - gammaB)
  const fixed = stepA - gammaA * cost
  if (fixed < 0) return { fixed: 0, cost: Math.max(0, (gammaA * stepA + gammaB * stepB) / (gammaA ** 2 + gammaB ** 2)) }
  if (cost < 0) return { fixed: Math.max(0, (stepA + stepB) / 2), cost: 0 }
  return { fixed, cost }
}

export type DraftTheory = {
  /** The observed accepted/drafted ratio r and the per-token acceptance probability α it implies. */
  acceptance: number
  alpha: number
  cost: number
  /** γ* and its predicted speedup over no draft; null when α ≤ c. */
  gamma: number | null
  predicted: number | null
  reason: 'extra' | 'small_gain' | 'acceptance_below_cost'
}

/** Whether to measure one more draft-token count, from r, the measured count and the measured speedup `ratio`. */
export function draftTheory(acceptance: number, measuredTokens: number, ratio: number): DraftTheory {
  const alpha = acceptanceProbability(acceptance, measuredTokens)
  const cost = effectiveCost(alpha, measuredTokens, ratio)
  if (alpha <= cost) return { acceptance, alpha, cost, gamma: null, predicted: null, reason: 'acceptance_below_cost' }
  const gamma = bestDraftTokens(alpha, cost)
  const predicted = expectedSpeedup(alpha, gamma, cost)
  return { acceptance, alpha, cost, gamma, predicted, reason: gamma !== measuredTokens && predicted / ratio >= 1 + TUNE_MIN_GAIN ? 'extra' : 'small_gain' }
}

export function median(values: number[]) {
  const sorted = [...values].sort((a, b) => a - b)
  const middle = Math.floor(sorted.length / 2)
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2
}

/** r from the session's last `Draft acceptance: A/D ...` log line; null without drafted tokens. */
export function parseAcceptance(logs: LogEntry[]) {
  let acceptance: number | null = null
  for (const entry of logs) {
    const match = ACCEPTANCE.exec(entry.message)
    if (match) acceptance = Number(match[2]) > 0 ? Number(match[1]) / Number(match[2]) : null
  }
  return acceptance
}

export type TuningPreview = { previews: Partial<Record<RuntimeBackend, Plan>>; runs: TuningVariant[]; notes: string[] }

/** One plan per engine (its draft variant) to review before any consent: nothing is consented,
 * downloaded or started here. A refused draft becomes a note and that engine keeps its draft-less run. */
export async function previewTuning(hostId: string, recommendation: Recommendation, candidate: Candidate, signal: AbortSignal): Promise<TuningPreview> {
  const previews: TuningPreview['previews'] = {}
  const runs: TuningVariant[] = []
  const notes: string[] = []
  for (const variant of tuningVariants(recommendation, candidate)) {
    // The draft-less run uses a subset of this engine's draft plan.
    if (!previews[variant.engine]) {
      try {
        previews[variant.engine] = await api.generatePlan(hostId, recommendation.recommendation_id, variant.candidate.candidate_id, signal, variant.mode)
      } catch (error) {
        const message = error instanceof ApiError ? error.serverMessage ?? '' : ''
        if (signal.aborted || needsFreshReport(error) || !variant.draft || !/draft/i.test(message)) throw error
        notes.push(`${engineLabels[variant.engine]}: ${message.includes('memory budget')
          ? '초안 모델을 더하면 메모리 예산을 넘어 초안 없이만 측정합니다' : '짝이 맞는 초안 모델이 없어 초안 없이만 측정합니다'}`)
        continue
      }
    }
    runs.push(variant)
  }
  return { previews, runs, notes }
}

export type Measurement = {
  variant: TuningVariant
  label: string
  /** Median generation speed of the measured replies; null when the setting failed. */
  speed: number | null
  min: number | null
  max: number | null
  acceptance: number | null
  /** The draft-token count the plan leased (draft settings). */
  draftTokens: number | null
  jobId: string
  detail: string
}
export type MeasureControl = {
  signal: AbortSignal
  /** True once the owner asked to stop: no further request that consents, starts or asks anything is sent. */
  stopped: () => boolean
  onLabel: (label: string) => void
  onJob: (job: Job) => void
  onProgress: (text: string | null) => void
}

function transient(error: unknown, signal: AbortSignal) {
  // The job keeps running on the PC through a lost response: keep watching it.
  return !signal.aborted && error instanceof ApiError && (error.status === 0 || error.status >= 500)
}

/** One consented chat session of a setting: a warm-up reply, then the purpose's three measured replies,
 * then cancel and read the draft acceptance from the logs. Null when the owner stopped the session. */
export async function measure(hostId: string, recommendation: Recommendation, variant: TuningVariant, purpose: Purpose, control: MeasureControl): Promise<Measurement | null> {
  const { signal } = control
  if (control.stopped()) return null
  const plan = await api.generatePlan(hostId, recommendation.recommendation_id, variant.candidate.candidate_id, signal, variant.mode, variant.draftTokens)
  const label = tuneLabel(variant, plan)
  control.onLabel(label)
  if (control.stopped()) return null
  const consent = await api.createConsent(plan, signal)
  if (control.stopped()) return null
  const prompts = TUNE_PROMPTS[purpose]
  const created = await api.createJob(prepareJobCreation({
    host_id: hostId, recommendation_id: recommendation.recommendation_id, candidate_id: variant.candidate.candidate_id,
    plan_id: plan.plan_id, consent_id: consent.consent_id, configuration: variant.candidate.configuration, dataset: null,
    input: { prompt: prompts[0], max_tokens: TUNE_MAX_TOKENS, mode: 'chat', idle_timeout_seconds: TUNE_IDLE_SECONDS },
  }), signal)
  control.onJob(created)
  const jobId = created.job_id
  let job: Job = created
  const logs: LogEntry[] = []
  const messages = new Map<string, ChatMessage>()
  let after: string | null = null
  let warming = true

  async function moreLogs() {
    const fresh = (await fetchLogsAfter(jobId, logs.at(-1)?.sequence ?? 0, signal)).filter(entry => entry.sequence > (logs.at(-1)?.sequence ?? 0))
    logs.push(...fresh)
    const progress = parseProgress(logs)
    if (warming && fresh.length) control.onProgress(progress && formatProgress(progress))
  }
  async function refresh() {
    for (;;) {
      const { messages: fresh } = await api.getChatMessages(jobId, after, signal)
      for (const message of fresh) messages.set(message.message_id, message)
      if (fresh.length) after = fresh[fresh.length - 1].message_id
      if (fresh.length < MESSAGE_PAGE_SIZE) break
    }
    job = await api.getJob(jobId, signal)
    control.onJob(job)
    if (!TERMINAL.includes(job.status)) await moreLogs()
  }
  /** The finished assistant reply to `asked` (the job's first prompt when null), or null once the job ended or the owner stopped. */
  async function reply(asked: string | null) {
    const deadline = Date.now() + timing.jobTimeoutMs
    for (;;) {
      if (control.stopped()) return null
      try { await refresh() } catch (error) { if (!transient(error, signal)) throw error }
      const question = asked ?? [...messages.values()].find(message => message.role === 'user')?.message_id
      const answer = [...messages.values()].find(message => message.role === 'assistant' && message.reply_to === question && message.status !== 'pending')
      if (answer) return answer
      if (TERMINAL.includes(job.status)) return null
      if (Date.now() >= deadline) throw new PollTimeout()
      await sleep(timing.pollMs, signal)
    }
  }

  const rates: number[] = []
  let answered = (await reply(null))?.status === 'answered'
  warming = false
  for (const [index, prompt] of prompts.slice(1).entries()) {
    if (!answered || control.stopped()) break
    control.onProgress(`질문 ${index + 1}/${prompts.length - 1} 답변 중`)
    const sent = await api.sendChatMessage(jobId, { content: prompt, max_tokens: TUNE_MAX_TOKENS }, signal)
    messages.set(sent.message_id, sent)
    const answer = await reply(sent.message_id)
    answered = answer?.status === 'answered'
    const rate = answer?.performance?.generation_tokens_per_second
    if (answered && rate && rate > 0) rates.push(rate)
  }
  if (control.stopped()) return null

  control.onProgress('세션 종료·수락률 확인 중')
  if (!TERMINAL.includes(job.status)) {
    try { await api.cancelJob(jobId, signal) } catch (error) {
      // The session may have ended on its own between the last poll and the cancel.
      if (!(error instanceof ApiError && error.status === 409) && !transient(error, signal)) throw error
    }
  }
  const deadline = Date.now() + timing.jobTimeoutMs
  while (!TERMINAL.includes(job.status)) {
    await sleep(timing.pollMs, signal)
    try { job = await api.getJob(jobId, signal); control.onJob(job) } catch (error) { if (!transient(error, signal)) throw error }
    if (!TERMINAL.includes(job.status) && Date.now() >= deadline) throw new PollTimeout()
  }
  await moreLogs()
  const acceptance = variant.draft ? parseAcceptance(logs) : null
  const draftTokens = variant.draft ? draftChange(plan)?.speculative?.num_draft_tokens ?? null : null
  if (!answered || !rates.length) {
    const result = await api.getJobResult(jobId, signal)
    const detail = `${statusLabels[result.status]} · ${result.failure_code ?? (answered ? '속도 기록 없음' : '답변 실패')}`
    return { variant, label, speed: null, min: null, max: null, acceptance, draftTokens, jobId, detail }
  }
  const speed = median(rates)
  const detail = `생성 중앙값 ${formatSpeed(speed)} tok/s${acceptance !== null ? ` · 수락률 ${percentOf(acceptance)}` : ''}`
  return { variant, label, speed, min: Math.min(...rates), max: Math.max(...rates), acceptance, draftTokens, jobId, detail }
}

type Measured = Measurement & { speed: number }
function isMeasured(item: Measurement): item is Measured {
  return item.speed !== null
}

export type EngineTheory = DraftTheory & { engine: RuntimeBackend; measuredTokens: number; ratio: number; off: number }

/** The theory step of one engine once its default draft setting (with r) and its no-draft setting both have a speed. */
export function engineTheory(results: Measurement[], engine: RuntimeBackend): EngineTheory | null {
  const measured = results.filter(isMeasured).filter(item => item.variant.engine === engine)
  const draft = measured.find(item => item.variant.draft && item.variant.draftTokens === null)
  const off = measured.find(item => !item.variant.draft)
  if (!draft || !off || draft.acceptance === null || draft.draftTokens === null) return null
  const ratio = draft.speed / off.speed
  return { ...draftTheory(draft.acceptance, draft.draftTokens, ratio), engine, measuredTokens: draft.draftTokens, ratio, off: off.speed }
}

export type TuningControl = MeasureControl & {
  /** The settings to measure, with any extra draft-token setting the theory step added. */
  onSettings: (settings: TuningVariant[]) => void
  onStart: (index: number, variant: TuningVariant) => void
  onResult: (results: Measurement[]) => void
}

/** Measure `runs` one by one; after an engine's draft and no-draft settings, add its extra setting when the theory says so. */
export async function runTuning(hostId: string, recommendation: Recommendation, runs: TuningVariant[], purpose: Purpose, control: TuningControl) {
  const settings = [...runs]
  const results: Measurement[] = []
  for (let index = 0; index < settings.length; index++) {
    const variant = settings[index]
    control.onStart(index, variant)
    const outcome = await measure(hostId, recommendation, variant, purpose, control)
    if (outcome === null) break
    results.push(outcome)
    control.onResult([...results])
    if (control.stopped()) break
    const theory = variant.draftTokens === null ? engineTheory(results, variant.engine) : null
    const draft = settings.find(item => item.engine === variant.engine && item.draft)
    if (theory?.reason === 'extra' && draft && !settings.some(item => item.engine === variant.engine && item.draftTokens !== null)) {
      settings.splice(index + 1, 0, { ...draft, draftTokens: theory.gamma })
      control.onSettings([...settings])
    }
  }
  return results
}

export function formatSpeed(value: number) {
  return value.toLocaleString('ko-KR', { minimumFractionDigits: 1, maximumFractionDigits: 1 })
}
function percent(ratio: number, signed: boolean) {
  const value = (ratio - 1) * 100
  return `${signed && value >= 0 ? '+' : ''}${value.toFixed(0)}%`
}
function percentOf(fraction: number) {
  return `${(fraction * 100).toFixed(0)}%`
}

export type TuningRow = { label: string; speed: string | null; spread: string | null; acceptance: string | null; note: string }
export type TuningOutcome = {
  best: Measured | null
  /** Fastest first, then the settings whose speed could not be measured. */
  rows: TuningRow[]
  verdict: string[]
  /** Per engine that had a draft acceptance ratio: its theory line, then its refit line after a measured extra setting. */
  theory: string[]
}

/** The engine's theory line, then its refit line once the extra setting measured a speed. */
function theoryLines(theory: EngineTheory, results: Measurement[]) {
  const engine = engineLabels[theory.engine]
  const alpha = `${engine}: 토큰당 수락 확률 α≈${theory.alpha.toFixed(2)}(초안 ${theory.measuredTokens}토큰 수락률 ${percentOf(theory.acceptance)}에서 역산)`
  const cost = `초안 비용 c≈${theory.cost.toFixed(2)}(실측에서 역산)`
  if (theory.reason === 'acceptance_below_cost') return [`${alpha} ≤ ${cost} → 논문 식으로는 초안 토큰 수를 바꿔도 이득이 없어 추가 측정 생략`]
  const head = `${alpha} · ${cost} → 논문 식으로 예측한 최적 초안 토큰 수 ${theory.gamma}`
  if (theory.reason === 'small_gain') return [`${head} · 지금 값과 예측 차이가 3% 미만이라 추가 측정 생략`]
  const extra = results.find(item => item.variant.engine === theory.engine && item.variant.draftTokens !== null)
  if (!extra) return [`${head} · 측정을 멈춰 추가 측정 안 함`]
  if (extra.speed === null || extra.draftTokens === null) return [`${head} · 추가 측정 실패`]
  const line = `${head} · 예측 ${percent(theory.predicted!, true)}, 실측 ${percent(extra.speed / theory.off, true)}`
  const refit = stepCosts(theory.alpha, [theory.measuredTokens, theory.ratio], [extra.draftTokens, extra.speed / theory.off])
  const gamma = bestDraftTokens(theory.alpha, refit.cost, refit.fixed)
  const predicted = expectedSpeedup(theory.alpha, gamma, refit.cost, refit.fixed)
  const fitted = `${engine}: 두 측정으로 다시 맞춘 비용 · 단계당 고정 ≈${refit.fixed.toFixed(2)} + 초안 토큰당 ≈${refit.cost.toFixed(2)} → `
  return [line, fitted + (predicted > 1 ? `예측 최적 초안 토큰 수 ${gamma} · 예측 ${percent(predicted, true)}` : '어떤 초안 토큰 수도 초안 없음보다 빠르지 않을 것으로 예측')]
}

/** The result table, verdict and theory lines for the finished measurements; `chosen` is the engine the owner picked. */
export function tuningOutcome(results: Measurement[], chosen: RuntimeBackend): TuningOutcome {
  const measured = results.filter(isMeasured).sort((a, b) => b.speed - a.speed)
  const failed = results.filter(item => item.speed === null).map(item => ({ label: item.label, speed: null, spread: null, acceptance: null, note: '측정 실패' }))
  if (!measured.length) return { best: null, rows: failed, verdict: [], theory: [] }
  const best = measured[0]
  const standard = measured.find(item => item.variant.engine === chosen && item.variant.mode === 'default' && item.variant.draftTokens === null) ?? null
  const rows = measured.map(item => ({
    label: item.label + (item === standard ? ' (추천 기본)' : ''), speed: `${formatSpeed(item.speed)} tok/s`,
    spread: `${formatSpeed(item.min!)}–${formatSpeed(item.max!)}`, acceptance: item.acceptance === null ? null : percentOf(item.acceptance),
    note: item === best ? '가장 빠름' : percent(item.speed / best.speed, true),
  }))
  const verdict = [standard === null ? `이 PC에서 가장 빠른 설정은 ${best.label}입니다.`
    : standard === best ? '추천 기본 설정이 이 PC에서도 가장 빠릅니다.'
    : `추천 기본 설정보다 ${percent(best.speed / standard.speed, false)} 빠른 설정을 찾았습니다: ${best.label}`]
  if (measured.length > 1 && measured[1].speed >= best.speed * (1 - TUNE_TIE)) {
    verdict.push(`1·2위 차이가 ${(TUNE_TIE * 100).toFixed(0)}% 이내라 우열을 단정하기 어렵습니다.`)
  }
  const engines = [...new Set(results.map(item => item.variant.engine))]
  const speed = (engine: RuntimeBackend, draft: boolean) => measured.find(item => item.variant.engine === engine && item.variant.draft === draft && item.variant.draftTokens === null)?.speed
  const effects = engines.flatMap(engine => {
    const [withDraft, without] = [speed(engine, true), speed(engine, false)]
    return withDraft !== undefined && without !== undefined ? [`${engineLabels[engine]} ${percent(withDraft / without, true)}`] : []
  })
  if (effects.length) verdict.push(`초안 모델을 붙였을 때의 속도 변화 · ${effects.join(' · ')}`)
  const theory = engines.flatMap(engine => {
    const value = engineTheory(results, engine)
    return value ? theoryLines(value, results) : []
  })
  return { best, rows: [...rows, ...failed], verdict, theory }
}

// Remembered results (localStorage): per host, model key and purpose, the fastest setting of an engine.
export type TuningEntry = {
  draft: boolean
  draft_tokens: number | null
  label: string
  speed: number
  spread: [number, number]
  acceptance: number | null
  context: number
  purpose: Purpose
  measured_at: string
  faster: { label: string; speed: number } | null
}

export function modelKey(candidate: Candidate) {
  const { configuration } = candidate
  return `${configuration.model_id}|${configuration.model_revision}|${configuration.quantization ?? ''}|${candidate.runtime.profile_id}`
}
function storageKey(hostId: string, candidate: Candidate, purpose: Purpose) {
  return `${STORAGE_PREFIX}|${hostId}|${modelKey(candidate)}|${purpose}`
}
const round1 = (value: number) => Math.round(value * 10) / 10

/** The entries to remember: each engine with both a measured draft and no-draft setting keeps its fastest setting. */
export function tuningEntries(results: Measurement[], purpose: Purpose, measuredAt: string): { candidate: Candidate; entry: TuningEntry }[] {
  const measured = results.filter(isMeasured).sort((a, b) => b.speed - a.speed)
  const best = measured[0]
  return [...new Set(measured.map(item => item.variant.engine))].flatMap(engine => {
    const own = measured.filter(item => item.variant.engine === engine)
    if (!own.some(item => item.variant.draft) || !own.some(item => !item.variant.draft)) return []
    const fastest = own[0]
    return [{ candidate: fastest.variant.candidate, entry: {
      draft: fastest.variant.draft, draft_tokens: fastest.variant.draft ? fastest.draftTokens : null, label: fastest.label,
      speed: round1(fastest.speed), spread: [round1(fastest.min!), round1(fastest.max!)],
      acceptance: fastest.acceptance === null ? null : Math.round(fastest.acceptance * 1000) / 1000,
      context: fastest.variant.candidate.configuration.context_length, purpose, measured_at: measuredAt,
      faster: best.variant.engine !== engine ? { label: best.label, speed: round1(best.speed) } : null,
    } }]
  })
}

export function rememberTuning(hostId: string, results: Measurement[], purpose: Purpose, measuredAt = new Date().toISOString()) {
  for (const { candidate, entry } of tuningEntries(results, purpose, measuredAt)) {
    try { localStorage.setItem(storageKey(hostId, candidate, purpose), JSON.stringify(entry)) } catch { return }
  }
}

function isEntry(value: unknown, purpose: Purpose): value is TuningEntry {
  if (!value || typeof value !== 'object') return false
  const entry = value as Record<string, unknown>
  const number = (item: unknown) => typeof item === 'number' && Number.isFinite(item)
  const tokens = entry.draft_tokens
  const faster = entry.faster as Record<string, unknown> | null | undefined
  return typeof entry.draft === 'boolean' && typeof entry.label === 'string' && number(entry.speed) && number(entry.context)
    && entry.purpose === purpose && typeof entry.measured_at === 'string'
    && (entry.acceptance === null || number(entry.acceptance))
    && Array.isArray(entry.spread) && entry.spread.length === 2 && entry.spread.every(number)
    && (entry.draft ? Number.isInteger(tokens) && (tokens as number) >= 1 && (tokens as number) <= MAX_DRAFT_TOKENS : tokens === null)
    && (faster === null || (typeof faster === 'object' && typeof faster?.label === 'string' && number(faster?.speed)))
}

/** The remembered entry for this model and purpose; null when there is none or it cannot be read. */
export function readTuning(hostId: string, candidate: Candidate, purpose: Purpose): TuningEntry | null {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(storageKey(hostId, candidate, purpose)) ?? 'null')
    return isEntry(value, purpose) ? value : null
  } catch {
    return null
  }
}

/** The plan request a remembered entry asks for on `candidate`. */
export function rememberedSetting(candidate: Candidate, entry: TuningEntry): ChatSetting {
  const granted = candidate.speculative != null
  return entry.draft
    ? { speculative: granted ? 'default' : 'probe', draftTokens: entry.draft_tokens, purpose: entry.purpose }
    : { speculative: granted ? 'off' : 'default', draftTokens: null, purpose: entry.purpose }
}

/** A plan refusal because the requested draft cannot be used (409 naming the draft). */
export function isDraftRefusal(error: unknown) {
  return error instanceof ApiError && error.status === 409 && /draft/i.test(error.serverMessage ?? '')
}
