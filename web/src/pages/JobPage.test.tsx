import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import JobPage from './JobPage'
import { timing } from '../api/client'
import type { ChatMessage, Job } from '../api/types'
import { apiError, mockApi, sequence } from '../test/mockApi'
import type { Call } from '../test/mockApi'
import { assistantMessage, chatJob, consent, cpuCandidate, failedResult, logs, metalCandidate, mlxCandidate, mlxLogs, mlxPlan, plan, queuedJob, readyRecommendation, runningJob, succeededJob, succeededResult, userMessage } from '../test/fixtures'

beforeEach(() => { timing.pollMs = 1; timing.chatPollMs = 1 })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function renderJob(candidate = metalCandidate) {
  render(<JobPage hostId="host_1" recommendation={readyRecommendation} candidate={candidate} plan={plan} consent={consent} onChangeCandidate={() => {}} onRediagnose={() => {}} />)
}

it('작업을 만들고 끝날 때까지 상태·로그를 가져온 뒤 출력·tok/s·GPU 오프로드를 보여 준다', async () => {
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: queuedJob } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: sequence({ body: queuedJob }, { body: runningJob }, { body: succeededJob }) },
    { method: 'GET', path: /^\/api\/v1\/jobs\/job_1\/logs\?limit=100&after_sequence=0$/, reply: sequence({ body: [] }, { body: logs.slice(0, 1) }) },
    { method: 'GET', path: /^\/api\/v1\/jobs\/job_1\/logs\?limit=100&after_sequence=1$/, reply: { body: logs.slice(1) } },
    { method: 'GET', path: /^\/api\/v1\/jobs\/job_1\/logs\?limit=100&after_sequence=4$/, reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: succeededResult } },
  ])
  renderJob()
  fireEvent.change(screen.getByLabelText('프롬프트'), { target: { value: '안녕하세요' } })
  fireEvent.change(screen.getByLabelText('최대 생성 토큰 (1–1024)'), { target: { value: '64' } })
  fireEvent.click(screen.getByRole('button', { name: '작업 실행' }))

  const result = await screen.findByRole('region', { name: '실행 결과' })
  expect(mock.posts('/api/v1/jobs')[0].body).toEqual({
    host_id: 'host_1', recommendation_id: 'rec_1', candidate_id: 'cand_metal', plan_id: 'plan_1', consent_id: 'consent_1',
    configuration: metalCandidate.configuration, dataset: null, input: { prompt: '안녕하세요', max_tokens: 64 },
  })
  for (const text of ['완료 · 실행 검증 통과', '143.27', '812.40', '96', 'MTL0 · 29/29 레이어 (전체 GPU 처리)', 'Metal · MTL0', '행렬 곱을 빠르게']) {
    expect(result.textContent).toContain(text)
  }
  const logList = screen.getByRole('list', { name: '작업 로그' })
  expect(within(logList).getAllByRole('listitem')).toHaveLength(4)
  expect(logList.textContent).not.toContain('행렬 곱을 빠르게')
  expect(screen.getByRole('button', { name: '다시 실행' })).toBeTruthy()
})

it('실패한 작업은 실패 코드와 미확인 성능을 보여 준다', async () => {
  mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: queuedJob } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: { body: { ...queuedJob, status: 'failed' } } },
    { method: 'GET', path: /\/logs/, reply: { body: [{ ...logs[0], message: 'Job failed: RUNNER_START_FAILED', level: 'error' }] } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: failedResult } },
  ])
  renderJob(cpuCandidate)
  fireEvent.click(screen.getByRole('button', { name: '작업 실행' }))
  const result = await screen.findByRole('region', { name: '실행 결과' })
  expect(result.textContent).toContain('실패 · 실행 미검증 · RUNNER_START_FAILED')
  expect(result.textContent).toContain('CPU 실행 (GPU 미사용)')
  expect(result.textContent).toContain('Performance 로그')
})

