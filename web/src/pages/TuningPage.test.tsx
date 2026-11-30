import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import TuningPage from './TuningPage'
import PlanPage from './PlanPage'
import { timing } from '../api/client'
import { readTuning, TUNE_PROMPTS } from '../api/tuning'
import type { TuningEntry } from '../api/tuning'
import type { Candidate, ChatMessage, Plan, Recommendation } from '../api/types'
import { apiError, mockApi } from '../test/mockApi'
import type { Call, Reply } from '../test/mockApi'
import { consent, metalCandidate, mlxCandidate, plan, queuedJob, readyRecommendation, succeededResult } from '../test/fixtures'

beforeEach(() => { timing.pollMs = 1 })
afterEach(() => { cleanup(); vi.unstubAllGlobals(); localStorage.clear() })

const MIB = 1024 ** 2
// One model on two engines (same stem, weight bits and context) plus an unrelated model.
const mlx: Candidate = { ...mlxCandidate, configuration: { ...mlxCandidate.configuration, model_id: 'qwen3-8b-mlx' } }
const metal: Candidate = { ...metalCandidate, configuration: { ...metalCandidate.configuration, model_id: 'qwen3-8b' } }
const other: Candidate = { ...metalCandidate, candidate_id: 'cand_other', configuration: { ...metalCandidate.configuration, model_id: 'qwen3-4b' } }
const recommendation: Recommendation = { ...readyRecommendation, candidates: [mlx, metal, other] }
const WARMUP_RATE = 999

/** A setting (`<candidate>|<mode>|<draft_tokens>`) answers its three measured questions at `rates`, reports
 * `accepted` of 100 drafted tokens, or fails: `reply` = a failed answer to the second question, `job` = the job fails at once. */
type Behaviour = { rates?: number[]; accepted?: number; fail?: 'reply' | 'job' }
type Session = { setting: string; messages: ChatMessage[]; cancelled: boolean }

