import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import GuidePage from './GuidePage'
import type { Plan } from '../api/types'
import { apiError, mockApi, sequence } from '../test/mockApi'
import { metalCandidate, plan, readyRecommendation, report } from '../test/fixtures'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function renderGuide(onPlan: (plan: Plan) => void, current: Plan | null = null, onNext = () => {}) {
  render(<GuidePage hostId="host_1" recommendation={readyRecommendation} candidate={metalCandidate} report={report} plan={current}
    onPlan={onPlan} onNext={onNext} onRediagnose={() => {}} onBack={() => {}} />)
}

it('후보의 설치 계획을 한 번 만들어 넘기고, 이미 받은 계획이 있으면 다시 만들지 않는다', async () => {
  const mock = mockApi([{ method: 'POST', path: '/api/v1/installation-plans/generate', reply: { status: 201, body: plan } }])
  const onPlan = vi.fn()
  renderGuide(onPlan)
  await vi.waitFor(() => expect(onPlan).toHaveBeenCalledWith(plan))
  expect(mock.posts('/api/v1/installation-plans/generate')[0].body).toEqual({ host_id: 'host_1', recommendation_id: 'rec_1', candidate_id: 'cand_metal' })
  cleanup()

  const onNext = vi.fn()
  renderGuide(onPlan, plan, onNext)
  expect(screen.getByRole('region', { name: '설치되는 것' }).textContent).toContain('총 다운로드')
  fireEvent.click(screen.getByRole('button', { name: '설치 계획 확인 →' }))
  expect(onNext).toHaveBeenCalledOnce()
  expect(mock.posts('/api/v1/installation-plans/generate')).toHaveLength(1)
})

it('계획을 받지 못해도 가이드를 보여 주고 다시 시도할 수 있다', async () => {
  const mock = mockApi([{ method: 'POST', path: '/api/v1/installation-plans/generate',
    reply: sequence(apiError(409, 'CONFLICT', 'Candidate model revision is no longer available'), { status: 201, body: plan }) }])
  const onPlan = vi.fn()
  renderGuide(onPlan)
  expect(await screen.findByText('설치 계획을 불러오지 못해 다운로드 크기 없이 안내합니다.')).toBeTruthy()
  expect(screen.getByRole('region', { name: '오류 해결' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '다시 시도' }))
  await vi.waitFor(() => expect(onPlan).toHaveBeenCalledWith(plan))
  expect(mock.posts('/api/v1/installation-plans/generate')).toHaveLength(2)
})