async function runMlx(jobLogs = mlxLogs) {
  mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: { ...queuedJob, candidate_id: 'cand_mlx' } } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: { body: { ...succeededJob, candidate_id: 'cand_mlx' } } },
    { method: 'GET', path: /\/logs\?limit=100&after_sequence=0$/, reply: { body: jobLogs } },
    { method: 'GET', path: /\/logs\?limit=100&after_sequence=4$/, reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: succeededResult } },
  ])
  render(<JobPage hostId="host_1" recommendation={readyRecommendation} candidate={mlxCandidate} plan={mlxPlan} consent={consent} onChangeCandidate={() => {}} onRediagnose={() => {}} />)
  expect(screen.getByText('GPU · MLX')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '작업 실행' }))
  const result = await screen.findByRole('region', { name: '실행 결과' })
  await waitFor(() => expect(result.textContent).toContain('행렬 곱을 빠르게'))
  return result
}

it('MLX 작업은 미보고 load_ms·offloaded_layers를 확인되지 않음/해당 없음으로, MLX 최대 메모리를 그대로 보여 준다', async () => {
  const result = await runMlx()
  const metrics = within(result).getByLabelText('성능')
  for (const text of ['생성 속도450.20 tok/s', '프롬프트 처리 속도1204.55 tok/s', '생성 토큰96 개', '모델 로드확인되지 않음']) expect(metrics.textContent).toContain(text)
  for (const text of ['실행 백엔드MLX · gpu', 'GPU 오프로드해당 없음 (MLX는 통합 메모리에서 전체 모델을 GPU로 실행)', 'MLX 최대 메모리0.689 GB (mlx_lm 보고값)']) {
    expect(result.textContent).toContain(text)
  }
  expect(result.textContent).not.toContain('unknown')
  expect(result.querySelector('.info-row strong.unknown')).toBeNull()
  expect(result.textContent).not.toContain('추측 디코딩')
})

it('초안 모델을 쓴 MLX 작업은 speculative=draft:<모델>/<토큰 수>를 추측 디코딩 줄로 보여 준다', async () => {
  const draftLogs = mlxLogs.map(entry => ({ ...entry, message: entry.message.replace('speculative=none', 'speculative=draft:qwen3-0-6b-mlx/3') }))
  const result = await runMlx(draftLogs)
  expect(result.textContent).toContain('추측 디코딩초안 모델 qwen3-0-6b-mlx · 초안 토큰 3개')
  expect(result.textContent).toContain('생성 속도450.20 tok/s')
})

it('llama.cpp 작업에는 MLX 최대 메모리 줄이 없다', async () => {
  mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: queuedJob } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: { body: succeededJob } },
    { method: 'GET', path: /\/logs\?limit=100&after_sequence=0$/, reply: { body: logs } },
    { method: 'GET', path: /\/logs\?limit=100&after_sequence=4$/, reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: succeededResult } },
  ])
  renderJob()
  fireEvent.click(screen.getByRole('button', { name: '작업 실행' }))
  const result = await screen.findByRole('region', { name: '실행 결과' })
  await waitFor(() => expect(result.textContent).toContain('행렬 곱을 빠르게'))
  expect(result.textContent).not.toContain('MLX 최대 메모리')
  expect(result.textContent).not.toContain('추측 디코딩')
})

it('작업 생성 409를 세부 코드와 함께 보여 준다', async () => {
  mockApi([{ method: 'POST', path: '/api/v1/jobs', reply: apiError(409, 'CONFLICT', 'Runtime profile is unavailable', [{ field: '', code: 'RUNTIME_PROFILE_UNAVAILABLE' }]) }])
  renderJob()
  fireEvent.click(screen.getByRole('button', { name: '작업 실행' }))
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('작업을 시작하지 못했습니다.')
  expect(alert.textContent).toContain('RUNTIME_PROFILE_UNAVAILABLE')
  expect(within(alert).getByRole('button', { name: '다른 후보 선택' })).toBeTruthy()
})

it('실행 중인 작업을 취소 요청할 수 있다', async () => {
  const cancelled = { ...queuedJob, status: 'cancelled', cancel_requested: true }
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: queuedJob } },
    { method: 'POST', path: '/api/v1/jobs/job_1/cancel', reply: { status: 202, body: { ...queuedJob, cancel_requested: true } } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: () => mock.posts('/api/v1/jobs/job_1/cancel').length ? { body: cancelled } : { body: queuedJob } },
    { method: 'GET', path: /\/logs/, reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: { ...failedResult, status: 'cancelled', failure_code: null } } },
  ])
  renderJob()
  fireEvent.click(screen.getByRole('button', { name: '작업 실행' }))
  fireEvent.click(await screen.findByRole('button', { name: '작업 취소' }))
  const result = await screen.findByRole('region', { name: '실행 결과' })
  expect(result.textContent).toContain('취소됨')
})