function tuneApi(settings: Record<string, Behaviour>, options: { refused?: Record<string, string>; hold?: boolean; progress?: string } = {}) {
  const plans = new Map<string, string>()
  const sessions = new Map<string, Session>()
  let messageCount = 0
  const jobId = (call: Call) => call.path.split('/')[4].split('?')[0]
  const behaviour = (session: Session) => settings[session.setting] ?? {}
  function message(session: Session, role: ChatMessage['role'], content: string, extra: Partial<ChatMessage> = {}): ChatMessage {
    const value: ChatMessage = { message_id: `msg_${++messageCount}`, job_id: '', role, content, status: role === 'user' ? 'answered' : 'pending', reply_to: null,
      max_tokens: 128, performance: null, created_at: '2026-11-14T10:01:00Z', ...extra }
    session.messages.push(value)
    return value
  }
  function status(session: Session) {
    return session.cancelled ? 'cancelled' : behaviour(session).fail === 'job' ? 'failed' : 'running'
  }
  /** The agent answers every open question on the next poll; the first one is the warm-up. */
  function answer(session: Session) {
    if (options.hold || status(session) !== 'running') return
    const questions = session.messages.filter(item => item.role === 'user')
    for (const [index, question] of questions.entries()) {
      if (session.messages.some(item => item.reply_to === question.message_id)) continue
      const failed = behaviour(session).fail === 'reply' && index === 2
      const rate = index === 0 ? WARMUP_RATE : behaviour(session).rates?.[index - 1] ?? 0
      message(session, 'assistant', failed ? '' : `답변 ${index}`, { reply_to: question.message_id, status: failed ? 'failed' : 'answered',
        performance: failed ? null : { generation_tokens_per_second: rate, prompt_tokens_per_second: 800, generated_tokens: 128 } })
    }
  }
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/installation-plans/generate', reply: (call): Reply => {
      const key = `${call.body!.candidate_id}|${call.body!.speculative ?? 'default'}|${call.body!.draft_tokens ?? ''}`
      if (options.refused?.[key]) return apiError(409, 'CONFLICT', options.refused[key])
      const planId = `plan_${plans.size + 1}`
      plans.set(planId, key)
      const model = { ...plan.changes[1], name: String(call.body!.candidate_id), download_bytes: 600 * MIB }
      const draft = { ...plan.changes[1], name: 'qwen3-0-6b', download_bytes: 100 * MIB, speculative: { draft_model: plan.changes[1].model!, num_draft_tokens: Number(call.body!.draft_tokens ?? 3) } }
      const body: Plan = { ...plan, plan_id: planId, candidate_id: String(call.body!.candidate_id), changes: call.body!.speculative === 'probe' ? [model, draft] : [model] }
      return { status: 201, body }
    } },
    { method: 'POST', path: /^\/api\/v1\/installation-plans\/plan_\d+\/consents$/, reply: call => ({ status: 201, body: { ...consent, plan_id: call.path.split('/')[4], consent_id: `consent_${call.path.split('/')[4]}` } }) },
    { method: 'POST', path: '/api/v1/jobs', reply: call => {
      const id = `job_${sessions.size + 1}`
      const session: Session = { setting: plans.get(String(call.body!.plan_id))!, messages: [], cancelled: false }
      sessions.set(id, session)
      message(session, 'user', String((call.body!.input as { prompt: string }).prompt))
      return { status: 201, body: { ...queuedJob, ...call.body, job_id: id } }
    } },
    { method: 'POST', path: /^\/api\/v1\/jobs\/job_\d+\/chat\/messages$/, reply: call => ({ status: 201, body: message(sessions.get(jobId(call))!, 'user', String(call.body!.content)) }) },
    { method: 'GET', path: /^\/api\/v1\/jobs\/job_\d+\/chat\/messages(\?after=msg_\d+)?$/, reply: call => {
      const session = sessions.get(jobId(call))!
      answer(session)
      const after = /after=(msg_\d+)/.exec(call.path)?.[1]
      const start = after ? session.messages.findIndex(item => item.message_id === after) + 1 : 0
      return { body: { messages: session.messages.slice(start) } }
    } },
    { method: 'POST', path: /^\/api\/v1\/jobs\/job_\d+\/cancel$/, reply: call => {
      sessions.get(jobId(call))!.cancelled = true
      return { status: 202, body: { ...queuedJob, job_id: jobId(call), status: 'running', cancel_requested: true } }
    } },
    { method: 'GET', path: /^\/api\/v1\/jobs\/job_\d+$/, reply: call => ({ body: { ...queuedJob, job_id: jobId(call), status: status(sessions.get(jobId(call))!) } }) },
    { method: 'GET', path: /^\/api\/v1\/jobs\/job_\d+\/logs\?limit=100&after_sequence=\d+$/, reply: call => {
      const session = sessions.get(jobId(call))!
      const accepted = behaviour(session).accepted
      const lines = [...(options.progress ? [options.progress] : []),
        ...(session.cancelled && accepted !== undefined ? [`Draft acceptance: ${accepted}/100 drafted tokens accepted (${accepted.toFixed(1)}%)`] : [])]
      const after = Number(call.path.split('=').at(-1))
      return { body: lines.map((text, index) => ({ log_id: `log_${index + 1}`, sequence: index + 1, recorded_at: '2026-11-14T10:01:00Z', level: 'info', message: text })).filter(entry => entry.sequence > after) }
    } },
    { method: 'GET', path: /^\/api\/v1\/jobs\/job_\d+\/result$/, reply: call => {
      const state = status(sessions.get(jobId(call))!)
      return { body: { ...succeededResult, job_id: jobId(call), status: state, failure_code: state === 'failed' ? 'RUNNER_EXIT_FAILED' : null } }
    } },
  ])
  const modes = () => mock.posts('/api/v1/installation-plans/generate').map(call => `${call.body!.candidate_id}|${call.body!.speculative ?? 'default'}|${call.body!.draft_tokens ?? ''}`)
  const started = () => mock.calls.filter(call => call.method === 'POST' && !call.path.endsWith('/generate'))
  return { ...mock, modes, started }
}

function renderTuning(candidate = mlx, handlers: Partial<{ onChat: () => void; onRediagnose: () => void; onBack: () => void }> = {}, value = recommendation) {
  render(<TuningPage hostId="host_1" recommendation={value} candidate={candidate} onChat={handlers.onChat ?? (() => {})}
    onRediagnose={handlers.onRediagnose ?? (() => {})} onBack={handlers.onBack ?? (() => {})} />)
}
async function agree() {
  fireEvent.click(await screen.findByRole('checkbox'))
  fireEvent.click(screen.getByRole('button', { name: '동의하고 측정' }))
}
const rows = (region: HTMLElement) => within(region).getAllByRole('row').slice(1).map(row => [...row.children].map(cell => cell.textContent))
const runList = (region: HTMLElement) => [...region.querySelectorAll('ol.tuning-runs > li')].map(item => item.textContent)

