import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import App from './App'
import { timing } from './api/client'
import { mockApi } from './test/mockApi'
import { capability, consent, logs, onlineHost, plan, readyRecommendation, succeededJob, succeededResult, workloadAvailability } from './test/fixtures'

beforeEach(() => { timing.pollMs = 1 })
afterEach(() => { cleanup(); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })

function next() { fireEvent.click(screen.getByRole('button', { name: '다음 →' })) }
function select(name: string) { fireEvent.click(screen.getByRole('radio', { name: new RegExp('^' + name) })) }

it('PC 연결부터 진단·추천·설치 계획·동의·작업 결과까지 API로 진행한다', async () => {
  const diagnostic = { diagnostic_id: 'diag_1', host_id: 'host_1', error_code: null }
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } },
    { method: 'POST', path: '/api/v1/hosts/host_1/diagnostics', reply: { status: 202, body: { ...diagnostic, status: 'queued', report_id: null } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/diagnostics/diag_1', reply: { body: { ...diagnostic, status: 'succeeded', report_id: 'report_1' } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/capabilities/report_1', reply: { body: capability } },
    { method: 'GET', path: '/api/v1/hosts/host_1/workload-availability?report_id=report_1', reply: { body: workloadAvailability } },
    { method: 'POST', path: '/api/v1/recommendations', reply: { status: 201, body: readyRecommendation } },
    { method: 'POST', path: '/api/v1/installation-plans/generate', reply: { status: 201, body: plan } },
    { method: 'POST', path: '/api/v1/installation-plans/plan_1/consents', reply: { status: 201, body: consent } },
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: { ...succeededJob, status: 'queued' } } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: { body: succeededJob } },
    { method: 'GET', path: /after_sequence=0$/, reply: { body: logs } },
    { method: 'GET', path: /after_sequence=4$/, reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: succeededResult } },
  ])
  render(<App />)
  expect(screen.getByRole('heading', { name: '이 PC를 연결해 주세요' })).toBeTruthy()
  fireEvent.click(await screen.findByRole('button', { name: '내 맥 사용' }))
  next()

  expect(screen.getByRole('heading', { name: '하드웨어 진단' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '자동 진단 시작' }))
  expect((await screen.findByRole('region', { name: '진단 결과' })).textContent).toContain('Apple M5 Max')
  next()
  select('처음 사용'); next()
  select('모델 대화'); next()
  select('속도'); next()

  expect(screen.getByRole('heading', { name: '입력 정보를 확인해 주세요' })).toBeTruthy()
  expect(screen.getByText('내 맥')).toBeTruthy()
  expect(screen.getByText('2,048 토큰')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '추천 결과 보기 →' }))

  const best = await screen.findByRole('region', { name: '가장 적합한 모델' })
  expect(within(best).getByText('GPU · Metal')).toBeTruthy()
  expect(mock.posts('/api/v1/recommendations')[0].body).toMatchObject({ host_id: 'host_1', report_id: 'report_1', workload: 'inference', priority: 'speed' })
  fireEvent.click(within(best).getByRole('button', { name: '설치 계획 보기' }))

  expect(screen.getByRole('heading', { name: '설치 계획을 확인해 주세요' })).toBeTruthy()
  await screen.findByText('v1')
  expect(mock.posts('/api/v1/installation-plans/generate')).toHaveLength(1)
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(screen.getByRole('button', { name: '동의하고 계속' }))

  expect(await screen.findByRole('heading', { name: '작업 실행' })).toBeTruthy()
  fireEvent.click(screen.getByRole('radio', { name: /^구동 확인/ }))
  fireEvent.click(screen.getByRole('button', { name: '구동 확인' }))
  const result = await screen.findByRole('region', { name: '실행 결과' })
  expect(result.textContent).toContain('143.27')
  expect(result.textContent).toContain('29/29 레이어')
  expect(mock.posts('/api/v1/jobs')[0].body).toMatchObject({ plan_id: 'plan_1', consent_id: 'consent_1', candidate_id: 'cand_metal' })
  for (const call of mock.calls) expect(Object.keys(call.headers).map(key => key.toLowerCase())).not.toContain('authorization')
})

it('추천 화면에서 이전으로 돌아왔다가 다시 와도 같은 입력이면 추천을 다시 요청하지 않는다', async () => {
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } },
    { method: 'POST', path: '/api/v1/hosts/host_1/diagnostics', reply: { status: 202, body: { diagnostic_id: 'diag_1', host_id: 'host_1', status: 'succeeded', report_id: 'report_1' } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/diagnostics/diag_1', reply: { body: { diagnostic_id: 'diag_1', host_id: 'host_1', status: 'succeeded', report_id: 'report_1' } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/capabilities/report_1', reply: { body: capability } },
    { method: 'GET', path: '/api/v1/hosts/host_1/workload-availability?report_id=report_1', reply: { body: workloadAvailability } },
    { method: 'POST', path: '/api/v1/recommendations', reply: { status: 201, body: readyRecommendation } },
  ])
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: '내 맥 사용' }))
  next()
  fireEvent.click(screen.getByRole('button', { name: '자동 진단 시작' }))
  await screen.findByRole('region', { name: '진단 결과' })
  next(); select('처음 사용'); next(); select('모델 대화'); next(); select('품질'); next()
  fireEvent.click(screen.getByRole('button', { name: '추천 결과 보기 →' }))
  await screen.findByRole('region', { name: '가장 적합한 모델' })
  fireEvent.click(screen.getByRole('button', { name: '← 입력 정보 확인' }))
  fireEvent.click(screen.getByRole('button', { name: '추천 결과 보기 →' }))
  await screen.findByRole('region', { name: '가장 적합한 모델' })
  expect(mock.posts('/api/v1/recommendations')).toHaveLength(1)
})

