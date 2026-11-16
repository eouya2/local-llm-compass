import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import HistoryPage from './HistoryPage'
import { timing } from '../api/client'
import type { Job, JobResult } from '../api/types'
import { apiError, mockApi, sequence } from '../test/mockApi'
import { capability, chatJob, logs, onlineHost, plan, queuedJob, readyRecommendation, succeededJob, succeededResult, userMessage, assistantMessage } from '../test/fixtures'

beforeEach(() => { timing.pollMs = 5; timing.chatPollMs = 5 })
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

const metadata = [
  { method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } },
  { method: 'GET', path: '/api/v1/recommendations/rec_1', reply: { body: readyRecommendation } },
  { method: 'GET', path: '/api/v1/installation-plans/plan_1', reply: { body: plan } },
  { method: 'GET', path: '/api/v1/hosts/host_1/capabilities/report_1', reply: { body: capability } },
]
const completed = [
  ...metadata,
  { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: [succeededJob] } },
  { method: 'GET', path: '/api/v1/jobs/job_1', reply: { body: succeededJob } },
  { method: 'GET', path: /\/jobs\/job_1\/logs\?limit=100&after_sequence=0$/, reply: { body: logs } },
  { method: 'GET', path: /\/jobs\/job_1\/logs\?limit=100&after_sequence=4$/, reply: { body: [] } },
  { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: succeededResult } },
]
const renderJob = () => render(<HistoryPage selectedJobId="job_1" onRerun={() => {}} onBack={() => {}} />)

it('follows owner history pagination before selecting an existing job', async () => {
  const page = Array.from({ length: 100 }, (_, index): Job => ({ ...succeededJob, job_id: `job_${String(index).padStart(3, '0')}` }))
  const mock = mockApi([
    ...metadata,
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: page } },
    { method: 'GET', path: '/api/v1/jobs?limit=100&after_id=job_099', reply: { body: [{ ...succeededJob, job_id: 'job_100' }] } },
  ])
  const select = vi.fn()
  render(<HistoryPage onRerun={() => {}} onBack={() => {}} onSelect={select} />)
  const list = await screen.findByRole('region', { name: '작업 목록' })
  await waitFor(() => expect(within(list).getAllByRole('button', { name: /qwen3/ })).toHaveLength(101))
  fireEvent.click(within(list).getAllByRole('button', { name: /qwen3/ })[100])
  expect(select).toHaveBeenCalledWith('job_100')
  expect(mock.posts('/api/v1/jobs')).toHaveLength(0)
})

it('restores a running job directly by ID even when the history list is unavailable', async () => {
  const mock = mockApi([
    ...metadata,
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: apiError(503, 'UNAVAILABLE', 'list unavailable') },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: sequence({ body: { ...queuedJob, status: 'running' } }, { body: succeededJob }) },
    { method: 'GET', path: /\/jobs\/job_1\/logs\?/, reply: sequence(apiError(503, 'UNAVAILABLE', 'logs unavailable'), { body: logs }, { body: [] }) },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: succeededResult } },
  ])
  renderJob()
  const detail = await screen.findByRole('region', { name: '상태와 결과' })
  await within(detail).findByText(/실행 검증 통과/)
  expect(mock.calls.filter(call => call.path === '/api/v1/jobs/job_1').length).toBeGreaterThanOrEqual(2)
  expect(mock.posts('/api/v1/jobs')).toHaveLength(0)
  expect(mock.calls.some(call => call.path.endsWith('after_sequence=0'))).toBe(true)
})

it('recovers failed terminal logs and results independently without creating a job', async () => {
  const mock = mockApi(completed.map(handler => handler.path === '/api/v1/jobs/job_1/result'
    ? { ...handler, reply: sequence(apiError(503, 'UNAVAILABLE', 'result unavailable'), { body: succeededResult }) }
    : handler.path instanceof RegExp && handler.path.test('/jobs/job_1/logs?limit=100&after_sequence=0')
      ? { ...handler, reply: sequence(apiError(503, 'UNAVAILABLE', 'logs unavailable'), { body: logs }) } : handler))
  renderJob()
  const failure = await screen.findByText('작업 결과를 불러오지 못했습니다.')
  fireEvent.click(within(failure.closest('[role="alert"]') as HTMLElement).getByRole('button'))
  await screen.findByText(/실행 검증 통과/)
  await waitFor(() => expect(screen.queryAllByRole('alert')).toHaveLength(0))
  expect(mock.posts('/api/v1/jobs')).toHaveLength(0)
})

