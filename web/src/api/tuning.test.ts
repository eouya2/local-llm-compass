import { afterEach, expect, it } from 'vitest'
import {
  acceptanceProbability, bestDraftTokens, draftTheory, effectiveCost, expectedSpeedup, expectedTokens, isDraftRefusal, median, modelKey, modelStem, parseAcceptance,
  readTuning, rememberedSetting, rememberTuning, stepCosts, tuneLabel, tuningEntries, tuningOutcome, tuningVariants,
} from './tuning'
import type { Measurement, TuningVariant } from './tuning'
import { ApiError } from './client'
import type { Candidate, LogEntry, RuntimeBackend } from './types'
import { metalCandidate } from '../test/fixtures'

afterEach(() => localStorage.clear())

// The same cases as agent/tests/test_tui.py test_tuning_variants_pair_one_model_across_gpu_engines_and_never_guess_other_models.
function engineCandidate(candidateId: string, modelId: string, backend: RuntimeBackend, quantization: string, extra: Partial<Candidate> = {}, context = 4096): Candidate {
  return {
    ...metalCandidate, candidate_id: candidateId, runtime: { backend, device_id: backend === 'cpu' ? 'cpu' : 'gpu-0', profile_id: `profile-${backend}` },
    configuration: { ...metalCandidate.configuration, model_id: modelId, quantization, context_length: context, backend: backend === 'mlx' ? 'mlx' : 'llama.cpp' },
    ...extra,
  }
}

it('한 모델을 GPU 엔진끼리만 짝짓고 다른 모델·비트·문맥은 넣지 않는다', () => {
  const mlx = engineCandidate('mlx', 'qwen3-8b-mlx', 'mlx', '4bit', { speculative: { draft_model_id: 'qwen3-0-6b-mlx', num_draft_tokens: 3 } })
  const metal = engineCandidate('metal', 'qwen3-8b', 'metal', 'Q4_K_M')
  const cpu = engineCandidate('cpu', 'qwen3-8b', 'cpu', 'Q4_K_M')
  const others = [engineCandidate('bits', 'qwen3-8b', 'metal', 'Q8_0'), engineCandidate('context', 'qwen3-8b', 'metal', 'Q4_K_M', {}, 8192),
    engineCandidate('model', 'qwen3-14b', 'metal', 'Q4_K_M')]
  const recommendation = { candidates: [...others, cpu, metal, mlx] }
  expect(tuningVariants(recommendation, mlx).map(v => [v.candidate.candidate_id, v.draft, v.mode, v.draftTokens])).toEqual([
    ['mlx', true, 'default', null], ['mlx', false, 'off', null], ['metal', true, 'probe', null], ['metal', false, 'default', null]])
  expect(tuningVariants(recommendation, cpu).map(v => [v.candidate.candidate_id, v.mode])).toEqual([['cpu', 'probe'], ['cpu', 'default']])
  const info = { name: 'x', parameters: null, active_parameters: null, size_bytes: 1, quantization: null }
  const live = engineCandidate('live', 'hf-x', 'mlx', '4bit', { model_info: { ...info, repo: 'mlx-community/Qwen2.5-0.5B-Instruct-4bit' } })
  const gguf = engineCandidate('gguf', 'hf-y', 'metal', 'Q4_K_M', { model_info: { ...info, repo: 'Qwen/Qwen2.5-0.5B-Instruct-GGUF' } })
  expect(modelStem(live)).toBe('qwen2.5-0.5b-instruct')
  expect(modelStem(gguf)).toBe('qwen2.5-0.5b-instruct')
  expect(tuneLabel(tuningVariants(recommendation, mlx)[0])).toBe('MLX · 초안 qwen3-0-6b-mlx (3토큰)')
  expect(tuneLabel({ ...tuningVariants(recommendation, mlx)[0], draftTokens: 5 })).toBe('MLX · 초안 qwen3-0-6b-mlx (5토큰)')
  expect(tuneLabel(tuningVariants(recommendation, mlx)[2])).toBe('llama.cpp Metal · 초안 시도')
})

it('같은 엔진의 형제 후보는 같은 출처·작은 메모리·식별값 순서로 하나만 고른다', () => {
  const mlx = engineCandidate('mlx', 'qwen3-8b-mlx', 'mlx', '4bit', { source: 'curated' })
  const live = engineCandidate('a_live', 'qwen3-8b', 'metal', 'Q4_K_M', { source: 'live', estimated_memory_bytes: 1 })
  const large = engineCandidate('b_large', 'qwen3-8b', 'metal', 'Q4_0', { source: 'curated', estimated_memory_bytes: 9 })
  const small = engineCandidate('c_small', 'qwen3-8b', 'metal', 'Q4_K_S', { source: 'curated', estimated_memory_bytes: 5 })
  const variants = tuningVariants({ candidates: [live, large, small, mlx] }, mlx)
  expect(variants.map(v => v.candidate.candidate_id)).toEqual(['mlx', 'mlx', 'c_small', 'c_small'])
})

