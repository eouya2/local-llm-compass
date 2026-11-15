// Test-only payloads for the history screen and "같은 설정으로 다시" (shapes of GET /jobs, GET
// /recommendations/{id}, GET /installation-plans/{id} and POST /jobs/{id}/evidence-bundle).
import type { EvidenceBundle, Job, JobResult, Recommendation } from '../api/types'
import { capability, cpuCandidate, metalCandidate, readyRecommendation, report, succeededJob } from './fixtures'

export const failedJob: Job = { ...succeededJob, status: 'failed' }
export const timeoutResult: JobResult = { job_id: 'job_1', status: 'failed', execution_validation: 'FAILED', failure_code: 'RUNNER_TIMEOUT', artifacts: [] }
export const evidenceBundle: EvidenceBundle = { schema_version: 'evidence-bundle-v1', checksum: 'sha256:' + 'e'.repeat(64), manifest: { job: { id: 'job_1' } } }

// The host diagnosed again: a newer report and a new recommendation for the same request.
export const freshCapability = { ...capability, diagnostic_id: 'diag_2', report: { ...report, report_id: 'report_2' } }
export const sameChoiceRecommendation: Recommendation = {
  ...readyRecommendation, recommendation_id: 'rec_2', input: { ...readyRecommendation.input, report_id: 'report_2' },
  candidates: [{ ...metalCandidate, candidate_id: 'cand_metal_2' }, { ...cpuCandidate, candidate_id: 'cand_cpu_2' }],
}
export const cpuOnlyRecommendation: Recommendation = { ...sameChoiceRecommendation, candidates: [{ ...cpuCandidate, candidate_id: 'cand_cpu_2' }] }