it('단계를 옮기면 제목으로 포커스를 이동하고 진단 전에는 다음 단계를 막는다', async () => {
  mockApi([{ method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } }])
  render(<App />)
  expect(document.activeElement?.textContent).toBe('이 PC를 연결해 주세요')
  fireEvent.click(await screen.findByRole('button', { name: '내 맥 사용' }))
  next()
  expect(document.activeElement?.textContent).toBe('하드웨어 진단')
  expect((screen.getByRole('button', { name: '다음 →' }) as HTMLButtonElement).disabled).toBe(true)
})


it('에이전트 없이 사양 입력 미리보기로 갔다가 PC 연결로 돌아오며, 미리보기에는 계획·동의·실행 경로가 없다', async () => {
  const preview = { ...readyRecommendation, input: { host_id: null, report_id: null, snapshot_id: 'snap_1', workload: 'inference', priority: 'quality', purpose: 'chat', live_search: false, min_context_tokens: 2048 } }
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [] } },
    { method: 'POST', path: '/api/v1/hardware-snapshots', reply: call => ({ status: 201, body: { snapshot_id: 'snap_1', owner_id: 'owner', executable: false, manual: call.body?.manual } }) },
    { method: 'POST', path: '/api/v1/recommendations', reply: { status: 201, body: preview } },
  ])
  render(<App />)
  fireEvent.change(screen.getByLabelText('PC 이름'), { target: { value: '작업용 PC' } })
  fireEvent.click(await screen.findByRole('button', { name: '에이전트 없이 사양 입력으로 미리보기' }))
  expect(screen.getByRole('heading', { name: '사양 입력 미리보기' })).toBeTruthy()
  expect(window.location.search).toBe('?view=preview')
  // The form is open at once; the wizard (and its 다음 →) is out of reach.
  fireEvent.change(screen.getByLabelText('운영체제'), { target: { value: 'linux' } })
  fireEvent.change(screen.getByLabelText('CPU 아키텍처'), { target: { value: 'x86_64' } })
  fireEvent.change(screen.getByLabelText('총 RAM (GiB)'), { target: { value: '16' } })
  expect(screen.queryByRole('button', { name: '다음 →' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '미리보기 추천 보기' }))
  const result = await screen.findByRole('region', { name: '미리보기 추천 결과' })
  expect(mock.posts('/api/v1/hardware-snapshots')[0].body).toEqual({ manual: { os: 'linux', architecture: 'x86_64', ram_total_bytes: 16 * 2 ** 30, gpu_name: null, provenance: 'user_report' } })
  expect(mock.posts('/api/v1/recommendations')[0].body).toMatchObject({ snapshot_id: 'snap_1' })
  expect(mock.posts('/api/v1/recommendations')[0].body).not.toHaveProperty('host_id')
  expect(result.textContent).toContain('미리보기 후보는 설치·실행할 수 없습니다')
  expect(screen.queryByRole('button', { name: /설치 계획|선택|동의|실행|진단|다음/ })).toBeNull()
  expect(mock.calls.filter(c => /installation-plans|consents|\/jobs|diagnostics|install-command/.test(c.path))).toEqual([])

  fireEvent.click(screen.getByRole('button', { name: '← PC 연결로 돌아가기' }))
  expect(screen.getByRole('heading', { name: '이 PC를 연결해 주세요' })).toBeTruthy()
  expect(window.location.search).toBe('')
  expect((screen.getByLabelText('PC 이름') as HTMLInputElement).value).toBe('작업용 PC')
  // The main flow still needs a connected agent before diagnosis, plans, consent or execution.
  expect((screen.getByRole('button', { name: '다음 →' }) as HTMLButtonElement).disabled).toBe(true)
  expect(screen.queryByRole('region', { name: '미리보기 추천 결과' })).toBeNull()
})

it('에이전트가 연결된 PC를 고르면 미리보기 대신 기본 여정을 안내한다', async () => {
  mockApi([{ method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } }])
  render(<App />)
  expect(await screen.findByRole('button', { name: '에이전트 없이 사양 입력으로 미리보기' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '내 맥 사용' }))
  expect(screen.queryByRole('button', { name: '에이전트 없이 사양 입력으로 미리보기' })).toBeNull()
  expect((screen.getByRole('button', { name: '다음 →' }) as HTMLButtonElement).disabled).toBe(false)
})
