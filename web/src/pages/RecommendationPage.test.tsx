import { useState } from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import RecommendationPage from './RecommendationPage'
import type { StoredRecommendation } from './RecommendationPage'
import type { Preferences } from '../types/preferences'
import { apiError, mockApi } from '../test/mockApi'
import type { Reply } from '../test/mockApi'
import { cpuCandidate, metalCandidate, needsInformation, noCandidates, observedMetal, readyRecommendation } from '../test/fixtures'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function Harness({ onChoose = () => {}, onRediagnose = () => {} }: { onChoose?: (c: unknown) => void; onRediagnose?: () => void }) {
  const [recommendation, setRecommendation] = useState<StoredRecommendation | null>(null)
  const [preferences, setPreferences] = useState<Preferences>({ experience: 'beginner', workload: 'inference', priority: 'quality' })
  return <RecommendationPage hostId="host_1" reportId="report_1" preferences={preferences} recommendation={recommendation} onRecommendation={setRecommendation}
    onTaskChange={workload => setPreferences({ ...preferences, workload })} onChoose={onChoose} onRediagnose={onRediagnose} onBack={() => {}} />
}
function withReply(reply: Reply | ((workload: unknown) => Reply)) {
  return mockApi([{ method: 'POST', path: '/api/v1/recommendations', reply: call => typeof reply === 'function' ? reply(call.body?.workload) : reply }])
}

it('ready 추천은 GPU(Metal) 후보를 먼저, CPU 후보를 대안으로 보여 주고 고른 후보를 넘긴다', async () => {
  const mock = withReply({ status: 201, body: readyRecommendation })
  const onChoose = vi.fn()
  render(<Harness onChoose={onChoose} />)
  expect(screen.getByRole('status').textContent).toContain('계산하고 있습니다')
  const best = await screen.findByRole('region', { name: '가장 적합한 모델' })
  expect(within(best).getByText('GPU · Metal')).toBeTruthy()
  expect(best.textContent).toContain('qwen3-0-6b')
  expect(best.textContent).toContain('Metal · 장치 gpu-0')
  expect(best.textContent).toContain('llama-cpp-b12110-metal-macos-aarch64')
  expect(best.textContent).toContain('2.0 GiB')
  const alternatives = screen.getByRole('table')
  expect(alternatives.querySelector('.runtime-badge')?.textContent).toBe('CPU')
  expect(mock.posts('/api/v1/recommendations')[0].body).toEqual({ host_id: 'host_1', report_id: 'report_1', workload: 'inference', priority: 'quality', min_context_tokens: 4096 })

  fireEvent.click(within(best).getByRole('button', { name: '설치 계획 보기' }))
  expect(onChoose).toHaveBeenLastCalledWith(metalCandidate)
  fireEvent.click(screen.getByRole('button', { name: '대안 1 설치 계획 보기' }))
  expect(onChoose).toHaveBeenLastCalledWith(cpuCandidate)
})

it('이 PC에서 실측한 후보에는 "이 PC 실측 N tok/s"를, 실측이 없는 후보에는 아무것도 보여 주지 않는다', async () => {
  withReply({ status: 201, body: { ...readyRecommendation, candidates: [observedMetal, { ...cpuCandidate, observed_performance: null }] } })
  render(<Harness />)
  const best = await screen.findByRole('region', { name: '가장 적합한 모델' })
  expect(best.querySelector('.observed-speed')?.textContent).toMatch(/^이 PC 실측 143\.3 tok\/s \(.+ 작업 기준\)$/)
  expect(screen.getByRole('table').querySelector('.observed-speed')).toBeNull()
  cleanup()
  vi.unstubAllGlobals()
  withReply({ status: 201, body: { ...readyRecommendation, candidates: [metalCandidate, { ...cpuCandidate, observed_performance: { ...observedMetal.observed_performance!, generation_tokens_per_second: 21.96 } }] } })
  render(<Harness />)
  const table = await screen.findByRole('table')
  expect(table.textContent).toContain('이 PC 실측 22.0 tok/s')
  expect(screen.getByRole('region', { name: '가장 적합한 모델' }).textContent).not.toContain('이 PC 실측')
})

it('needs_information은 부족한 항목과 다시 진단을 안내한다', async () => {
  withReply({ status: 201, body: needsInformation })
  const onRediagnose = vi.fn()
  render(<Harness onRediagnose={onRediagnose} />)
  expect(await screen.findByRole('heading', { name: '추가 정보 필요' })).toBeTruthy()
  expect(screen.getByText('메모리 예약 정책')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '하드웨어 다시 진단' }))
  expect(onRediagnose).toHaveBeenCalled()
})

it('후보별 순위 근거 누락은 필드 이름 하나로 모아 보여 준다', async () => {
  withReply({ status: 201, body: { ...needsInformation, missing_fields: ['candidates.rec08-a.quality_rank', 'candidates.rec08-b.quality_rank'] } })
  render(<Harness />)
  expect(await screen.findAllByText('후보별 품질 순위 근거')).toHaveLength(1)
})

it('no_candidates는 후보 없음과 조건 변경 안내를 보여 준다', async () => {
  withReply({ status: 201, body: noCandidates })
  render(<Harness />)
  expect(await screen.findByRole('heading', { name: '조건에 맞는 후보 없음' })).toBeTruthy()
  expect(screen.getByText(/모든 하드웨어가 미지원이라는 뜻은 아닙니다/)).toBeTruthy()
  expect(screen.queryByRole('button', { name: '설치 계획 보기' })).toBeNull()
})

it('작업 유형을 바꾸면 그 유형으로 다시 추천을 요청한다', async () => {
  const mock = withReply(workload => ({ status: 201, body: workload === 'lora'
    ? { ...needsInformation, recommendation_id: 'rec_2', input: { ...needsInformation.input, workload: 'lora' }, missing_fields: ['dataset'] }
    : readyRecommendation }))
  render(<Harness />)
  await screen.findByRole('region', { name: '가장 적합한 모델' })
  fireEvent.click(screen.getByRole('button', { name: 'LoRA' }))
  expect(await screen.findByText('학습 데이터셋')).toBeTruthy()
  expect(mock.posts('/api/v1/recommendations').map(call => call.body?.workload)).toEqual(['inference', 'lora'])
})

it('오래된 진단 결과로 409가 나면 다시 진단 버튼을, 다른 오류는 다시 시도를 보여 준다', async () => {
  const mock = withReply(apiError(409, 'CONFLICT', 'Recommendation needs the latest fresh capability report'))
  const onRediagnose = vi.fn()
  render(<Harness onRediagnose={onRediagnose} />)
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('추천을 받지 못했습니다.')
  fireEvent.click(within(alert).getByRole('button', { name: '하드웨어 다시 진단' }))
  expect(onRediagnose).toHaveBeenCalled()
  fireEvent.click(within(alert).getByRole('button', { name: '다시 시도' }))
  await waitFor(() => expect(mock.posts('/api/v1/recommendations')).toHaveLength(2))
})

it('서버 준비 전(503) 오류를 안내한다', async () => {
  withReply(apiError(503, 'UNAVAILABLE', 'Recommendation engine is not available'))
  render(<Harness />)
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('서버가 아직 준비되지 않았습니다')
  expect(within(alert).queryByRole('button', { name: '하드웨어 다시 진단' })).toBeNull()
})
