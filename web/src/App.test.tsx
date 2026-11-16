import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import App from './App'
import { timing } from './api/client'
import { mockApi } from './test/mockApi'
import { capability, consent, logs, onlineHost, plan, readyRecommendation, succeededJob, succeededResult } from './test/fixtures'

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
  select('모델 실행'); next()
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
  fireEvent.click(screen.getByRole('button', { name: '작업 실행' }))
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
    { method: 'POST', path: '/api/v1/recommendations', reply: { status: 201, body: readyRecommendation } },
  ])
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: '내 맥 사용' }))
  next()
  fireEvent.click(screen.getByRole('button', { name: '자동 진단 시작' }))
  await screen.findByRole('region', { name: '진단 결과' })
  next(); select('처음 사용'); next(); select('모델 실행'); next(); select('품질'); next()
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

