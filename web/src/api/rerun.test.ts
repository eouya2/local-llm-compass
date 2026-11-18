import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { rerunSameChoice, sameChoice } from './rerun'
import { timing } from './client'
import type { Candidate, Dataset, Recommendation } from './types'
import { capability, metalCandidate, readyRecommendation } from '../test/fixtures'
import { mockApi } from '../test/mockApi'

beforeEach(() => { timing.pollMs = 1 })
afterEach(() => { vi.unstubAllGlobals() })

it('diagnoses again, preserves training data and normalizes only the new request from retired chat_ko', async () => {
  const dataset: Dataset = { dataset_id: 'fixed', revision: 'r1', format: 'jsonl-text-v1', checksum: 'sha256:' + 'a'.repeat(64), license: 'cc0-1.0', source: 'https://example.com/data.jsonl', split: 'train' }
  const candidate: Candidate = { ...metalCandidate, configuration: { ...metalCandidate.configuration, backend: 'mlx', workload: 'lora', training: { dataset_revision: 'r1', lora_rank: 8, iters: 20, max_seq_length: 256, num_layers: 8 } } }
  const original: Recommendation = { ...readyRecommendation, input: { ...readyRecommendation.input, workload: 'lora', purpose: 'chat_ko', live_search: false, dataset, min_context_tokens: 256 }, candidates: [candidate] }
  const fresh = { ...original, recommendation_id: 'rec_new', input: { ...original.input, purpose: 'chat' as const, report_id: 'report_new' } }
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/hosts/host_1/diagnostics', reply: { body: { diagnostic_id: 'diag_new', host_id: 'host_1', status: 'queued', report_id: null } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/diagnostics/diag_new', reply: { body: { diagnostic_id: 'diag_new', host_id: 'host_1', status: 'succeeded', report_id: 'report_new' } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/capabilities/report_new', reply: { body: { ...capability, report: { ...capability.report, report_id: 'report_new' } } } },
    { method: 'POST', path: '/api/v1/recommendations', reply: { body: fresh } },
  ])
  const outcome = await rerunSameChoice('host_1', { recommendation: original, candidate }, new AbortController().signal, () => {})
  expect(outcome).toMatchObject({ kind: 'recommended', reportId: 'report_new', recommendation: { recommendation_id: 'rec_new' }, candidate })
  expect(mock.posts('/api/v1/recommendations')[0].body).toEqual({ ...original.input, purpose: 'chat', report_id: 'report_new' })
  expect(original.input.purpose).toBe('chat_ko')
  expect(mock.posts('/api/v1/jobs')).toHaveLength(0)
  expect(mock.posts(/installation-plans/)).toHaveLength(0)
})

it('does not recommend or create a job after failed fresh diagnosis', async () => {
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/hosts/host_1/diagnostics', reply: { body: { diagnostic_id: 'diag_new', host_id: 'host_1', status: 'queued', report_id: null } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/diagnostics/diag_new', reply: { body: { diagnostic_id: 'diag_new', host_id: 'host_1', status: 'failed', report_id: null } } },
  ])
  const outcome = await rerunSameChoice('host_1', { recommendation: readyRecommendation, candidate: metalCandidate }, new AbortController().signal, () => {})
  expect(outcome.kind).toBe('diagnosis_failed')
  expect(mock.posts('/api/v1/recommendations')).toHaveLength(0)
  expect(mock.posts('/api/v1/jobs')).toHaveLength(0)
})

it('does not label changed workload, quantization or training recipe as the same choice', () => {
  expect(sameChoice(metalCandidate, { ...metalCandidate, configuration: { ...metalCandidate.configuration, quantization: 'Q4_K_M' } })).toBe(false)
  expect(sameChoice(metalCandidate, { ...metalCandidate, configuration: { ...metalCandidate.configuration, workload: 'lora' } })).toBe(false)
  const training = { dataset_revision: 'r1', lora_rank: 8, iters: 20, max_seq_length: 256, num_layers: 8 }
  const original: Candidate = { ...metalCandidate, configuration: { ...metalCandidate.configuration, workload: 'lora', training } }
  expect(sameChoice(original, { ...original, configuration: { ...original.configuration, training: { ...training, iters: 30 } } })).toBe(false)
  expect(sameChoice(original, { ...original, configuration: { ...original.configuration, backend_version: 'new-fixed-version' } })).toBe(false)
  expect(sameChoice(original, { ...original, runtime: { ...original.runtime, profile_id: 'different-runtime' } })).toBe(false)
  expect(sameChoice(original, { ...original, runtime: { ...original.runtime, device_id: 'different-device' } })).toBe(false)
  expect(sameChoice(original, { ...original, speculative: { draft_model_id: 'other', num_draft_tokens: 2 } })).toBe(false)
})