it('논문 식: 표 4의 기대 속도 향상을 재현한다', () => {
  // Leviathan et al. 2023, Table 4 (T5-XXL rows): α, γ, c -> expected speedup.
  expect(expectedSpeedup(0.75, 7, 0.02).toFixed(1)).toBe('3.2')
  expect(expectedSpeedup(0.8, 7, 0.04).toFixed(1)).toBe('3.3')
  expect(expectedSpeedup(0.82, 7, 0.11).toFixed(1)).toBe('2.5')
  expect(expectedTokens(0.5, 1)).toBe(1.5)
  expect(expectedTokens(1, 3)).toBe(4)
  expect(expectedTokens(0, 5)).toBe(1)
})

it('관측 수락률에서 토큰당 수락 확률을 역산한다', () => {
  // r = (S(α, γ) − 1) / γ: for γ = 1 α is r, larger γ needs a larger α for the same r.
  expect(acceptanceProbability(0.37, 1)).toBeCloseTo(0.37, 12)
  expect(acceptanceProbability(1.2, 4)).toBe(1)
  expect(acceptanceProbability(0, 4)).toBe(0)
  const alpha = acceptanceProbability(0.43, 4)
  expect((expectedTokens(alpha, 4) - 1) / 4).toBeCloseTo(0.43, 12)
  expect(alpha).toBeCloseTo(0.6898, 4)
})

it('실측 속도비에서 초안 비용을 역산하고 최적 초안 토큰 수를 고른다', () => {
  // Theorem 3.8 solved for c gives back the c the ratio came from; the floor keeps c positive.
  expect(effectiveCost(0.8, 3, expectedSpeedup(0.8, 3, 0.1))).toBeCloseTo(0.1, 10)
  expect(effectiveCost(0.8, 3, 10)).toBe(0.005)
  expect(bestDraftTokens(0.8, 0.1)).toBe(6)
  // Equal speedups for every γ: the smaller γ wins.
  expect(bestDraftTokens(1, 1)).toBe(1)
  expect(bestDraftTokens(0.99, 0.005)).toBe(8)
  // A fixed cost per step favours more draft tokens per step.
  expect(expectedSpeedup(0.8, 3, 0.1, 0.5)).toBeCloseTo(expectedTokens(0.8, 3) / 1.8, 12)
  expect(bestDraftTokens(0.7, 0.3)).toBe(2)
  expect(bestDraftTokens(0.7, 0.3, 0.5)).toBe(3)

  // Draft theory reads α from r at the measured count.
  const extra = draftTheory(0.6, 3, 1.2)
  expect(extra).toMatchObject({ acceptance: 0.6, gamma: 2, reason: 'extra' })
  expect(extra.alpha).toBeCloseTo(0.7655, 4)
  expect(extra.cost).toBeCloseTo(0.4444, 4)
  expect(extra.predicted).toBeCloseTo(1.2449, 4)
  // γ* equals the measured count, or a different γ* predicted under 3% faster: no extra setting.
  expect(draftTheory(0.8, 3, 1.44)).toMatchObject({ gamma: 3, reason: 'small_gain' })
  const close = draftTheory(0.7, 3, 1.3)
  expect(close).toMatchObject({ gamma: 2, reason: 'small_gain' })
  expect(close.predicted! / 1.3).toBeLessThan(1.03)
  expect(draftTheory(0.3, 4, 0.6)).toMatchObject({ gamma: null, predicted: null, reason: 'acceptance_below_cost' })
})

