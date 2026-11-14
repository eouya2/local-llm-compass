import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import PlanPage from './PlanPage'
import { apiError, mockApi } from '../test/mockApi'
import { consent, cpuCandidate, metalCandidate, plan, readyRecommendation } from '../test/fixtures'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function renderPlan(onConsented = vi.fn(), candidate = metalCandidate) {
  render(<PlanPage hostId="host_1" recommendation={readyRecommendation} candidate={candidate} onConsented={onConsented} onRediagnose={() => {}} onBack={() => {}} />)
  return onConsented
}

it('서버 설치 계획의 런타임 백엔드·다운로드 용량을 보여 주고, 동의 후 version·digest로 동의를 기록한다', async () => {
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/installation-plans/generate', reply: { status: 201, body: plan } },
    { method: 'POST', path: '/api/v1/installation-plans/plan_1/consents', reply: { status: 201, body: consent } },
  ])
  const onConsented = renderPlan()
  const section = await screen.findByRole('region', { name: '설치 계획' })
  await within(section).findByText('v1')
  for (const text of ['런타임 패키지 · llama.cpp b12110', '9 MiB', 'Metal · 장치 gpu-0', '모델 파일 · qwen3-0-6b', '767 MiB', 'GGUF', 'apache-2.0', plan.digest]) {
    expect(section.textContent).toContain(text)
  }
  expect(mock.posts('/api/v1/installation-plans/generate')[0].body).toEqual({ host_id: 'host_1', recommendation_id: 'rec_1', candidate_id: 'cand_metal' })

  const submit = screen.getByRole('button', { name: '동의하고 계속' }) as HTMLButtonElement
  expect(submit.disabled).toBe(true)
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(submit)
  await waitFor(() => expect(onConsented).toHaveBeenCalledWith(plan, consent))
  expect(mock.posts('/api/v1/installation-plans/plan_1/consents')[0].body).toEqual({ plan_version: 1, plan_digest: plan.digest })
})

it('CPU 후보는 CPU 배지로 표시한다', async () => {
  mockApi([{ method: 'POST', path: '/api/v1/installation-plans/generate', reply: { status: 201, body: { ...plan, candidate_id: 'cand_cpu' } } }])
  renderPlan(vi.fn(), cpuCandidate)
  expect(await screen.findByText('v1')).toBeTruthy()
  expect(screen.getAllByText('CPU').length).toBeGreaterThan(0)
})

it('계획 생성 실패를 보여 주고 동의를 막는다', async () => {
  mockApi([{ method: 'POST', path: '/api/v1/installation-plans/generate', reply: apiError(409, 'CONFLICT', 'Plan needs the latest fresh capability report') }])
  renderPlan()
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('설치 계획을 만들지 못했습니다.')
  expect(within(alert).getByRole('button', { name: '하드웨어 다시 진단' })).toBeTruthy()
  expect((screen.getByRole('checkbox') as HTMLInputElement).disabled).toBe(true)
})

it('동의 기록 실패를 보여 준다', async () => {
  mockApi([
    { method: 'POST', path: '/api/v1/installation-plans/generate', reply: { status: 201, body: plan } },
    { method: 'POST', path: '/api/v1/installation-plans/plan_1/consents', reply: apiError(409, 'CONFLICT', 'Plan version or digest is stale') },
  ])
  const onConsented = renderPlan()
  await screen.findByText('v1')
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(screen.getByRole('button', { name: '동의하고 계속' }))
  expect((await screen.findByRole('alert')).textContent).toContain('Plan version or digest is stale')
  expect(onConsented).not.toHaveBeenCalled()
})
