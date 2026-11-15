import { useState } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import RecommendationPage from './RecommendationPage'
import type { StoredRecommendation } from './RecommendationPage'
import JobPage from './JobPage'
import type { Candidate, DatasetRecord, Recommendation, TrainingMetrics } from '../api/types'
import { timing } from '../api/client'
import { mockApi } from '../test/mockApi'
import { consent, metalCandidate, plan, queuedJob, readyRecommendation, report, succeededJob, succeededResult } from '../test/fixtures'

beforeEach(() => { timing.pollMs = 1 })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function Recommendations({ workload = 'inference' }: { workload?: 'inference' | 'lora' }) {
  const [stored, setStored] = useState<StoredRecommendation | null>(null)
  return <RecommendationPage hostId="host_1" reportId="report_1" report={report} preferences={{ experience: 'beginner', workload, priority: 'quality', purpose: 'coding' }} recommendation={stored} onRecommendation={setStored} onTaskChange={() => {}} onChoose={() => {}} onCatalogChanged={() => setStored(null)} onRediagnose={() => {}} onBack={() => {}} />
}

it('목적·실시간 검색을 보내고 수치 출처·동일 비교 그룹과 제외 사유를 렌더한다 (모의 API)', async () => {
  const response: Recommendation = { ...readyRecommendation, candidates: [{ ...metalCandidate, source: 'live', metrics: [{ benchmark: 'HumanEval', value: 42, source: 'model_card', url: 'https://huggingface.co/Qwen/Qwen3-0.6B', comparison_group: 'card-test' }], purpose_score: { value: .42, source: 'model_card', comparison_group: 'card-test', benchmarks: ['HumanEval'] } }], live_search: { status: 'unavailable', formats: ['mlx', 'gguf'], fetched_at: null, message: 'HF rate limit; curated evidence retained' }, notices: ['검증된 카탈로그 근거로 비교'], exclusions: [{ repo: 'Qwen/example', reason: 'no_performance_figures' }] }
  const mock = mockApi([{ method: 'POST', path: '/api/v1/recommendations', reply: { body: response, status: 201 } }])
  render(<Recommendations />)
  await screen.findByRole('heading', { name: '추천 준비됨' })
  expect(mock.posts('/api/v1/recommendations')[0].body).toMatchObject({ purpose: 'coding', live_search: true, min_context_tokens: 2048 })
  expect(screen.getByText(/HF rate limit/)).toBeTruthy()
  expect(screen.getByRole('link', { name: '모델 카드 · 저자 자체 보고' }).getAttribute('href')).toBe('https://huggingface.co/Qwen/Qwen3-0.6B')
  expect(screen.getByRole('table').textContent).toContain('card-test')
  fireEvent.click(screen.getByText(/제외된 모델과 사유/))
  expect(screen.getByText(/비교 가능한 성능 수치 없음/)).toBeTruthy()
  fireEvent.click(screen.getByRole('checkbox', { name: /실시간 검색/ }))
  await waitFor(() => expect(mock.posts('/api/v1/recommendations')).toHaveLength(2))
  expect(mock.posts('/api/v1/recommendations')[1].body?.live_search).toBe(false)
})

const dataset: DatasetRecord = { dataset_id: 'compass-ko-sample-v1', revision: 'a'.repeat(40), format: 'jsonl-chat-v1', checksum: `sha256:${'b'.repeat(64)}`, license: 'CC0-1.0', source: 'https://github.com/eouya2/local-llm-compass', split: 'train', active: true }

it('실제 데이터셋 계약을 선택하고 미측정 학습 자원 제외를 표시한다 (모의 API)', async () => {
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/datasets', reply: { body: [dataset] } },
    { method: 'POST', path: '/api/v1/recommendations', reply: { status: 201, body: { ...readyRecommendation, status: 'no_candidates', candidates: [], exclusions: [{ backend: 'cpu', reason: 'training_not_measured', detail: 'CPU runtime training has no measured envelope' }] } } },
  ])
  render(<Recommendations workload="lora" />)
  await screen.findByRole('heading', { name: '조건에 맞는 후보 없음' })
  expect(screen.getByLabelText('데이터셋').textContent).toContain('compass-ko-sample-v1')
  const { active: _, ...metadata } = dataset
  expect(mock.posts('/api/v1/recommendations')[0].body?.dataset).toEqual(metadata)
  expect(screen.getByText(/CPU runtime training has no measured envelope/)).toBeTruthy()
  expect(mock.posts('/api/v1/recommendations')[0].body?.min_context_tokens).toBe(256)
  expect(screen.queryByRole('button', { name: '설치 계획 보기' })).toBeNull()
})

