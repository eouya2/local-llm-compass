import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import JobPage from './JobPage'
import HistoryPage from './HistoryPage'
import { timing } from '../api/client'
import type { Job, LogEntry } from '../api/types'
import { mockApi } from '../test/mockApi'
import { capability, chatJob, consent, logs, metalCandidate, onlineHost, plan, readyRecommendation, runningJob, succeededJob, succeededResult, userMessage } from '../test/fixtures'

beforeEach(() => { timing.pollMs = 1; timing.chatPollMs = 1 })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const MIB = 1024 ** 2
function progress(sequence: number, message: string): LogEntry {
  return { log_id: `log_p${sequence}`, sequence, recorded_at: '2026-11-14T10:01:00Z', level: 'info', message: `Progress: ${message}` }
}
const downloading = [{ ...logs[0], message: 'Job accepted' }, progress(2, 'phase=download stage=model done_bytes=1'),
  progress(3, `phase=download stage=model done_bytes=${2113 * MIB} total_bytes=${4410 * MIB}`)]
function jobApi(job: () => Job, entries: () => LogEntry[]) {
  return mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: () => ({ status: 201, body: { ...job(), status: 'queued' } }) },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: () => ({ body: job() }) },
    { method: 'GET', path: /\/jobs\/job_1\/logs\?limit=100&after_sequence=\d+$/, reply: call => ({ body: entries().filter(entry => entry.sequence > Number(call.path.split('=').at(-1))) }) },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: succeededResult } },
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: { body: onlineHost } },
    { method: 'GET', path: /\/chat\/messages/, reply: { body: { messages: [userMessage(1, '안녕하세요')] } } },
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } },
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: () => ({ body: [job()] }) },
    { method: 'GET', path: '/api/v1/recommendations/rec_1', reply: { body: readyRecommendation } },
    { method: 'GET', path: '/api/v1/installation-plans/plan_1', reply: { body: plan } },
    { method: 'GET', path: '/api/v1/hosts/host_1/capabilities/report_1', reply: { body: capability } },
  ])
}
function start(mode: RegExp, button: string) {
  render(<JobPage hostId="host_1" recommendation={readyRecommendation} candidate={metalCandidate} plan={plan} consent={consent} onChangeCandidate={() => {}} onRediagnose={() => {}} />)
  fireEvent.click(screen.getByRole('radio', { name: mode }))
  fireEvent.click(screen.getByRole('button', { name: button }))
}

it('실행 중에는 최신 Progress 줄을 상태 한 줄로 보여 주고 원본 로그 목록에서는 뺀다', async () => {
  let job = runningJob
  let entries = downloading
  jobApi(() => job, () => entries)
  start(/^구동 확인/, '구동 확인')
  const section = await screen.findByRole('region', { name: '진행 상황' })
  await waitFor(() => expect(within(section).getByRole('status').textContent).toBe('실행 중 · 런타임과 모델을 준비하고 추론하고 있습니다모델 받는 중 2,113 / 4,410 MiB (48%)'))
  expect(within(screen.getByRole('list', { name: '작업 로그' })).getAllByRole('listitem').map(item => item.querySelector('.log-message')?.textContent)).toEqual(['Job accepted'])
  entries = [...downloading, progress(4, 'phase=verify stage=model'), progress(5, 'phase=load')]
  await waitFor(() => expect(section.querySelector('.job-progress')?.textContent).toBe('모델을 메모리에 올려 실행하는 중'))

  // The job's own status decides: a finished job shows no progress line.
  job = succeededJob
  await screen.findByRole('region', { name: '실행 결과' })
  expect(within(section).getByRole('status').textContent).toBe('완료')
  expect(section.textContent).not.toContain('Progress:')
})

it('Progress 줄을 보내지 않는 에이전트의 작업은 상태만 보여 준다', async () => {
  jobApi(() => runningJob, () => logs.slice(0, 1))
  start(/^구동 확인/, '구동 확인')
  const section = await screen.findByRole('region', { name: '진행 상황' })
  await within(section).findByRole('list', { name: '작업 로그' })
  expect(within(section).getByRole('status').textContent).toBe('실행 중 · 런타임과 모델을 준비하고 추론하고 있습니다')
  expect(section.querySelector('.job-progress')).toBeNull()
})

it('대화의 대기 문구는 준비 단계의 진행 상황을 보여 주고, 준비가 끝나면 기존 문구로 돌아간다', async () => {
  let entries = downloading
  jobApi(() => ({ ...chatJob, status: 'running' }), () => entries)
  start(/^계속 대화/, '대화 시작')
  const chat = await screen.findByRole('region', { name: '대화' })
  await waitFor(() => expect(chat.querySelector('.chat-waiting')?.textContent).toBe('모델 받는 중 2,113 / 4,410 MiB (48%)…'))
  entries = [...downloading, progress(4, 'phase=ready')]
  await waitFor(() => expect(chat.querySelector('.chat-waiting')?.textContent).toContain('첫 답변을 만들고 있습니다'))
  expect(screen.getByRole('region', { name: '진행 상황' }).querySelector('.job-progress')?.textContent).toBe('모델 준비 완료 · 메시지를 기다리는 중')
})

it('작업 이력의 복구 화면도 실행 중인 작업의 진행 상황을 보여 준다', async () => {
  jobApi(() => ({ ...runningJob, configuration: { ...runningJob.configuration, workload: 'lora' }, input: null }), () => [...downloading, progress(4, 'phase=train iterations=240')])
  render(<HistoryPage selectedJobId="job_1" onRerun={() => {}} onBack={() => {}} />)
  const detail = await screen.findByRole('region', { name: '상태와 결과' })
  await waitFor(() => expect(detail.textContent).toContain('진행학습 중 · 240 스텝 (학습 전후 평가 포함)'))
  expect(detail.textContent).toContain('작업 로그 1줄')
  expect(detail.textContent).not.toContain('Progress:')
})