it('동의 전에는 계획 미리보기만 하고, 동의 뒤 설정마다 대화 세션 하나로 용도 질문 3개를 재고 논문 식이 권한 초안 토큰 수를 더 잰다', async () => {
  const api = tuneApi({
    'cand_mlx|probe|': { rates: [58, 65, 60], accepted: 60 }, 'cand_mlx|default|': { rates: [50, 49, 52] }, 'cand_mlx|probe|2': { rates: [80, 80, 80], accepted: 70 },
    'cand_metal|probe|': { rates: [72, 72, 72], accepted: 80 }, 'cand_metal|default|': { rates: [50, 50, 50] },
  })
  const onChat = vi.fn()
  renderTuning(mlx, { onChat }, { ...recommendation, input: { ...recommendation.input, purpose: 'reasoning' } })
  const review = await screen.findByRole('region', { name: '측정 계획' })
  expect(runList(review)).toEqual([
    '측정 1 · MLX · 초안 qwen3-0-6b (3토큰)', '측정 2 · MLX · 초안 없음', '측정 3 · llama.cpp Metal · 초안 qwen3-0-6b (3토큰)', '측정 4 · llama.cpp Metal · 초안 없음'])
  expect(within(review).getByRole('region', { name: 'MLX 파일' }).textContent).toContain('모델 파일 · cand_mlx')
  expect(review.textContent).toContain('총 다운로드 용량1.4 GiB')
  // The owner's purpose of the flow is the default; the review names the protocol and the questions.
  expect((within(review).getByRole('radio', { name: /추론·수학/ }) as HTMLInputElement).checked).toBe(true)
  fireEvent.click(within(review).getByRole('radio', { name: /코딩/ }))
  expect(review.textContent).toContain('준비 질문 1개에 답한 뒤 코딩 질문 3개에 답하게 합니다(답변당 최대 128토큰, 실제 대화와 같은 설정). 생성 속도는 세 답변의 중앙값입니다.')
  expect(within(review).getByRole('list', { name: '측정 질문' }).textContent).toContain(TUNE_PROMPTS.coding[3])
  // One preview plan per engine, and nothing that consents, downloads or runs.
  expect(api.modes()).toEqual(['cand_mlx|probe|', 'cand_metal|probe|'])
  expect((screen.getByRole('button', { name: '동의하고 측정' }) as HTMLButtonElement).disabled).toBe(true)
  expect(api.started()).toEqual([])

  await agree()
  const result = await screen.findByRole('region', { name: '튜닝 결과' })
  // MLX: α 0.6 at 3 tokens and a 1.2× speedup predict 2 tokens ≥ 3% faster; Metal: α 0.8 at 1.44× keeps 3 tokens.
  expect(api.modes().slice(2)).toEqual(['cand_mlx|probe|', 'cand_mlx|default|', 'cand_mlx|probe|2', 'cand_metal|probe|', 'cand_metal|default|'])
  expect(api.posts('/api/v1/installation-plans/generate')[4].body).toEqual({ host_id: 'host_1', recommendation_id: 'rec_1', candidate_id: 'cand_mlx', speculative: 'probe', draft_tokens: 2 })
  const jobs = api.posts('/api/v1/jobs')
  expect(jobs.map(call => [call.body!.candidate_id, call.body!.plan_id, call.body!.consent_id])).toEqual([
    ['cand_mlx', 'plan_3', 'consent_plan_3'], ['cand_mlx', 'plan_4', 'consent_plan_4'], ['cand_mlx', 'plan_5', 'consent_plan_5'],
    ['cand_metal', 'plan_6', 'consent_plan_6'], ['cand_metal', 'plan_7', 'consent_plan_7']])
  expect(jobs[0].body).toMatchObject({ host_id: 'host_1', recommendation_id: 'rec_1', configuration: mlx.configuration, dataset: null,
    input: { prompt: TUNE_PROMPTS.coding[0], max_tokens: 128, mode: 'chat', idle_timeout_seconds: 600 } })
  for (const n of [1, 2, 3, 4, 5]) {
    expect(api.posts(`/api/v1/jobs/job_${n}/chat/messages`).map(call => call.body)).toEqual(TUNE_PROMPTS.coding.slice(1).map(content => ({ content, max_tokens: 128 })))
    // Cancelled after the third reply, then the logs are read for the draft acceptance.
    const index = api.calls.findIndex(call => call.path === `/api/v1/jobs/job_${n}/cancel`)
    const lastMessage = api.calls.findLastIndex(call => call.method === 'POST' && call.path === `/api/v1/jobs/job_${n}/chat/messages`)
    expect(index).toBeGreaterThan(lastMessage)
    expect(api.calls.slice(index).some(call => call.path.startsWith(`/api/v1/jobs/job_${n}/logs`))).toBe(true)
  }

  // Medians of the measured replies; the warm-up (999 tok/s) is never one of them.
  expect(rows(result)).toEqual([
    ['MLX · 초안 qwen3-0-6b (2토큰)', '80.0 tok/s', '80.0–80.0', '70%', '가장 빠름'],
    ['llama.cpp Metal · 초안 qwen3-0-6b (3토큰)', '72.0 tok/s', '72.0–72.0', '80%', '-10%'],
    ['MLX · 초안 qwen3-0-6b (3토큰)', '60.0 tok/s', '58.0–65.0', '60%', '-25%'],
    ['MLX · 초안 없음 (추천 기본)', '50.0 tok/s', '49.0–52.0', '-', '-38%'],
    ['llama.cpp Metal · 초안 없음', '50.0 tok/s', '50.0–50.0', '-', '-38%'],
  ])
  expect(result.textContent).not.toContain('999')
  expect(result.textContent).toContain('qwen3-8b-mlx · 문맥 8,192 · 코딩 질문 3개 중앙값 · 답변당 128토큰')
  expect(result.textContent).toContain('추천 기본 설정보다 60% 빠른 설정을 찾았습니다: MLX · 초안 qwen3-0-6b (2토큰)')
  expect(result.textContent).toContain('초안 모델을 붙였을 때의 속도 변화 · MLX +20% · llama.cpp Metal +44%')
  expect(within(result).getByRole('list', { name: '논문 식 분석' }).textContent).toBe(
    'MLX: 토큰당 수락 확률 α≈0.77(초안 3토큰 수락률 60%에서 역산) · 초안 비용 c≈0.44(실측에서 역산) → 논문 식으로 예측한 최적 초안 토큰 수 2 · 예측 +24%, 실측 +60%'
    + 'MLX: 두 측정으로 다시 맞춘 비용 · 단계당 고정 ≈0.00 + 초안 토큰당 ≈0.38 → 예측 최적 초안 토큰 수 2 · 예측 +34%'
    + 'llama.cpp Metal: 토큰당 수락 확률 α≈0.89(초안 3토큰 수락률 80%에서 역산) · 초안 비용 c≈0.45(실측에서 역산) → 논문 식으로 예측한 최적 초안 토큰 수 3 · 지금 값과 예측 차이가 3% 미만이라 추가 측정 생략')
  expect(runList(screen.getByRole('region', { name: '측정 진행' }))[2]).toBe('측정 3/5 · MLX · 초안 qwen3-0-6b (2토큰) · 생성 중앙값 80.0 tok/s · 수락률 70%')

  // Each engine with both a draft and a no-draft setting remembers its fastest one for this purpose.
  expect(readTuning('host_1', mlx, 'coding')).toMatchObject({ draft: true, draft_tokens: 2, label: 'MLX · 초안 qwen3-0-6b (2토큰)', speed: 80, spread: [80, 80],
    acceptance: 0.7, context: 8192, purpose: 'coding', faster: null })
  expect(readTuning('host_1', metal, 'coding')).toMatchObject({ draft: true, draft_tokens: 3, speed: 72, faster: { label: 'MLX · 초안 qwen3-0-6b (2토큰)', speed: 80 } })
  expect(readTuning('host_1', mlx, 'reasoning')).toBeNull()

  fireEvent.click(within(result).getByRole('button', { name: '이 설정으로 대화 시작 · MLX · 초안 qwen3-0-6b (2토큰)' }))
  expect(onChat).toHaveBeenCalledWith(mlx, { speculative: 'probe', draftTokens: 2, purpose: 'coding' })
})

