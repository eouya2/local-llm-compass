import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'
import { RecommendationResult } from '../pages/RecommendationPage'
import type { Candidate } from '../api/types'
import { cpuCandidate, metalCandidate, readyRecommendation } from '../test/fixtures'

afterEach(cleanup)

const borrowed = { memory: 'estimated', memory_basis: 'borrowed', speed: null, quality: null } as const
function training(candidate: Candidate): Candidate {
  return { ...candidate, evidence: borrowed, configuration: { ...candidate.configuration, workload: 'lora', batch_size: 2,
    training: { dataset_revision: 'a'.repeat(40), lora_rank: 8, iters: 240, max_seq_length: 512, num_layers: 8 } } }
}
function badges(container: HTMLElement) {
  return within(within(container).getByRole('list', { name: '수치 근거' })).getAllByRole('listitem')
}

it('학습 후보의 차용 메모리는 예제 데이터로 잰 값임을 밝힌다', () => {
  render(<RecommendationResult recommendation={{ ...readyRecommendation, candidates: [training(metalCandidate), training(cpuCandidate)] }} />)
  for (const container of [screen.getByRole('region', { name: '가장 적합한 모델' }), screen.getByRole('table')]) {
    const [memory] = badges(container)
    expect(memory.textContent).toBe('메모리 예제 데이터 실측 차용')
    expect(memory.getAttribute('title')).toBe('이 데이터 파일로는 재지 않았고, 같은 모델·학습 설정을 예제 데이터로 잰 값을 사용했습니다.')
    expect(memory.className).toContain('is-estimated')
  }
})

it('추론 후보의 차용 메모리는 다른 장비 실측 차용으로 남고, 학습 후보도 차용이 아니면 그대로다', () => {
  render(<RecommendationResult recommendation={{ ...readyRecommendation, candidates: [{ ...metalCandidate, evidence: borrowed },
    { ...training(cpuCandidate), evidence: { memory: 'estimated', memory_basis: 'extrapolated', speed: 'measured', quality: null } }] }} />)
  const [memory] = badges(screen.getByRole('region', { name: '가장 적합한 모델' }))
  expect(memory.textContent).toBe('메모리 타 장비 실측 차용 추정')
  expect(memory.getAttribute('title')).toBe('이 장비 계열에서 실측하지 않아 다른 장비 계열의 실측값을 사용했습니다.')
  expect(badges(screen.getByRole('table')).map(item => item.textContent)).toEqual(['메모리 외삽 추정', '속도 실측'])
})

it('같은 추천에서 모델 기반 학습 추정치와 실측값을 구별하고 미측정 속도를 표시하지 않는다', () => {
  const fitted = { ...training(metalCandidate), evidence: { ...borrowed, memory_basis: 'fitted' as const } }
  const measured = { ...training(cpuCandidate), evidence: { ...borrowed, memory: 'measured' as const, memory_basis: 'measured' as const } }
  render(<RecommendationResult recommendation={{ ...readyRecommendation, candidates: [fitted, measured] }} />)
  expect(badges(screen.getByRole('region', { name: '가장 적합한 모델' })).map(item => item.textContent)).toEqual(['메모리 모델 기반 추정'])
  expect(badges(screen.getByRole('table')).map(item => item.textContent)).toEqual(['메모리 실측'])
})