it('이 Mac 실측(llama.cpp Metal, Qwen3-8B Q4_K_M + Qwen3-0.6B 초안)을 논문 식과 두 측정 재적합으로 해석한다', () => {
  // No draft 92.5 tok/s; 4 draft tokens 88.0 tok/s with 318/740 accepted; 1 draft token 89.4 tok/s.
  const theory = draftTheory(318 / 740, 4, 88 / 92.5)
  expect(theory).toMatchObject({ gamma: 1, reason: 'extra' })
  expect(theory.alpha.toFixed(2)).toBe('0.69')
  expect(theory.cost.toFixed(2)).toBe('0.46')
  expect(theory.predicted!.toFixed(3)).toBe('1.154')
  const fit = stepCosts(theory.alpha, [4, 88 / 92.5], [1, 89.4 / 92.5])!
  expect([fit.fixed.toFixed(2), fit.cost.toFixed(2)]).toEqual(['0.38', '0.37'])
  expect(bestDraftTokens(theory.alpha, fit.cost, fit.fixed)).toBe(2)
  expect(expectedSpeedup(theory.alpha, 2, fit.cost, fit.fixed).toFixed(3)).toBe('1.022')
  // The refit reproduces both measurements.
  expect(expectedSpeedup(theory.alpha, 4, fit.cost, fit.fixed)).toBeCloseTo(88 / 92.5, 12)
  expect(expectedSpeedup(theory.alpha, 1, fit.cost, fit.fixed)).toBeCloseTo(89.4 / 92.5, 12)
  // The rounded agent run (88.04 / 89.44 over 92.45) gives the same fit.
  const agent = stepCosts(theory.alpha, [4, 88.04 / 92.45], [1, 89.44 / 92.45])
  expect([agent.fixed.toFixed(2), agent.cost.toFixed(2)]).toEqual(['0.38', '0.37'])
  // A negative exact fit moves to the boundary: fixed 0 with the least-squares cost, or cost 0 with the mean fixed cost.
  const noFixed = stepCosts(theory.alpha, [4, 0.95], [1, 1.4])
  expect(noFixed.fixed).toBe(0)
  expect(noFixed.cost).toBeCloseTo(0.4503, 4)
  const noCost = stepCosts(theory.alpha, [4, 88 / 92.5], [1, 0.5])
  expect(noCost.cost).toBe(0)
  expect(noCost.fixed).toBeCloseTo(((expectedTokens(theory.alpha, 4) * 92.5 / 88 - 1) + (expectedTokens(theory.alpha, 1) / 0.5 - 1)) / 2, 12)

  const metal = (draft: boolean, speed: number | null, extra: { acceptance?: number; draftTokens?: number; extraTokens?: number } = {}) => measured('metal', draft, draft ? 'probe' : 'default', speed, extra)
  const lines = (extraSpeed: number | null) => tuningOutcome([metal(false, 92.5), metal(true, 88, { acceptance: 318 / 740, draftTokens: 4 }),
    metal(true, extraSpeed, { acceptance: 0.37, extraTokens: 1 })], 'metal').theory
  const head = 'llama.cpp Metal: 토큰당 수락 확률 α≈0.69(초안 4토큰 수락률 43%에서 역산) · 초안 비용 c≈0.46(실측에서 역산) → 논문 식으로 예측한 최적 초안 토큰 수 1'
  expect(lines(89.4)).toEqual([`${head} · 예측 +15%, 실측 -3%`,
    'llama.cpp Metal: 두 측정으로 다시 맞춘 비용 · 단계당 고정 ≈0.38 + 초안 토큰당 ≈0.37 → 예측 최적 초안 토큰 수 2 · 예측 +2%'])
  expect(lines(84)[1]).toBe('llama.cpp Metal: 두 측정으로 다시 맞춘 비용 · 단계당 고정 ≈0.53 + 초안 토큰당 ≈0.33 → 어떤 초안 토큰 수도 초안 없음보다 빠르지 않을 것으로 예측')
  expect(lines(46.25)[1]).toBe('llama.cpp Metal: 두 측정으로 다시 맞춘 비용 · 단계당 고정 ≈2.12 + 초안 토큰당 ≈0.00 → 어떤 초안 토큰 수도 초안 없음보다 빠르지 않을 것으로 예측')
  expect(lines(null)).toEqual([`${head} · 추가 측정 실패`])
  expect(tuningOutcome([metal(false, 92.5), metal(true, 88, { acceptance: 318 / 740, draftTokens: 4 })], 'metal').theory).toEqual([`${head} · 측정을 멈춰 추가 측정 안 함`])
})

it('중앙값과 로그의 초안 수락률을 읽는다', () => {
  expect(median([65, 58, 60])).toBe(60)
  expect(median([1, 4])).toBe(2.5)
  const log = (sequence: number, message: string): LogEntry => ({ log_id: `log_${sequence}`, sequence, recorded_at: '2026-11-14T10:01:00Z', level: 'info', message })
  expect(parseAcceptance([log(1, 'Chat session ended'), log(2, 'Draft acceptance: 52/100 drafted tokens accepted (52.0%)')])).toBe(0.52)
  expect(parseAcceptance([log(1, 'Draft acceptance: 0/0 drafted tokens accepted (0.0%)')])).toBeNull()
  expect(parseAcceptance([log(1, 'Performance: generation_tokens_per_second=10')])).toBeNull()
})