it('초안 거절은 안내로 남기고, 실패한 답변·작업은 측정 실패로 표시하며 논문 식 추가 측정을 하지 않는다', async () => {
  const api = tuneApi({ 'cand_mlx|probe|': { rates: [60, 60, 60], accepted: 60, fail: 'reply' }, 'cand_mlx|default|': { rates: [50, 50, 50] }, 'cand_metal|default|': { fail: 'job' } },
    { refused: { 'cand_metal|probe|': 'No draft model pairs with this candidate' } })
  renderTuning()
  const review = await screen.findByRole('region', { name: '측정 계획' })
  expect(screen.getByText('초안 모델 · llama.cpp Metal: 짝이 맞는 초안 모델이 없어 초안 없이만 측정합니다')).toBeTruthy()
  expect(runList(review)).toHaveLength(3)
  await agree()
  const result = await screen.findByRole('region', { name: '튜닝 결과' })
  expect(api.modes().slice(3)).toEqual(['cand_mlx|probe|', 'cand_mlx|default|', 'cand_metal|default|'])
  // The failed answer ends that session: no third question.
  expect(api.posts('/api/v1/jobs/job_1/chat/messages')).toHaveLength(2)
  expect(api.posts('/api/v1/jobs/job_3/chat/messages')).toHaveLength(0)
  expect(rows(result)).toEqual([['MLX · 초안 없음 (추천 기본)', '50.0 tok/s', '50.0–50.0', '-', '가장 빠름'],
    ['MLX · 초안 qwen3-0-6b (3토큰)', '-', '-', '-', '측정 실패'], ['llama.cpp Metal · 초안 없음', '-', '-', '-', '측정 실패']])
  expect(result.textContent).toContain('추천 기본 설정이 이 PC에서도 가장 빠릅니다.')
  expect(result.textContent).not.toContain('초안 모델을 붙였을 때의 속도 변화')
  expect(within(result).queryByRole('list', { name: '논문 식 분석' })).toBeNull()
  const progress = runList(screen.getByRole('region', { name: '측정 진행' }))
  expect(progress[0]).toBe('측정 1/3 · MLX · 초안 qwen3-0-6b (3토큰) · 취소됨 · 답변 실패')
  expect(progress[2]).toBe('측정 3/3 · llama.cpp Metal · 초안 없음 · 실패 · RUNNER_EXIT_FAILED')
  expect(readTuning('host_1', mlx, 'chat')).toBeNull()
})

