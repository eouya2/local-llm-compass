import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import HistoryPage from './HistoryPage'
import type { Rerun } from './HistoryPage'
import { timing } from '../api/client'
import type { Job } from '../api/types'
import { apiError, mockApi } from '../test/mockApi'
import { capability, logs, mlxCandidate, onlineHost, plan, readyRecommendation, succeededJob, succeededResult } from '../test/fixtures'
import { cpuOnlyRecommendation, freshCapability, timeoutResult } from '../test/historyFixtures'

beforeEach(() => { timing.pollMs = 1 })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const detailHandlers = [
  { method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } },
  { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: [succeededJob] } },
  { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: succeededResult } },
  { method: 'GET', path: /\/jobs\/job_1\/logs\?limit=100&after_sequence=0$/, reply: { body: logs } },
  { method: 'GET', path: '/api/v1/recommendations/rec_1', reply: { body: readyRecommendation } },
  { method: 'GET', path: '/api/v1/installation-plans/plan_1', reply: { body: plan } },
  { method: 'GET', path: '/api/v1/hosts/host_1/capabilities/report_1', reply: { body: capability } },
]

async function openJob() {
  fireEvent.click(await screen.findByRole('button', { name: /qwen3-0-6b/ }))
  return screen.findByRole('region', { name: '상태와 결과' })
}

it('작업이 없으면 빈 이력을 안내한다', async () => {
  mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } },
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: [] } },
  ])
  render(<HistoryPage onRerun={() => {}} onBack={() => {}} />)
  expect(await screen.findByText('아직 실행한 작업이 없습니다.')).toBeTruthy()
})

it('100개를 넘는 이력은 after_id로 다음 쪽을 이어 받고, PC 이름과 상태를 보여 준다', async () => {
  const page = Array.from({ length: 100 }, (_, index): Job => ({ ...succeededJob, job_id: `job_${String(index).padStart(3, '0')}` }))
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } },
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: page } },
    { method: 'GET', path: '/api/v1/jobs?limit=100&after_id=job_099', reply: { body: [{ ...succeededJob, job_id: 'job_100', status: 'timed_out' }] } },
  ])
  render(<HistoryPage onRerun={() => {}} onBack={() => {}} />)
  const list = await screen.findByRole('region', { name: '작업 목록' })
  await waitFor(() => expect(within(list).getAllByRole('button')).toHaveLength(101))
  expect(within(list).getAllByRole('button')[100].textContent).toContain('내 맥시간 초과')
  expect(mock.calls.filter(call => call.path.startsWith('/api/v1/jobs'))).toHaveLength(2)
})

it('성공한 작업의 설정·tok/s·오프로드를 보여 주고, 실패 코드가 없으면 가이드를 접어 둔다', async () => {
  mockApi(detailHandlers)
  render(<HistoryPage onRerun={() => {}} onBack={() => {}} />)
  const status = await openJob()
  await within(status).findByText(/에이전트가 남긴 Performance 줄/)
  for (const text of ['완료 · 실행 검증 통과', '143.3 tok/s', '812.4 tok/s', 'MTL0 · 29/29 레이어', 'Metal · MTL0']) expect(status.textContent).toContain(text)
  expect(within(status).queryByRole('note')).toBeNull()
  const settings = screen.getByRole('region', { name: '작업 상세' })
  for (const text of ['qwen3-0-6b', 'llama-cpp-b12110-metal-macos-aarch64', 'Q8_0', '4,096 토큰', '한 번 실행 · 최대 생성 토큰 128', '내 맥']) expect(settings.textContent).toContain(text)
  const guide = screen.getByText('이 설정의 맞춤 가이드').closest('details')
  expect(guide?.open).toBe(false)
})

it('초안 모델을 쓴 작업은 초안 수락률을 보여 준다', async () => {
  const draftLogs = [
    { ...logs[2], message: logs[2].message.replace('speculative=none', 'speculative=draft:qwen3-0-6b/4') },
    { ...logs[3], log_id: 'log_9', sequence: 9, message: 'Draft acceptance: 96/120 drafted tokens accepted (80.0%)' },
  ]
  mockApi(detailHandlers.map(handler => handler.path instanceof RegExp ? { ...handler, reply: { body: draftLogs } } : handler))
  render(<HistoryPage onRerun={() => {}} onBack={() => {}} />)
  const status = await openJob()
  expect(await within(status).findByText('80.0% (96/120 토큰)')).toBeTruthy()
  expect(status.textContent).toContain('초안 모델 qwen3-0-6b · 초안 토큰 4개')
})

it('증적 번들을 내보내지 않는 서버(404)는 그렇게 안내한다', async () => {
  mockApi([...detailHandlers, { method: 'POST', path: '/api/v1/jobs/job_1/evidence-bundle', reply: apiError(404, 'NOT_FOUND', 'Not Found') }])
  render(<HistoryPage onRerun={() => {}} onBack={() => {}} />)
  await openJob()
  fireEvent.click(screen.getByRole('button', { name: '증적 번들 내려받기' }))
  expect(await screen.findByText('이 서버는 증적 번들을 내보내지 않습니다.')).toBeTruthy()
})