it('잘못된 최대 토큰 값이면 실행을 막는다', () => {
  mockApi([])
  renderJob()
  fireEvent.change(screen.getByLabelText('최대 생성 토큰 (1–1024)'), { target: { value: '2000' } })
  expect((screen.getByRole('button', { name: '작업 실행' }) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.change(screen.getByLabelText('프롬프트'), { target: { value: '   ' } })
  fireEvent.change(screen.getByLabelText('최대 생성 토큰 (1–1024)'), { target: { value: '10' } })
  expect((screen.getByRole('button', { name: '작업 실행' }) as HTMLButtonElement).disabled).toBe(true)
})

it('완료 후 로그를 마지막으로 한 번 더 가져온다', async () => {
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: queuedJob } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: { body: succeededJob } },
    { method: 'GET', path: /after_sequence=0$/, reply: sequence({ body: [] }, { body: logs }) },
    { method: 'GET', path: /after_sequence=4$/, reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: succeededResult } },
  ])
  renderJob()
  fireEvent.click(screen.getByRole('button', { name: '작업 실행' }))
  await waitFor(() => expect(screen.getByRole('region', { name: '실행 결과' }).textContent).toContain('143.27'))
  expect(mock.calls.filter(call => call.path.includes('/logs'))).toHaveLength(2)
})

/** A chat-mode backend: the "agent" answers each pending user message on the next poll. */
function chatBackend(reply: (message: ChatMessage, n: number) => ChatMessage) {
  const messages: ChatMessage[] = [userMessage(1, '안녕하세요')]
  let job: Job = { ...chatJob, status: 'running' }
  const after = (call: Call) => {
    const cursor = new URL(call.path, 'http://x').searchParams.get('after')
    const start = cursor === null ? 0 : messages.findIndex(message => message.message_id === cursor) + 1
    return messages.slice(start)
  }
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: chatJob } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: () => ({ body: job }) },
    { method: 'GET', path: /\/logs/, reply: { body: [] } },
    { method: 'GET', path: /^\/api\/v1\/jobs\/job_1\/chat\/messages(\?after=msg_\d+)?$/, reply: call => {
      const pending = messages.at(-1)
      if (pending?.role === 'user') messages.push(reply(pending, messages.length + 1))
      return { body: { messages: after(call) } }
    } },
    { method: 'POST', path: '/api/v1/jobs/job_1/chat/messages', reply: call => {
      const created = userMessage(messages.length + 1, String(call.body?.content))
      messages.push(created)
      return { status: 201, body: created }
    } },
    { method: 'POST', path: '/api/v1/jobs/job_1/cancel', reply: () => {
      job = { ...job, status: 'cancelled', cancel_requested: true }
      return { status: 202, body: job }
    } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: { ...failedResult, status: 'cancelled', failure_code: null } } },
  ])
  return mock
}

async function startChat() {
  renderJob()
  fireEvent.click(screen.getByRole('radio', { name: /대화 모드/ }))
  fireEvent.change(screen.getByLabelText('첫 메시지'), { target: { value: '안녕하세요' } })
  fireEvent.change(screen.getByLabelText('대화 대기 시간 (분, 1–60)'), { target: { value: '5' } })
  fireEvent.click(screen.getByRole('button', { name: '대화 시작' }))
  return screen.findByRole('region', { name: '대화' })
}