it('메모리 예산 거절도 안내로 남기고, 비교할 설정이 하나뿐이면 측정하지 않는다', async () => {
  const api = tuneApi({}, { refused: { 'cand_other|probe|': 'Draft does not fit the memory budget with this candidate' } })
  renderTuning({ ...other, runtime: { ...other.runtime, backend: 'cpu' } })
  expect(await screen.findByText('초안 모델 · llama.cpp CPU: 초안 모델을 더하면 메모리 예산을 넘어 초안 없이만 측정합니다')).toBeTruthy()
  expect(screen.getByRole('status').textContent).toBe('이 모델은 이 PC에서 비교할 다른 설정이 없습니다. 구동 확인으로 실행해 보세요.')
  expect(screen.queryByRole('button', { name: '동의하고 측정' })).toBeNull()
  expect(api.started()).toEqual([])
})

it('이 엔진만 측정은 고른 엔진의 두 설정만 남기고, 이득이 작으면 초안 토큰 수를 따로 요청하지 않는다', async () => {
  const api = tuneApi({ 'cand_mlx|probe|': { rates: [72, 72, 72], accepted: 80 }, 'cand_mlx|default|': { rates: [50, 50, 50] } })
  renderTuning()
  fireEvent.click(await screen.findByRole('button', { name: /^이 엔진만 측정/ }))
  expect(within(screen.getByRole('region', { name: '측정 계획' })).queryByRole('region', { name: 'llama.cpp Metal 파일' })).toBeNull()
  expect(screen.queryByRole('button', { name: /^이 엔진만 측정/ })).toBeNull()
  expect(api.started()).toEqual([])
  await agree()
  const result = await screen.findByRole('region', { name: '튜닝 결과' })
  expect(api.posts('/api/v1/jobs').map(call => call.body!.candidate_id)).toEqual(['cand_mlx', 'cand_mlx'])
  expect(api.posts('/api/v1/installation-plans/generate').every(call => !('draft_tokens' in call.body!))).toBe(true)
  expect(result.textContent).toContain('추천 기본 설정보다 44% 빠른 설정을 찾았습니다: MLX · 초안 qwen3-0-6b (3토큰)')
  expect(result.textContent).toContain('MLX: 토큰당 수락 확률 α≈0.89(초안 3토큰 수락률 80%에서 역산) · 초안 비용 c≈0.45(실측에서 역산) → 논문 식으로 예측한 최적 초안 토큰 수 3 · 지금 값과 예측 차이가 3% 미만이라 추가 측정 생략')
})

