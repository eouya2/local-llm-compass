import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import App from './App'
import { timing } from './api/client'
import { mockApi } from './test/mockApi'
import { capability, consent, logs, onlineHost, plan, readyRecommendation, succeededJob, succeededResult } from './test/fixtures'
import { evidenceBundle, failedJob, freshCapability, sameChoiceRecommendation, timeoutResult } from './test/historyFixtures'

beforeEach(() => { timing.pollMs = 1 })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function next() { fireEvent.click(screen.getByRole('button', { name: '다음 →' })) }
function select(name: string) { fireEvent.click(screen.getByRole('radio', { name: new RegExp('^' + name) })) }

it('PC 연결부터 진단·추천·맞춤 가이드·설치 계획·동의·작업 결과까지 API로 진행한다', async () => {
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
  expect(screen.getByText('4,096 토큰')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '추천 결과 보기 →' }))

  const best = await screen.findByRole('region', { name: '가장 적합한 모델' })
  expect(within(best).getByText('GPU · Metal')).toBeTruthy()
  expect(mock.posts('/api/v1/recommendations')[0].body).toMatchObject({ host_id: 'host_1', report_id: 'report_1', workload: 'inference', priority: 'speed' })
  fireEvent.click(within(best).getByRole('button', { name: '설치 계획 보기' }))

  expect(screen.getByRole('heading', { name: '맞춤 가이드' })).toBeTruthy()
  const guide = await screen.findByRole('article', { name: '맞춤 가이드' })
  await within(guide).findByText('총 다운로드')
  expect(guide.textContent).toContain('macOS 27.2 aarch64')
  expect(guide.textContent).toContain('llama.cpp Metal — 실기기 검증됨')
  fireEvent.click(screen.getByRole('button', { name: '설치 계획 확인 →' }))

  expect(screen.getByRole('heading', { name: '설치 계획을 확인해 주세요' })).toBeTruthy()
  await screen.findByText('v1')
  // The plan step shows the plan the guide already generated: no second plan version.
  expect(mock.posts('/api/v1/installation-plans/generate')).toHaveLength(1)
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(screen.getByRole('button', { name: '동의하고 계속' }))

  expect(await screen.findByRole('heading', { name: '작업 실행' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '작업 실행' }))
  const result = await screen.findByRole('region', { name: '실행 결과' })
  expect(result.textContent).toContain('143.27')
  expect(result.textContent).toContain('29/29 레이어')
  expect(screen.getByText('이 설정의 맞춤 가이드')).toBeTruthy()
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

it('작업 이력에서 실패 원인·Performance 줄·증적 번들을 보고, 다시 진단한 뒤 같은 설정으로 가이드부터 다시 진행한다', async () => {
  const diagnostic = { diagnostic_id: 'diag_2', host_id: 'host_1', error_code: null }
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } },
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: { body: onlineHost } },
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: [failedJob] } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: timeoutResult } },
    { method: 'GET', path: /^\/api\/v1\/jobs\/job_1\/logs\?limit=100&after_sequence=0$/, reply: { body: logs } },
    { method: 'GET', path: '/api/v1/recommendations/rec_1', reply: { body: readyRecommendation } },
    { method: 'GET', path: '/api/v1/installation-plans/plan_1', reply: { body: plan } },
    { method: 'GET', path: '/api/v1/hosts/host_1/capabilities/report_1', reply: { body: capability } },
    { method: 'POST', path: '/api/v1/jobs/job_1/evidence-bundle', reply: { body: evidenceBundle } },
    { method: 'POST', path: '/api/v1/hosts/host_1/diagnostics', reply: { status: 202, body: { ...diagnostic, status: 'queued', report_id: null } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/diagnostics/diag_2', reply: { body: { ...diagnostic, status: 'succeeded', report_id: 'report_2' } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/capabilities/report_2', reply: { body: freshCapability } },
    { method: 'POST', path: '/api/v1/recommendations', reply: { status: 201, body: sameChoiceRecommendation } },
    { method: 'POST', path: '/api/v1/installation-plans/generate', reply: { status: 201, body: { ...plan, recommendation_id: 'rec_2', candidate_id: 'cand_metal_2' } } },
  ])
  const createObjectURL = vi.fn(() => 'blob:bundle')
  Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() })
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  render(<App />)
  fireEvent.click(screen.getByRole('button', { name: '작업 이력' }))
  expect(screen.getByRole('heading', { name: '작업 이력' })).toBeTruthy()
  fireEvent.click(await screen.findByRole('button', { name: /qwen3-0-6b/ }))

  const status = await screen.findByRole('region', { name: '상태와 결과' })
  await within(status).findByText(/에이전트가 남긴 Performance 줄/)
  expect(status.textContent).toContain('실패 · 실행 검증 실패 · RUNNER_TIMEOUT')
  expect(status.textContent).toContain('generation_tokens_per_second=143.27')
  const help = within(status).getByRole('note', { name: '오류 RUNNER_TIMEOUT 해결' })
  expect(help.textContent).toContain('실행 시간 초과')
  expect(within(help).getByRole('link').getAttribute('href')).toBe('#guide-error-RUNNER_TIMEOUT')
  expect(document.getElementById('guide-error-RUNNER_TIMEOUT')?.getAttribute('aria-current')).toBe('true')

  fireEvent.click(screen.getByRole('button', { name: '증적 번들 내려받기' }))
  expect(await screen.findByText(evidenceBundle.checksum)).toBeTruthy()
  expect(createObjectURL).toHaveBeenCalledOnce()
  expect(click).toHaveBeenCalledOnce()

  fireEvent.click(screen.getByRole('button', { name: '다시 진단하고 같은 설정 찾기' }))
  expect(await screen.findByText(/같은 설정을 지금도 추천합니다/)).toBeTruthy()
  expect(mock.posts('/api/v1/hosts/host_1/diagnostics')).toHaveLength(1)
  expect(mock.posts('/api/v1/recommendations')[0].body).toEqual({ host_id: 'host_1', report_id: 'report_2', workload: 'inference', priority: 'quality', min_context_tokens: 4096 })
  fireEvent.click(screen.getByRole('button', { name: '가이드와 설치 계획으로 →' }))

  expect(await screen.findByRole('heading', { name: '맞춤 가이드' })).toBeTruthy()
  await screen.findByText('총 다운로드')
  expect(mock.posts('/api/v1/installation-plans/generate')[0].body).toEqual({ host_id: 'host_1', recommendation_id: 'rec_2', candidate_id: 'cand_metal_2' })
  click.mockRestore()
})
