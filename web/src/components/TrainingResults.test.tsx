import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'
import TrainingResults from './TrainingResults'
import type { JobResult, TrainingMetrics } from '../api/types'
import { succeededResult } from '../test/fixtures'

afterEach(cleanup)

const sample: TrainingMetrics = {
  workload: 'lora', iters: 2, lora_rank: 8, num_layers: 8, batch_size: 2, max_seq_length: 256, seconds: 5, seconds_per_iter: 2.5, peak_memory_bytes: 1000, peak_rss_bytes: 2000,
  validation_loss_before: 3, validation_loss_after: 2, keyword_hits_before: 0, keyword_hits_after: 1, eval_items: 2, adapter_bytes: 500, evaluation_scope: 'training_facts_memorization',
  eval_results: [{ prompt: '나침반 상태는?', expected_keywords: ['준비'], before: '모릅니다', after: '준비' }, { prompt: '자유 질문', expected_keywords: [], before: '전 답변', after: '후 답변' }],
}
function renderResult(metrics: TrainingMetrics) {
  const result: JobResult = { ...succeededResult, training_metrics: metrics }
  render(<TrainingResults result={result} />)
  return screen.getByRole('region', { name: '학습 전후 비교' })
}

it('키워드가 없는 검증 질문 평가는 0/N 점수 없이 손실과 전후 답변만 보여 준다', () => {
  const comparison = renderResult({ ...sample, evaluation_scope: 'validation_prompt_responses', keyword_hits_before: 0, keyword_hits_after: 0,
    eval_results: [{ prompt: '첫 질문', expected_keywords: [], before: '전 답변 1', after: '후 답변 1' }, { prompt: '둘째 질문', expected_keywords: [], before: '전 답변 2', after: '후 답변 2' }] })
  expect(comparison.querySelector('.notice')?.textContent).toBe('학습에 쓰지 않은 검증 질문의 응답을 전후로 비교합니다 · 자동 채점 없음')
  for (const text of ['키워드', '적중률', '0/2', '암기']) expect(comparison.textContent).not.toContain(text)
  expect(comparison.textContent).toContain('검증 손실 · 전3')
  expect(comparison.textContent).toContain('검증 손실 · 후2')
  const rows = within(comparison).getAllByRole('row').slice(1).map(row => [...row.children].map(cell => cell.textContent))
  expect(rows).toEqual([
    ['첫 질문자동 채점 없음 · 두 답변을 직접 비교하세요', '전 답변 1', '후 답변 1'],
    ['둘째 질문자동 채점 없음 · 두 답변을 직접 비교하세요', '전 답변 2', '후 답변 2'],
  ])
})

it('키워드 평가는 키워드가 있는 항목만 세고, 키워드 없는 줄에는 자동 채점이 없다고 적는다', () => {
  const comparison = renderResult(sample)
  expect(comparison.querySelector('.notice')?.textContent).toContain('학습 사실 암기 평가')
  expect(comparison.textContent).toContain('키워드 적중률 · 전0/1 (0.0%)')
  expect(comparison.textContent).toContain('키워드 적중률 · 후1/1 (100.0%)')
  const headers = within(comparison).getAllByRole('row').slice(1).map(row => row.children[0].textContent)
  expect(headers).toEqual(['나침반 상태는?준비', '자유 질문자동 채점 없음 · 두 답변을 직접 비교하세요'])
})