it('측정 중단은 실행 중인 작업을 취소하고 더 묻거나 측정하지 않는다', async () => {
  const api = tuneApi({ 'cand_mlx|probe|': { rates: [60, 60, 60] } }, { hold: true, progress: `Progress: phase=download stage=model done_bytes=${300 * MIB} total_bytes=${600 * MIB}` })
  renderTuning()
  await agree()
  const running = await screen.findByRole('region', { name: '측정 진행' })
  await waitFor(() => expect(running.textContent).toContain('측정 1/4 · MLX · 초안 qwen3-0-6b (3토큰) · 모델 받는 중 300 / 600 MiB (50%)'))
  fireEvent.click(screen.getByRole('button', { name: '측정 중단' }))
  const result = await screen.findByRole('region', { name: '튜닝 결과' })
  expect(api.posts(/\/cancel$/).map(call => call.path)).toEqual(['/api/v1/jobs/job_1/cancel'])
  expect(api.posts(/\/chat\/messages$/)).toHaveLength(0)
  expect(api.posts('/api/v1/jobs')).toHaveLength(1)
  expect(api.posts(/\/consents$/)).toHaveLength(1)
  expect(running.textContent).toContain('측정을 멈췄습니다. 끝난 측정만 비교합니다.')
  expect(running.textContent).toContain('측정 2/4 · MLX · 초안 없음 · 측정하지 않음')
  expect(result.textContent).toContain('속도를 잰 설정이 없습니다')
  expect(within(result).queryByRole('button', { name: /대화 시작/ })).toBeNull()
})

it('진단이 오래되면 측정을 멈추고 다시 진단하라고 안내한다', async () => {
  const stale = { 'cand_mlx|probe|': 'Plan needs the latest fresh capability report' }
  const api = tuneApi({}, { refused: stale })
  const onRediagnose = vi.fn()
  renderTuning(mlx, { onRediagnose })
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('하드웨어를 다시 진단한 뒤 자동 튜닝을 다시 시작해 주세요.')
  expect(api.modes()).toEqual(['cand_mlx|probe|'])
  expect(api.started()).toEqual([])
  fireEvent.click(within(alert).getByRole('button', { name: '하드웨어 다시 진단' }))
  expect(onRediagnose).toHaveBeenCalled()
})

it('측정 도중 진단이 만료되면 끝난 측정만 비교하고 대화 시작을 권하지 않는다', async () => {
  const refused: Record<string, string> = {}
  const api = tuneApi({ 'cand_mlx|probe|': { rates: [60, 60, 60] } }, { refused })
  renderTuning()
  await screen.findByRole('region', { name: '측정 계획' })
  refused['cand_mlx|default|'] = 'Plan needs the latest fresh capability report'
  await agree()
  const result = await screen.findByRole('region', { name: '튜닝 결과' })
  expect(api.posts('/api/v1/jobs')).toHaveLength(1)
  expect(screen.getByRole('alert').textContent).toContain('끝난 측정만 비교합니다.')
  expect(result.textContent).toContain('이 PC에서 가장 빠른 설정은 MLX · 초안 qwen3-0-6b (3토큰)입니다.')
  expect(within(result).queryByRole('button', { name: /대화 시작/ })).toBeNull()
})

function renderPlan(candidate: Candidate, purpose: 'chat' | 'coding' = 'chat', setting?: Parameters<typeof PlanPage>[0]['setting']) {
  render(<PlanPage hostId="host_1" recommendation={{ ...recommendation, input: { ...recommendation.input, purpose } }} candidate={candidate} setting={setting}
    onConsented={() => {}} onRediagnose={() => {}} onBack={() => {}} />)
}
const entry: TuningEntry = { draft: true, draft_tokens: 2, label: 'MLX · 초안 qwen3-0-6b (2토큰)', speed: 80, spread: [79, 81], acceptance: 0.7, context: 8192,
  purpose: 'coding', measured_at: '2026-11-27T10:00:00.000Z', faster: null }
function remember(candidate: Candidate, value: TuningEntry) {
  const { configuration } = candidate
  localStorage.setItem(`llm-compass.tuning-v2|host_1|${configuration.model_id}|${configuration.model_revision}|${configuration.quantization}|${candidate.runtime.profile_id}|${value.purpose}`, JSON.stringify(value))
}