it('대화 모드는 mode chat·대기 시간으로 작업을 만들고, 답변마다 tok/s를 보여 주며, 대화 종료로 취소한다', async () => {
  const mock = chatBackend((message, n) => assistantMessage(n, Number(message.message_id.slice(4)), `${message.content}에 대한 답변`, n === 2 ? 143.27 : 151.07))
  const chat = await startChat()
  expect(mock.posts('/api/v1/jobs')[0].body?.input).toEqual({ prompt: '안녕하세요', max_tokens: 1024, mode: 'chat', idle_timeout_seconds: 300 })
  await waitFor(() => expect(chat.textContent).toContain('안녕하세요에 대한 답변'))
  expect(chat.textContent).toContain('생성 143.3 tok/s · 프롬프트 처리 812.4 tok/s · 토큰 42개')
  expect(chat.textContent).toContain('5분 동안 새 메시지가 없으면')
  expect(screen.queryByRole('button', { name: '작업 취소' })).toBeNull()

  fireEvent.change(within(chat).getByLabelText('메시지'), { target: { value: '  두 번째 질문 ' } })
  fireEvent.click(within(chat).getByRole('button', { name: '보내기' }))
  await waitFor(() => expect(chat.textContent).toContain('두 번째 질문에 대한 답변'))
  expect(mock.posts('/api/v1/jobs/job_1/chat/messages').map(call => call.body)).toEqual([{ content: '두 번째 질문' }])
  expect(chat.textContent).toContain('생성 151.1 tok/s')
  expect(chat.textContent).toContain('답변2개 · 평균 생성 속도 147.2 tok/s')
  expect(within(within(chat).getByRole('list', { name: '대화 기록' })).getAllByRole('listitem')).toHaveLength(4)

  fireEvent.click(within(chat).getByRole('button', { name: '대화 종료' }))
  const result = await screen.findByRole('region', { name: '실행 결과' })
  expect(result.textContent).toContain('취소됨')
  expect(result.textContent).not.toContain('출력 미리보기')
  await waitFor(() => expect(chat.textContent).toContain('대화가 끝났습니다.'))
  expect(within(chat).queryByLabelText('메시지')).toBeNull()
  expect(mock.posts('/api/v1/jobs/job_1/cancel')).toHaveLength(1)
  expect(screen.getByRole('button', { name: '새 대화 시작' })).toBeTruthy()
  // First poll has no cursor; later ones continue after the last message seen, once more after the end.
  const polls = mock.calls.filter(call => call.method === 'GET' && call.path.includes('/chat/messages')).map(call => call.path)
  expect(polls[0]).toBe('/api/v1/jobs/job_1/chat/messages')
  expect(polls).toContain('/api/v1/jobs/job_1/chat/messages?after=msg_2')
  expect(polls.at(-1)).toBe('/api/v1/jobs/job_1/chat/messages?after=msg_4')
})

it('답변을 기다리는 동안 보내기를 막고, Enter는 보내되 한글 조합 중 Enter는 보내지 않는다', async () => {
  let answer = false
  const mock = chatBackend((message, n) => assistantMessage(n, Number(message.message_id.slice(4)), '답변'))
  // Hold the first reply until the test releases it.
  const handler = mock.fetch.getMockImplementation()!
  mock.fetch.mockImplementation(async (input, init) => {
    if (!answer && String(input).includes('/chat/messages') && (init?.method ?? 'GET') === 'GET') {
      return new Response(JSON.stringify({ messages: String(input).includes('after=') ? [] : [userMessage(1, '안녕하세요')] }), { status: 200 })
    }
    return handler(input, init)
  })
  const chat = await startChat()
  const box = within(chat).getByLabelText('메시지')
  fireEvent.change(box, { target: { value: '다음 질문' } })
  await waitFor(() => expect(chat.textContent).toContain('첫 답변을 만들고 있습니다'))
  expect((within(chat).getByRole('button', { name: '보내기' }) as HTMLButtonElement).disabled).toBe(true)
  answer = true
  await waitFor(() => expect((within(chat).getByRole('button', { name: '보내기' }) as HTMLButtonElement).disabled).toBe(false))
  fireEvent.keyDown(box, { key: 'Enter', isComposing: true })
  expect(mock.posts('/api/v1/jobs/job_1/chat/messages')).toHaveLength(0)
  fireEvent.keyDown(box, { key: 'Enter' })
  await waitFor(() => expect(mock.posts('/api/v1/jobs/job_1/chat/messages')).toHaveLength(1))
})