function measured(engine: RuntimeBackend, draft: boolean, mode: TuningVariant['mode'], speed: number | null,
  extra: { acceptance?: number; draftTokens?: number; extraTokens?: number; spread?: [number, number] } = {}): Measurement {
  const variant = { engine, draft, mode, candidate: engineCandidate(engine, 'qwen3-8b', engine, 'Q4_K_M'), draftTokens: extra.extraTokens ?? null }
  return { variant, label: tuneLabel(variant), speed, min: speed === null ? null : extra.spread?.[0] ?? speed, max: speed === null ? null : extra.spread?.[1] ?? speed,
    acceptance: extra.acceptance ?? null, draftTokens: draft ? extra.extraTokens ?? extra.draftTokens ?? 3 : null, jobId: 'job_1', detail: '' }
}

it('결과는 중앙값이 빠른 순서로, 추천 기본·동률·초안 효과·논문 식 분석을 알린다', () => {
  const faster = tuningOutcome([measured('mlx', false, 'default', 50, { spread: [49, 52] }), measured('mlx', true, 'probe', 60, { acceptance: 0.6, spread: [58, 65] }),
    measured('mlx', true, 'probe', 80, { acceptance: 0.7, extraTokens: 2 }), measured('metal', true, 'probe', 72, { acceptance: 0.8 }),
    measured('metal', false, 'default', 50), measured('cuda', true, 'probe', null)], 'mlx')
  expect(faster.rows).toEqual([
    { label: 'MLX · 초안 시도', speed: '80.0 tok/s', spread: '80.0–80.0', acceptance: '70%', note: '가장 빠름' },
    { label: 'llama.cpp Metal · 초안 시도', speed: '72.0 tok/s', spread: '72.0–72.0', acceptance: '80%', note: '-10%' },
    { label: 'MLX · 초안 시도', speed: '60.0 tok/s', spread: '58.0–65.0', acceptance: '60%', note: '-25%' },
    { label: 'MLX · 초안 없음 (추천 기본)', speed: '50.0 tok/s', spread: '49.0–52.0', acceptance: null, note: '-38%' },
    { label: 'llama.cpp Metal · 초안 없음', speed: '50.0 tok/s', spread: '50.0–50.0', acceptance: null, note: '-38%' },
    { label: 'llama.cpp CUDA · 초안 시도', speed: null, spread: null, acceptance: null, note: '측정 실패' },
  ])
  expect(faster.verdict).toEqual(['추천 기본 설정보다 60% 빠른 설정을 찾았습니다: MLX · 초안 시도', '초안 모델을 붙였을 때의 속도 변화 · MLX +20% · llama.cpp Metal +44%'])
  // MLX: 1.6× at 2 tokens after 1.2× at 3 tokens needs a negative fixed cost; the fit keeps it at 0.
  expect(faster.theory).toEqual([
    'MLX: 토큰당 수락 확률 α≈0.77(초안 3토큰 수락률 60%에서 역산) · 초안 비용 c≈0.44(실측에서 역산) → 논문 식으로 예측한 최적 초안 토큰 수 2 · 예측 +24%, 실측 +60%',
    'MLX: 두 측정으로 다시 맞춘 비용 · 단계당 고정 ≈0.00 + 초안 토큰당 ≈0.38 → 예측 최적 초안 토큰 수 2 · 예측 +34%',
    'llama.cpp Metal: 토큰당 수락 확률 α≈0.89(초안 3토큰 수락률 80%에서 역산) · 초안 비용 c≈0.45(실측에서 역산) → 논문 식으로 예측한 최적 초안 토큰 수 3 · 지금 값과 예측 차이가 3% 미만이라 추가 측정 생략',
  ])
  expect(faster.best?.variant.draftTokens).toBe(2)

  const tie = tuningOutcome([measured('mlx', false, 'default', 1234.5), measured('mlx', true, 'probe', 1200)], 'mlx')
  expect(tie.rows[0]).toEqual({ label: 'MLX · 초안 없음 (추천 기본)', speed: '1,234.5 tok/s', spread: '1,234.5–1,234.5', acceptance: null, note: '가장 빠름' })
  expect(tie.verdict).toEqual(['추천 기본 설정이 이 PC에서도 가장 빠릅니다.', '1·2위 차이가 5% 이내라 우열을 단정하기 어렵습니다.', '초안 모델을 붙였을 때의 속도 변화 · MLX -3%'])
  expect(tie.theory).toEqual([])
  const slow = tuningOutcome([measured('mlx', false, 'default', 50), measured('mlx', true, 'probe', 30, { acceptance: 0.3, draftTokens: 4 })], 'mlx')
  expect(slow.theory).toEqual(['MLX: 토큰당 수락 확률 α≈0.57(초안 4토큰 수락률 30%에서 역산) ≤ 초안 비용 c≈0.67(실측에서 역산) → 논문 식으로는 초안 토큰 수를 바꿔도 이득이 없어 추가 측정 생략'])

  // The chosen engine's default run failed: there is no recommended default to compare with.
  const other = tuningOutcome([measured('mlx', false, 'default', null), measured('metal', false, 'default', 40)], 'mlx')
  expect(other.verdict).toEqual(['이 PC에서 가장 빠른 설정은 llama.cpp Metal · 초안 없음입니다.'])
  expect(tuningOutcome([measured('mlx', false, 'default', null)], 'mlx')).toEqual({ best: null, rows: [{ label: 'MLX · 초안 없음', speed: null, spread: null, acceptance: null, note: '측정 실패' }], verdict: [], theory: [] })
})

