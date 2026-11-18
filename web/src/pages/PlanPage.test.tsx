import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import PlanPage from './PlanPage'
import { apiError, mockApi } from '../test/mockApi'
import { consent, cpuCandidate, metalCandidate, mlxCandidate, mlxPlan, plan, readyRecommendation } from '../test/fixtures'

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

it('MLX 계획은 패키지 용량을 그대로 쓰고, 포함된 Python 휠 개수·용량과 모델 구성 파일 합계를 내역으로 보여 준다', async () => {
  mockApi([{ method: 'POST', path: '/api/v1/installation-plans/generate', reply: { status: 201, body: mlxPlan } }])
  renderPlan(vi.fn(), mlxCandidate)
  const section = await screen.findByRole('region', { name: '설치 계획' })
  await within(section).findByText('v1')
  expect(within(section).getByText('GPU · MLX').className).toContain('is-gpu')
  // The package's 56 MiB / 112 MiB already include the 32 MiB of wheels: nothing is added on top.
  for (const text of ['런타임 패키지 · mlx-lm 0.32.2', 'MLX · 장치 gpu', '다운로드 용량56 MiB', 'Python 휠 (포함)3개 · 32 MiB', '설치 후 용량112 MiB',
    '모델 형식MLX · 630 MiB', '모델 구성 파일3개 · 합계 630 MiB', '총 다운로드 용량686 MiB']) {
    expect(section.textContent).toContain(text)
  }
  for (const doubled of ['다운로드 용량88 MiB', '설치 후 용량144 MiB', '총 다운로드 용량718 MiB']) expect(section.textContent).not.toContain(doubled)
})

it('GGUF 계획에는 Python 휠·모델 구성 파일 줄이 없다', async () => {
  mockApi([{ method: 'POST', path: '/api/v1/installation-plans/generate', reply: { status: 201, body: plan } }])
  renderPlan()
  const section = await screen.findByRole('region', { name: '설치 계획' })
  await within(section).findByText('v1')
  expect(section.textContent).not.toContain('Python 휠')
  expect(section.textContent).not.toContain('모델 구성 파일')
  expect(section.textContent).toContain('총 다운로드 용량776 MiB')
  expect(section.textContent).toContain('설치 후 용량30 MiB')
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
