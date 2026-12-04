// "같은 설정으로 다시": a past job is never replayed as-is. The host is diagnosed again (current
// available memory and environment, README 이력·재현), a new recommendation is computed with the
// original request, and the same model/runtime choice is looked up among its candidates.
import { api } from './client'
import { runDiagnosis } from './diagnosis'
import type { Candidate, Diagnostic, HardwareReport, Recommendation } from './types'
import { MIN_CONTEXT_TOKENS } from '../types/preferences'

export type RerunStage = { kind: 'diagnosing'; status: Diagnostic['status'] } | { kind: 'recommending' }
export type RerunOutcome =
  | { kind: 'diagnosis_failed'; diagnostic: Diagnostic }
  | { kind: 'recommended'; reportId: string; report: HardwareReport; recommendation: Recommendation; candidate: Candidate | null }

/** The same model revision, runtime backend (MLX/Metal/CUDA/Vulkan/CPU) and context length. */
export function sameChoice(original: Candidate, candidate: Candidate) {
  const a = original.configuration
  const b = candidate.configuration
  return a.model_id === b.model_id && a.model_revision === b.model_revision && a.context_length === b.context_length
    && a.workload === b.workload && a.backend === b.backend && a.backend_version === b.backend_version
    && a.quantization === b.quantization && a.schema_version === b.schema_version
    && a.batch_size === b.batch_size && JSON.stringify(a.training ?? null) === JSON.stringify(b.training ?? null)
    && original.runtime.backend === candidate.runtime.backend
    && original.runtime.profile_id === candidate.runtime.profile_id && original.runtime.device_id === candidate.runtime.device_id
    && JSON.stringify(original.speculative ?? null) === JSON.stringify(candidate.speculative ?? null)
}

export async function rerunSameChoice(hostId: string, original: { recommendation: Recommendation; candidate: Candidate },
  signal: AbortSignal, onStage: (stage: RerunStage) => void): Promise<RerunOutcome> {
  onStage({ kind: 'diagnosing', status: 'queued' })
  const diagnosis = await runDiagnosis(hostId, signal, status => onStage({ kind: 'diagnosing', status }))
  if (diagnosis.kind === 'failed') return { kind: 'diagnosis_failed', diagnostic: diagnosis.diagnostic }
  onStage({ kind: 'recommending' })
  const { input } = original.recommendation
  const recommendation = await api.createRecommendation({
    host_id: hostId, report_id: diagnosis.reportId, workload: input.workload, priority: input.priority,
    purpose: input.purpose === 'chat_ko' ? 'chat' : input.purpose ?? 'chat', live_search: input.live_search,
    ...(input.card_repo ? { card_repo: input.card_repo } : {}),
    min_context_tokens: input.min_context_tokens ?? (input.workload === 'inference' ? MIN_CONTEXT_TOKENS : 256),
    ...(input.dataset ? { dataset: input.dataset } : {}),
  }, signal)
  const candidate = recommendation.status === 'ready'
    ? recommendation.candidates.find(item => sameChoice(original.candidate, item)) ?? null : null
  return { kind: 'recommended', reportId: diagnosis.reportId, report: diagnosis.report, recommendation, candidate }
}