it('restores chat messages and sends to the same existing job', async () => {
  const initial = [userMessage(1, 'stored first prompt'), assistantMessage(2, 1, 'stored answer')]
  const mock = mockApi([
    ...metadata,
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: { body: { ...chatJob, status: 'running' } } },
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: { body: onlineHost } },
    { method: 'GET', path: /\/jobs\/job_1\/logs\?/, reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_1/chat/messages', reply: { body: { messages: initial } } },
    { method: 'GET', path: /\/chat\/messages\?after=/, reply: { body: { messages: [] } } },
    { method: 'POST', path: '/api/v1/jobs/job_1/chat/messages', reply: { body: userMessage(3, 'continue existing chat') } },
  ])
  renderJob()
  await screen.findByText('stored answer')
  fireEvent.change(screen.getByLabelText('메시지'), { target: { value: 'continue existing chat' } })
  fireEvent.click(screen.getByRole('button', { name: '보내기' }))
  await waitFor(() => expect(mock.posts('/api/v1/jobs/job_1/chat/messages')).toHaveLength(1))
  expect(mock.posts('/api/v1/jobs/job_1/chat/messages')[0].body).toEqual({ content: 'continue existing chat' })
  expect(mock.posts('/api/v1/jobs')).toHaveLength(0)
})

it('uses a confirmed terminal cancel response rather than leaving the job running', async () => {
  const cancelled: JobResult = { ...succeededResult, status: 'cancelled', execution_validation: 'NOT_TESTED', artifacts: [] }
  let cancelledOnServer = false
  const mock = mockApi([
    ...metadata,
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: () => ({ body: { ...queuedJob, status: cancelledOnServer ? 'cancelled' : 'running' } }) },
    { method: 'GET', path: /\/jobs\/job_1\/logs\?/, reply: { body: [] } },
    { method: 'POST', path: '/api/v1/jobs/job_1/cancel', reply: () => { cancelledOnServer = true; return { body: cancelled } } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: cancelled } },
  ])
  renderJob()
  fireEvent.click(await screen.findByRole('button', { name: '작업 취소' }))
  await screen.findByText(/취소됨 · 실행 미검증/)
  expect(mock.posts('/api/v1/jobs/job_1/cancel')).toHaveLength(1)
  expect(mock.posts('/api/v1/jobs')).toHaveLength(0)
})

it('downloads exactly the server evidence manifest as JSON', async () => {
  const bundle = { schema_version: 'evidence-bundle-v1', checksum: 'sha256:abc', manifest: { job_id: 'job_1', events: [], result: succeededResult } }
  mockApi([...completed, { method: 'POST', path: '/api/v1/jobs/job_1/evidence-bundle', reply: { body: bundle } }])
  const create = vi.fn((_value: Blob) => 'blob:evidence')
  const revoke = vi.fn()
  const NativeURL = URL
  vi.stubGlobal('URL', class extends NativeURL { static createObjectURL = create; static revokeObjectURL = revoke })
  const clicked: HTMLAnchorElement[] = []
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) { clicked.push(this) })
  renderJob()
  fireEvent.click(await screen.findByRole('button', { name: '증적 번들 내려받기' }))
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
  const blob = create.mock.calls[0][0]
  const reader = new FileReader()
  reader.readAsText(blob)
  await waitFor(() => expect(reader.readyState).toBe(FileReader.DONE))
  expect(reader.error).toBeNull()
  expect(JSON.parse(String(reader.result))).toEqual(bundle)
  expect(blob.type).toBe('application/json')
  expect(clicked[0].download).toBe('evidence-bundle-job_1.json')
  expect(clicked[0].href).toBe('blob:evidence')
  await waitFor(() => expect(revoke).toHaveBeenCalledWith('blob:evidence'))
})

