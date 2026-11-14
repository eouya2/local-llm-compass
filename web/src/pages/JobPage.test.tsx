import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import JobPage from './JobPage'
import { timing } from '../api/client'
import { apiError, mockApi, sequence } from '../test/mockApi'
import { consent, cpuCandidate, failedResult, logs, metalCandidate, mlxCandidate, mlxLogs, mlxPlan, plan, queuedJob, readyRecommendation, runningJob, succeededJob, succeededResult } from '../test/fixtures'

beforeEach(() => { timing.pollMs = 1 })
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