it('엔진마다 가장 빠른 설정을 호스트·모델·용도별로 기억하고, 읽을 수 없는 값과 다른 용도는 쓰지 않는다', () => {
  const results = [measured('mlx', true, 'probe', 60.04, { acceptance: 0.6, spread: [58.04, 65.06] }), measured('mlx', false, 'default', 50),
    measured('metal', true, 'probe', 72.26, { acceptance: 0.8 }), measured('metal', false, 'default', 75), measured('cuda', false, 'default', 90)]
  const entries = tuningEntries(results, 'coding', '2026-11-27T10:00:00.000Z')
  // CUDA had no draft setting: nothing to remember for it.
  expect(entries.map(item => [item.candidate.candidate_id, item.entry])).toEqual([
    ['metal', { draft: false, draft_tokens: null, label: 'llama.cpp Metal · 초안 없음', speed: 75, spread: [75, 75], acceptance: null, context: 4096,
      purpose: 'coding', measured_at: '2026-11-27T10:00:00.000Z', faster: { label: 'llama.cpp CUDA · 초안 없음', speed: 90 } }],
    ['mlx', { draft: true, draft_tokens: 3, label: 'MLX · 초안 시도', speed: 60, spread: [58, 65.1], acceptance: 0.6, context: 4096,
      purpose: 'coding', measured_at: '2026-11-27T10:00:00.000Z', faster: { label: 'llama.cpp CUDA · 초안 없음', speed: 90 } }],
  ])

  rememberTuning('host_1', results, 'coding', '2026-11-27T10:00:00.000Z')
  const mlx = results[0].variant.candidate
  expect(readTuning('host_1', mlx, 'coding')).toEqual(entries[1].entry)
  expect(readTuning('host_1', mlx, 'chat')).toBeNull()
  expect(readTuning('host_2', mlx, 'coding')).toBeNull()
  expect(localStorage.getItem(`llm-compass.tuning-v2|host_1|${modelKey(mlx)}|coding`)).not.toBeNull()
  expect(modelKey(mlx)).toBe(`qwen3-8b|${mlx.configuration.model_revision}|Q4_K_M|profile-mlx`)

  for (const broken of ['{', '"x"', JSON.stringify({ ...entries[1].entry, draft_tokens: 9 }), JSON.stringify({ ...entries[1].entry, speed: 'fast' }),
    JSON.stringify({ ...entries[1].entry, purpose: 'chat' })]) {
    localStorage.setItem(`llm-compass.tuning-v2|host_1|${modelKey(mlx)}|coding`, broken)
    expect(readTuning('host_1', mlx, 'coding')).toBeNull()
  }

  const granted = { ...mlx, speculative: { draft_model_id: 'qwen3-0-6b-mlx', num_draft_tokens: 3 } }
  const draft = { ...entries[1].entry, draft_tokens: 2 }
  expect(rememberedSetting(granted, draft)).toEqual({ speculative: 'default', draftTokens: 2, purpose: 'coding' })
  expect(rememberedSetting(mlx, draft)).toEqual({ speculative: 'probe', draftTokens: 2, purpose: 'coding' })
  expect(rememberedSetting(granted, entries[0].entry)).toEqual({ speculative: 'off', draftTokens: null, purpose: 'coding' })
  expect(rememberedSetting(mlx, entries[0].entry)).toEqual({ speculative: 'default', draftTokens: null, purpose: 'coding' })

  expect(isDraftRefusal(new ApiError(409, 'CONFLICT', 'Draft token count needs a draft model'))).toBe(true)
  expect(isDraftRefusal(new ApiError(409, 'CONFLICT', 'Plan needs the latest fresh capability report'))).toBe(false)
})