it('실패한 답변과 보내기 409(CHAT_NOT_AVAILABLE)를 보여 준다', async () => {
  const mock = chatBackend((message, n) => ({ ...assistantMessage(n, Number(message.message_id.slice(4)), '', null), status: 'failed' }))
  const chat = await startChat()
  await waitFor(() => expect(chat.textContent).toContain('답변을 만들지 못했습니다.'))
  const handler = mock.fetch.getMockImplementation()!
  mock.fetch.mockImplementation(async (input, init) => init?.method === 'POST' && String(input).endsWith('/chat/messages')
    ? new Response(JSON.stringify(apiError(409, 'CONFLICT', 'Chat is not available', [{ field: '', code: 'CHAT_NOT_AVAILABLE' }]).body), { status: 409 })
    : handler(input, init))
  fireEvent.change(within(chat).getByLabelText('메시지'), { target: { value: '또 질문' } })
  fireEvent.click(within(chat).getByRole('button', { name: '보내기' }))
  const alert = await within(chat).findByRole('alert')
  expect(alert.textContent).toContain('메시지를 보내지 못했습니다.')
  expect(alert.textContent).toContain('CHAT_NOT_AVAILABLE')
})

it('대화 대기 시간이 1–60분을 벗어나면 대화를 시작하지 않는다', () => {
  mockApi([])
  renderJob()
  fireEvent.click(screen.getByRole('radio', { name: /대화 모드/ }))
  expect(screen.getByLabelText('답변당 최대 생성 토큰 (1–1024)')).toBeTruthy()
  fireEvent.change(screen.getByLabelText('대화 대기 시간 (분, 1–60)'), { target: { value: '61' } })
  expect((screen.getByRole('button', { name: '대화 시작' }) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.change(screen.getByLabelText('대화 대기 시간 (분, 1–60)'), { target: { value: '60' } })
  expect((screen.getByRole('button', { name: '대화 시작' }) as HTMLButtonElement).disabled).toBe(false)
})

it('서버가 대화 모드를 돌려주지 않은 작업은 한 번 실행으로 보여 준다', async () => {
  mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: queuedJob } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: { body: runningJob } },
    { method: 'GET', path: /\/logs/, reply: { body: [] } },
  ])
  renderJob()
  fireEvent.click(screen.getByRole('radio', { name: /대화 모드/ }))
  fireEvent.click(screen.getByRole('button', { name: '대화 시작' }))
  expect(await screen.findByRole('button', { name: '작업 취소' })).toBeTruthy()
  expect(screen.queryByRole('region', { name: '대화' })).toBeNull()
})

it('실패한 작업은 실패 코드의 원인·조치와 펼쳐진 맞춤 가이드의 해당 항목을, 초안 작업은 수락률을 보여 준다', async () => {
  const draftLogs = [...logs.slice(0, 3), { ...logs[3], log_id: 'log_5', sequence: 5, message: 'Draft acceptance: 67/156 drafted tokens accepted (42.9%)' }]
  mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: queuedJob } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: { body: { ...queuedJob, status: 'failed' } } },
    { method: 'GET', path: /\/logs/, reply: sequence({ body: draftLogs }, { body: [] }) },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: { ...failedResult, execution_validation: 'FAILED', failure_code: 'GPU_OFFLOAD_INCOMPLETE' } } },
  ])
  render(<JobPage hostId="host_1" recommendation={readyRecommendation} candidate={metalCandidate} plan={plan} consent={consent} report={null} onChangeCandidate={() => {}} onRediagnose={() => {}} />)
  fireEvent.click(screen.getByRole('button', { name: '작업 실행' }))
  const result = await screen.findByRole('region', { name: '실행 결과' })
  expect(result.textContent).toContain('42.9% (67/156 토큰)')
  const help = within(result).getByRole('note', { name: '오류 GPU_OFFLOAD_INCOMPLETE 해결' })
  expect(help.textContent).toContain('GPU 오프로드 불완전')
  expect(within(result).getByRole('link', { name: 'GPU_OFFLOAD_INCOMPLETE' }).getAttribute('href')).toBe('#guide-error-GPU_OFFLOAD_INCOMPLETE')
  const guide = screen.getByText('이 설정의 맞춤 가이드 · 오류 해결').closest('details')
  expect(guide?.open).toBe(true)
  expect(document.getElementById('guide-error-GPU_OFFLOAD_INCOMPLETE')?.getAttribute('aria-current')).toBe('true')
})
