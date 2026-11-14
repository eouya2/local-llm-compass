import { useEffect, useRef, useState } from 'react'
import { api, poll, timing } from '../api/client'
import { formatTime, summarizeReport } from '../api/format'
import type { Diagnostic, HardwareReport } from '../api/types'
import ErrorNotice from '../components/ErrorNotice'

export type Diagnosis = { reportId: string; report: HardwareReport }

type Props = {
  hostId: string
  diagnosis: Diagnosis | null
  onDiagnosed: (diagnosis: Diagnosis) => void
  onBack: () => void
  onNext: () => void
}

type State =
  | { kind: 'idle' }
  | { kind: 'running'; status: Diagnostic['status'] }
  | { kind: 'failed'; diagnostic: Diagnostic }
  | { kind: 'error'; error: unknown }

const statusLabels: Record<Diagnostic['status'], string> = {
  queued: '에이전트가 진단 요청을 받기를 기다리는 중', running: '에이전트가 하드웨어를 확인하는 중',
  succeeded: '완료', failed: '실패', cancelled: '취소됨', timed_out: '시간 초과',
}
const gpuStatus = { complete: '전체 확인', partial: '일부 확인', unknown: '확인되지 않음' }

function Row({ label, value }: { label: string; value: string }) {
  return <div className="info-row"><span>{label}</span><strong className={value === '확인되지 않음' ? 'unknown' : undefined}>{value}</strong></div>
}

export function HardwareSummaryRows({ report }: { report: HardwareReport }) {
  const summary = summarizeReport(report)
  return <>
    <Row label="운영체제" value={summary.system} />
    <Row label="CPU" value={summary.cpu} />
    <Row label="CPU 코어" value={summary.cores} />
    <Row label="RAM" value={`${summary.ram} (사용 가능 ${summary.ramAvailable})`} />
    {summary.gpus.length === 0 && <Row label="GPU" value={summary.gpuStatus === 'complete' ? '감지된 GPU 없음' : '확인되지 않음'} />}
    {summary.gpus.map(gpu => <div key={gpu.id}>
      <Row label={`GPU (${gpu.id})`} value={gpu.name} />
      <Row label="GPU 메모리" value={gpu.memory} />
      <Row label="GPU 드라이버" value={gpu.driver} />
    </div>)}
    <Row label="GPU 확인 상태" value={gpuStatus[summary.gpuStatus]} />
    {summary.storage.length === 0 && <Row label="저장공간" value="확인되지 않음" />}
    {summary.storage.map(volume => <Row key={volume.id} label={volume.label} value={volume.value} />)}
  </>
}

export default function HardwarePage({ hostId, diagnosis, onDiagnosed, onBack, onNext }: Props) {
  const [state, setState] = useState<State>({ kind: 'idle' })
  const controller = useRef<AbortController | null>(null)
  useEffect(() => () => controller.current?.abort(), [])

  async function diagnose() {
    controller.current?.abort()
    const current = new AbortController()
    controller.current = current
    setState({ kind: 'running', status: 'queued' })
    try {
      const started = await api.startDiagnostic(hostId)
      const finished = await poll(() => api.getDiagnostic(hostId, started.diagnostic_id, current.signal),
        value => value.status !== 'queued' && value.status !== 'running', timing.diagnosticTimeoutMs, current.signal,
        value => setState({ kind: 'running', status: value.status }))
      if (finished.status !== 'succeeded' || !finished.report_id) {
        setState({ kind: 'failed', diagnostic: finished })
        return
      }
      const stored = await api.getCapabilityReport(hostId, finished.report_id, current.signal)
      setState({ kind: 'idle' })
      onDiagnosed({ reportId: finished.report_id, report: stored.report })
    } catch (error) {
      if (!current.signal.aborted) setState({ kind: 'error', error })
    }
  }

  const running = state.kind === 'running'
  return <section className="hardware-page">
    <p className="page-description">연결된 에이전트가 이 PC의 CPU·GPU·메모리·저장공간을 직접 확인합니다. 진단 결과는 추천과 설치 계획의 기준이 됩니다.</p>

    <section className="card">
      <h3>자동 진단</h3>
      <p className="description">진단은 몇 초에서 1분 정도 걸립니다. 측정값은 서버에 저장되며 10분 동안 추천에 사용할 수 있습니다.</p>
      <div className="button-group">
        <button type="button" className={diagnosis ? 'cancel-button' : 'confirm-button'} disabled={running} onClick={() => void diagnose()}>
          {running ? '진단 중…' : diagnosis ? '다시 진단' : '자동 진단 시작'}
        </button>
      </div>
      {state.kind === 'running' && <div className="notice" role="status"><strong>하드웨어 정보를 확인하고 있습니다.</strong><p>{statusLabels[state.status]}</p></div>}
      {state.kind === 'failed' && <div className="notice" role="alert">
        <strong>하드웨어 진단에 실패했습니다.</strong>
        <p>진단 상태: {statusLabels[state.diagnostic.status]}{state.diagnostic.error_code ? ` (${state.diagnostic.error_code})` : ''}. 에이전트가 실행 중인지 확인한 뒤 다시 진단해 주세요.</p>
      </div>}
      {state.kind === 'error' && <ErrorNotice error={state.error} title="진단 요청에 실패했습니다." onRetry={() => void diagnose()} />}
    </section>

    {diagnosis && <section className="card" aria-label="진단 결과">
      <h3>진단 결과</h3>
      <p className="description">에이전트가 이 PC에서 관측한 값입니다 · {formatTime(diagnosis.report.created_at)} 측정. 확인되지 않은 항목은 지원 불가를 뜻하지 않습니다.</p>
      <HardwareSummaryRows report={diagnosis.report} />
    </section>}

    <div className="wizard-actions"><button type="button" onClick={onBack}>← 이전</button><button type="button" className="confirm-button" disabled={!diagnosis || running} onClick={onNext}>다음 →</button></div>
  </section>
}