it.each(['LEASE_EXPIRED', 'RUNNER_CLEANUP_FAILED'])('does not offer rerun when %s leaves stopping unconfirmed', async failureCode => {
  const result = { ...succeededResult, status: 'timed_out', execution_validation: 'NOT_TESTED', failure_code: failureCode }
  const mock = mockApi(completed.map(handler => handler.path === '/api/v1/jobs/job_1/result' ? { ...handler, reply: { body: result } } : handler))
  renderJob()
  await screen.findByRole('region', { name: '같은 설정으로 다시' })
  expect(screen.queryByRole('button', { name: '다시 진단하고 같은 설정 찾기' })).toBeNull()
  expect(mock.posts(/diagnostics|recommendations|\/jobs$/)).toHaveLength(0)
})

it('restores a running training job and reports only the actual returned metrics and adapter', async () => {
  const configuration = { ...succeededJob.configuration, workload: 'lora' as const, batch_size: 2, context_length: 256,
    training: { dataset_revision: 'fixed-revision', lora_rank: 8, iters: 2, max_seq_length: 256, num_layers: 8 } }
  const job: Job = { ...succeededJob, input: null, configuration, dataset: { dataset_id: 'fixed-data', revision: 'fixed-revision', format: 'jsonl-text-v1', checksum: `sha256:${'d'.repeat(64)}`, license: 'cc0-1.0', source: 'https://example.com/data.jsonl', split: 'train' } }
  const result: JobResult = { ...succeededResult, training_metrics: { workload: 'lora', iters: 2, lora_rank: 8, num_layers: 8, batch_size: 2, max_seq_length: 256,
    seconds: 5, seconds_per_iter: 2.5, peak_memory_bytes: 1000, peak_rss_bytes: 2000, validation_loss_before: 3, validation_loss_after: 2,
    keyword_hits_before: 0, keyword_hits_after: 1, eval_items: 1, adapter_bytes: 500, evaluation_scope: 'training_facts_memorization',
    eval_results: [{ prompt: 'fixture question', expected_keywords: ['fixture answer'], before: 'before training', after: 'after training' }] },
    artifacts: [{ artifact_id: 'adapter_1', kind: 'adapter', checksum: `sha256:${'c'.repeat(64)}`, size_bytes: 500, media_type: 'application/octet-stream' }] }
  const mock = mockApi(completed.map(handler => handler.path === '/api/v1/jobs/job_1'
    ? { ...handler, reply: sequence({ body: { ...job, status: 'running' } }, { body: job }) }
    : handler.path === '/api/v1/jobs/job_1/result' ? { ...handler, reply: { body: result } } : handler))
  renderJob()
  const metrics = await screen.findByRole('region', { name: '학습 전후 비교' })
  expect(within(metrics).getByText('before training')).toBeTruthy()
  expect(within(metrics).getByText('after training')).toBeTruthy()
  expect(metrics.textContent).toContain(result.artifacts[0].checksum)
  expect(mock.posts('/api/v1/jobs')).toHaveLength(0)
})

it('recovers closed chat retrieval without creating or sending any work', async () => {
  const mock = mockApi([
    ...completed.map(handler => handler.path === '/api/v1/jobs/job_1' ? { ...handler, reply: { body: { ...chatJob, status: 'succeeded' } } } : handler),
    { method: 'GET', path: '/api/v1/jobs/job_1/chat/messages', reply: sequence(apiError(503, 'UNAVAILABLE', 'chat unavailable'), { body: { messages: [userMessage(1, 'saved question'), assistantMessage(2, 1, 'saved closed answer')] } }) },
  ])
  renderJob()
  const failure = await screen.findByText('대화 내용을 가져오지 못했습니다.')
  fireEvent.click(within(failure.closest('[role="alert"]') as HTMLElement).getByRole('button'))
  await screen.findByText('saved closed answer')
  expect(screen.queryByRole('button', { name: '보내기' })).toBeNull()
  expect(mock.calls.filter(call => call.method === 'POST')).toHaveLength(0)
})

