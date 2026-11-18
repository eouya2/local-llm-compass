import { api, poll, timing } from './client'
import type { Diagnostic, HardwareReport } from './types'

export type DiagnosisOutcome =
  | { kind: 'succeeded'; reportId: string; report: HardwareReport }
  | { kind: 'failed'; diagnostic: Diagnostic }

/** Ask the host's agent for a fresh diagnosis, wait for it to end and fetch the stored report. */
export async function runDiagnosis(hostId: string, signal: AbortSignal, onStatus?: (status: Diagnostic['status']) => void): Promise<DiagnosisOutcome> {
  const started = await api.startDiagnostic(hostId)
  const finished = await poll(() => api.getDiagnostic(hostId, started.diagnostic_id, signal),
    value => value.status !== 'queued' && value.status !== 'running', timing.diagnosticTimeoutMs, signal,
    value => onStatus?.(value.status))
  if (finished.status !== 'succeeded' || !finished.report_id) return { kind: 'failed', diagnostic: finished }
  const stored = await api.getCapabilityReport(hostId, finished.report_id, signal)
  return { kind: 'succeeded', reportId: finished.report_id, report: stored.report }
}