it('8k 미만 대화는 제한을 알리고 실행과 더 긴 문맥 후보 선택을 제공한다 (CLI DOM 렌더)', () => {
  const change = vi.fn()
  const candidate = { ...metalCandidate, configuration: { ...metalCandidate.configuration, context_length: 2048 } }
  render(<JobPage hostId="host_1" recommendation={readyRecommendation} candidate={candidate} plan={plan} consent={consent} onChangeCandidate={change} onRediagnose={() => {}} />)
  fireEvent.click(screen.getByRole('radio', { name: /^대화 모드/ }))
  expect((screen.getByRole('button', { name: '대화 시작' }) as HTMLButtonElement).disabled).toBe(false)
  expect(screen.getByRole('note').textContent).toContain('제한된 대화 문맥으로 실행합니다')
  const replyTokens = screen.getByLabelText('답변당 최대 생성 토큰 (1–512)') as HTMLInputElement
  expect(replyTokens.value).toBe('512')
  expect(replyTokens.max).toBe('512')
  fireEvent.click(screen.getByRole('button', { name: '더 긴 문맥 후보 선택' }))
  expect(change).toHaveBeenCalledOnce()
})

it('8k 대체 알림·1024 기본 답변·출판된 생성 설정 출처를 보인다 (CLI DOM 렌더)', () => {
  const candidate: Candidate = { ...metalCandidate, generation_defaults: { temperature: .6, top_p: .9, source: 'https://huggingface.co/Qwen/Qwen3-0.6B/raw/main/generation_config.json' } }
  render(<JobPage hostId="host_1" recommendation={readyRecommendation} candidate={candidate} plan={plan} consent={consent} onChangeCandidate={() => {}} onRediagnose={() => {}} />)
  fireEvent.click(screen.getByRole('radio', { name: /^대화 모드/ }))
  expect((screen.getByLabelText('답변당 최대 생성 토큰 (1–1024)') as HTMLInputElement).value).toBe('1024')
  expect(screen.getByRole('note').textContent).toContain('8k 대화 문맥 대체 설정')
  expect(screen.getByRole('link', { name: '생성 설정 원문' }).getAttribute('href')).toBe(candidate.generation_defaults?.source)
  expect(screen.getByText(/입력·대화 기록·템플릿에 최대 7,168 토큰/)).toBeTruthy()
})

it('고정 학습 설정·데이터셋으로 작업을 보내고 전후 출력·손실·암기 한계를 표시한다 (모의 API)', async () => {
  const { active: _, ...metadata } = dataset
  const candidate: Candidate = { ...metalCandidate, configuration: { ...metalCandidate.configuration, workload: 'lora', batch_size: 2, training: { dataset_revision: dataset.revision, lora_rank: 8, iters: 2, max_seq_length: 256, num_layers: 8 } } }
  const metrics: TrainingMetrics = { workload: 'lora', iters: 2, lora_rank: 8, num_layers: 8, batch_size: 2, max_seq_length: 256, seconds: 5, seconds_per_iter: 2.5, peak_memory_bytes: 1000, peak_rss_bytes: 2000, validation_loss_before: 3, validation_loss_after: 2, keyword_hits_before: 0, keyword_hits_after: 1, eval_items: 1, adapter_bytes: 500, evaluation_scope: 'training_facts_memorization', eval_results: [{ prompt: '나침반 상태는?', expected_keywords: ['준비'], before: '모릅니다', after: '준비' }] }
  const result = { ...succeededResult, execution_validation: 'NOT_TESTED', training_metrics: metrics, artifacts: [{ artifact_id: 'adapter_1', kind: 'adapter', checksum: `sha256:${'c'.repeat(64)}`, size_bytes: 500, media_type: 'application/octet-stream' }] }
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: { ...queuedJob, configuration: candidate.configuration, dataset: metadata, input: null } } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: { body: { ...succeededJob, input: null } } },
    { method: 'GET', path: /\/logs/, reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: result } },
  ])
  render(<JobPage hostId="host_1" recommendation={{ ...readyRecommendation, input: { ...readyRecommendation.input, dataset: metadata } }} candidate={candidate} plan={plan} consent={consent} onChangeCandidate={() => {}} onRediagnose={() => {}} />)
  expect(screen.getByRole('region', { name: '학습 실행 설정' }).textContent).toContain('LoRA rank')
  expect(screen.queryByLabelText('프롬프트')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '학습 실행' }))
  const comparison = await screen.findByRole('region', { name: '학습 전후 비교' })
  expect(comparison.textContent).toContain('일반 지능·범용 성능 향상을 뜻하지 않습니다')
  expect(within(comparison).getByRole('table').textContent).toContain('모릅니다')
  expect(comparison.textContent).toContain('1/1 (100.0%)')
  expect(comparison.textContent).toContain('검증 손실 · 전3')
  expect(comparison.textContent).toContain(`sha256:${'c'.repeat(64)}`)
  expect(mock.posts('/api/v1/jobs')[0].body).toMatchObject({ configuration: candidate.configuration, dataset: metadata, input: null })
})