it('restores the tail of a finished conversation beyond the server page boundary', async () => {
  const firstPage = Array.from({ length: 100 }, (_, index) => [
    userMessage(index * 2 + 1, `question ${index + 1}`),
    assistantMessage(index * 2 + 2, index * 2 + 1, `answer ${index + 1}`),
  ]).flat()
  const mock = mockApi([
    ...completed.map(handler => handler.path === '/api/v1/jobs/job_1'
      ? { ...handler, reply: { body: { ...chatJob, status: 'succeeded' } } } : handler),
    { method: 'GET', path: '/api/v1/jobs/job_1/chat/messages', reply: { body: { messages: firstPage } } },
    { method: 'GET', path: '/api/v1/jobs/job_1/chat/messages?after=msg_200', reply: { body: { messages: [
      userMessage(201, 'last question'), assistantMessage(202, 201, 'last saved answer'),
    ] } } },
  ])
  renderJob()
  const conversation = await screen.findByRole('list', { name: '대화 기록' })
  await within(conversation).findByText('last saved answer')
  expect(within(conversation).getAllByRole('listitem')).toHaveLength(202)
  expect(mock.posts('/api/v1/jobs')).toHaveLength(0)
})

it.each([
  ['running', '실행 중'], ['succeeded', '완료'], ['failed', '실패'], ['timed_out', '시간 초과'],
] as const)('updates the list when the selected job becomes %s', async (status, label) => {
  const changed: Job = { ...queuedJob, status }
  const other: Job = { ...succeededJob, job_id: 'job_other' }
  const mock = mockApi([
    ...metadata,
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: [queuedJob, other] } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: sequence({ body: queuedJob }, { body: changed }) },
    { method: 'GET', path: /\/jobs\/job_1\/logs\?/, reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: { ...succeededResult, status } } },
  ])
  renderJob()
  const list = await screen.findByRole('region', { name: '작업 목록' })
  await waitFor(() => {
    const rows = within(list).getAllByRole('button', { name: /qwen3/ })
    expect(rows).toHaveLength(2)
    expect(rows[0].textContent).toContain(label)
    expect(rows[1].textContent).toContain('완료')
    expect(rows[0].getAttribute('aria-pressed')).toBe('true')
  })
  expect(mock.posts('/api/v1/jobs')).toHaveLength(0)
})

it.each(['job', 'result'] as const)('updates the list after a %s cancel response', async responseKind => {
  const cancelled: Job = { ...queuedJob, status: 'cancelled', cancel_requested: true }
  const result: JobResult = { ...succeededResult, status: 'cancelled', execution_validation: 'NOT_TESTED', artifacts: [] }
  let cancelledOnServer = false
  mockApi([
    ...metadata,
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: [{ ...queuedJob, status: 'running' }] } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: () => ({ body: cancelledOnServer ? cancelled : { ...queuedJob, status: 'running' } }) },
    { method: 'GET', path: /\/jobs\/job_1\/logs\?/, reply: { body: [] } },
    { method: 'POST', path: '/api/v1/jobs/job_1/cancel', reply: () => {
      cancelledOnServer = true
      return { body: responseKind === 'job' ? cancelled : result }
    } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: result } },
  ])
  renderJob()
  fireEvent.click(await screen.findByRole('button', { name: '작업 취소' }))
  await screen.findByText(/취소됨 · 실행 미검증/)
  const list = screen.getByRole('region', { name: '작업 목록' })
  await waitFor(() => expect(within(list).getByRole('button', { name: /qwen3/ }).textContent).toContain('취소됨'))
})

it('keeps the detail status when an older list snapshot arrives later', async () => {
  const mock = mockApi(completed.map(handler => handler.path === '/api/v1/jobs?limit=100'
    ? { ...handler, reply: { body: [queuedJob] } } : handler))
  const fetch = globalThis.fetch
  let releaseList!: () => void
  const listResponse = new Promise<void>(resolve => { releaseList = resolve })
  vi.stubGlobal('fetch', async (...args: Parameters<typeof fetch>) => {
    const response = await fetch(...args)
    if (String(args[0]).endsWith('/jobs?limit=100')) await listResponse
    return response
  })
  renderJob()
  await screen.findByText(/완료 · 실행 검증 통과/)
  releaseList()
  const list = screen.getByRole('region', { name: '작업 목록' })
  await waitFor(() => expect(within(list).getByRole('button', { name: /qwen3/ }).textContent).toContain('완료'))
  expect(mock.posts('/api/v1/jobs')).toHaveLength(0)
})