it('튜닝에서 고른 설정은 설치 계획 요청에 speculative와 draft_tokens로 전달한다', async () => {
  const api = tuneApi({})
  renderPlan(mlx, 'chat', { speculative: 'probe', draftTokens: 2, purpose: 'coding' })
  await waitFor(() => expect(screen.getByText('자동 튜닝에서 고른 설정(코딩)').parentElement?.textContent).toContain('MLX · 초안 qwen3-0-6b (2토큰)'))
  expect(api.posts('/api/v1/installation-plans/generate')[0].body).toEqual({ host_id: 'host_1', recommendation_id: 'rec_1', candidate_id: 'cand_mlx', speculative: 'probe', draft_tokens: 2 })
})

it('같은 용도의 튜닝 기록이 있으면 계획에 적용하고 알린다', async () => {
  const api = tuneApi({})
  remember(mlx, entry)
  renderPlan(mlx, 'coding')
  expect((await screen.findByText(/^자동 튜닝 기록 적용/)).textContent).toBe('자동 튜닝 기록 적용(코딩) · MLX · 초안 qwen3-0-6b (2토큰) · 80.0 tok/s · 문맥 8,192에서 측정')
  await waitFor(() => expect(screen.getByText('총 다운로드 용량')).toBeTruthy())
  expect(api.posts('/api/v1/installation-plans/generate').map(call => call.body)).toEqual([
    { host_id: 'host_1', recommendation_id: 'rec_1', candidate_id: 'cand_mlx', speculative: 'probe', draft_tokens: 2 }])

  // A candidate with a granted draft keeps its mode; a draft-less entry plans without the draft.
  cleanup()
  const granted: Candidate = { ...mlx, speculative: { draft_model_id: 'qwen3-0-6b', num_draft_tokens: 3 } }
  remember(granted, { ...entry, draft: false, draft_tokens: null, label: 'MLX · 초안 없음' })
  renderPlan(granted, 'coding')
  await screen.findByText(/^자동 튜닝 기록 적용\(코딩\) · MLX · 초안 없음/)
  await waitFor(() => expect(api.posts('/api/v1/installation-plans/generate')).toHaveLength(2))
  expect(api.posts('/api/v1/installation-plans/generate')[1].body).toEqual({ host_id: 'host_1', recommendation_id: 'rec_1', candidate_id: 'cand_mlx', speculative: 'off' })
})

it('다른 용도의 기록과 읽을 수 없는 기록은 쓰지 않는다', async () => {
  const api = tuneApi({})
  remember(mlx, entry)
  renderPlan(mlx, 'chat')
  await waitFor(() => expect(screen.getByText('총 다운로드 용량')).toBeTruthy())
  expect(screen.queryByText(/자동 튜닝 기록 적용/)).toBeNull()
  cleanup()
  localStorage.setItem(`llm-compass.tuning-v2|host_1|${mlx.configuration.model_id}|${mlx.configuration.model_revision}|${mlx.configuration.quantization}|${mlx.runtime.profile_id}|chat`, '{broken')
  renderPlan(mlx, 'chat')
  await waitFor(() => expect(screen.getByText('총 다운로드 용량')).toBeTruthy())
  expect(api.posts('/api/v1/installation-plans/generate').map(call => call.body)).toEqual([
    { host_id: 'host_1', recommendation_id: 'rec_1', candidate_id: 'cand_mlx' }, { host_id: 'host_1', recommendation_id: 'rec_1', candidate_id: 'cand_mlx' }])
})

it('기억한 초안을 서버가 거절하면 추천 기본 설정으로 계획하고 알린다', async () => {
  const api = tuneApi({}, { refused: { 'cand_mlx|probe|2': 'Draft token count needs a draft model' } })
  remember(mlx, entry)
  renderPlan(mlx, 'coding')
  expect(await screen.findByText('기억한 초안 설정을 지금은 쓸 수 없어 추천 기본 설정으로 진행합니다')).toBeTruthy()
  await waitFor(() => expect(screen.getByText('총 다운로드 용량')).toBeTruthy())
  expect(screen.queryByText(/자동 튜닝 기록 적용/)).toBeNull()
  expect(screen.queryByRole('alert')).toBeNull()
  expect(api.modes()).toEqual(['cand_mlx|probe|2', 'cand_mlx|default|'])
})