it('다시 진단한 결과에 같은 모델·실행 엔진 후보가 없으면 새 추천으로 넘긴다', async () => {
  const diagnostic = { diagnostic_id: 'diag_2', host_id: 'host_1', error_code: null }
  mockApi([
    ...detailHandlers.map(handler => handler.path === '/api/v1/jobs/job_1/result' ? { ...handler, reply: { body: timeoutResult } } : handler),
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: { body: onlineHost } },
    { method: 'POST', path: '/api/v1/hosts/host_1/diagnostics', reply: { status: 202, body: { ...diagnostic, status: 'queued', report_id: null } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/diagnostics/diag_2', reply: { body: { ...diagnostic, status: 'succeeded', report_id: 'report_2' } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/capabilities/report_2', reply: { body: freshCapability } },
    { method: 'POST', path: '/api/v1/recommendations', reply: { status: 201, body: cpuOnlyRecommendation } },
  ])
  const reruns: Rerun[] = []
  render(<HistoryPage onRerun={value => reruns.push(value)} onBack={() => {}} />)
  await openJob()
  expect(screen.getByText('이 설정의 맞춤 가이드').closest('details')?.open).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '다시 진단하고 같은 설정 찾기' }))
  const check = await screen.findByLabelText('다시 실행 점검 결과')
  expect(check.textContent).toContain('지금 진단한 가용 RAM96.0 GiB / 128.0 GiB')
  expect(check.textContent).toContain('같은 모델·실행 엔진·문맥 길이 후보가 추천되지 않습니다')
  fireEvent.click(within(check).getByRole('button', { name: '새 추천 결과 보기' }))
  expect(reruns).toHaveLength(1)
  expect(reruns[0]).toMatchObject({ candidate: null, workload: 'inference', priority: 'quality', diagnosis: { reportId: 'report_2' }, recommendation: { recommendation_id: 'rec_2' } })
})

it('진단이 실패하면 같은 설정 찾기를 멈추고 진단 상태를 보여 준다', async () => {
  const diagnostic = { diagnostic_id: 'diag_2', host_id: 'host_1', error_code: 'DETECTOR_FAILED' }
  const mock = mockApi([
    ...detailHandlers,
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: { body: onlineHost } },
    { method: 'POST', path: '/api/v1/hosts/host_1/diagnostics', reply: { status: 202, body: { ...diagnostic, status: 'queued', report_id: null } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/diagnostics/diag_2', reply: { body: { ...diagnostic, status: 'failed', report_id: null } } },
  ])
  render(<HistoryPage onRerun={() => {}} onBack={() => {}} />)
  await openJob()
  fireEvent.click(screen.getByRole('button', { name: '다시 진단하고 같은 설정 찾기' }))
  expect((await screen.findByText('하드웨어 진단에 실패했습니다.')).parentElement?.textContent).toContain('실패 (DETECTOR_FAILED)')
  expect(mock.posts('/api/v1/recommendations')).toHaveLength(0)
})

it('원래 추천 기록이 없으면 같은 설정으로 다시 실행할 수 없다고 안내하고, 결과가 아직 없으면 그렇게 표시한다', async () => {
  mockApi(detailHandlers.map(handler =>
    handler.path === '/api/v1/recommendations/rec_1' ? { ...handler, reply: apiError(404, 'NOT_FOUND', 'Recommendation not found') }
      : handler.path === '/api/v1/jobs/job_1/result' ? { ...handler, reply: apiError(409, 'CONFLICT', 'Job result is not available') } : handler))
  render(<HistoryPage onRerun={() => {}} onBack={() => {}} />)
  const status = await openJob()
  expect(await within(status).findByText('아직 결과가 없습니다')).toBeTruthy()
  expect(screen.getByText(/원래 추천 기록을 불러오지 못해/)).toBeTruthy()
  expect(screen.queryByRole('button', { name: '다시 진단하고 같은 설정 찾기' })).toBeNull()
})

it('MLX 후보의 이력은 MLX 런타임 배지를 보여 준다', async () => {
  const mlxRecommendation = { ...readyRecommendation, candidates: [{ ...mlxCandidate, candidate_id: 'cand_metal' }] }
  mockApi(detailHandlers.map(handler => handler.path === '/api/v1/recommendations/rec_1' ? { ...handler, reply: { body: mlxRecommendation } } : handler))
  render(<HistoryPage onRerun={() => {}} onBack={() => {}} />)
  await openJob()
  expect((await screen.findAllByText('GPU · MLX', { selector: '.info-row .runtime-badge' })).length).toBeGreaterThan(0)
})
