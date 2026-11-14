import { useEffect, useRef, useState } from 'react'
import { api, fetchLogsAfter, poll, timing } from '../api/client'
import { needsFreshReport } from '../api/errors'
import { backendLabels, deviceLabel, formatBytes, formatTime, parseOffload, parseOutputPreview, parsePeakMemory, parsePerformance } from '../api/format'
import type { Candidate, Consent, Job, JobResult, JobStatus, LogEntry, Plan, Recommendation } from '../api/types'
import ErrorNotice from '../components/ErrorNotice'
import RuntimeBadge from '../components/RuntimeBadge'

type Props = {
  hostId: string
  recommendation: Recommendation
  candidate: Candidate
  plan: Plan
  consent: Consent
  onChangeCandidate: () => void
  onRediagnose: () => void
}

const TERMINAL: JobStatus[] = ['succeeded', 'failed', 'cancelled', 'timed_out']
const statusLabels: Record<JobStatus, string> = {
  queued: '대기 중 · 에이전트가 작업을 가져가기를 기다리고 있습니다',
  running: '실행 중 · 런타임과 모델을 준비하고 추론하고 있습니다',
  succeeded: '완료', failed: '실패', cancelled: '취소됨', timed_out: '시간 초과',
}
const validation = { PASSED: '실행 검증 통과', FAILED: '실행 검증 실패', NOT_TESTED: '실행 미검증' }
const levels = { info: '정보', warning: '경고', error: '오류' }
const DEFAULT_PROMPT = 'GPU가 언어 모델의 속도를 높이는 이유를 두 문장으로 설명해 주세요.'

function Metric({ label, value, unit }: { label: string; value: string | undefined; unit?: string }) {
  const known = value !== undefined && value !== 'unknown'
  return <div className="job-metric"><span>{label}</span><strong>{known ? value : '확인되지 않음'}{known && unit ? <small> {unit}</small> : null}</strong></div>
}

export default function JobPage({ hostId, recommendation, candidate, plan, consent, onChangeCandidate, onRediagnose }: Props) {
  const [prompt, setPrompt] = useState(DEFAULT_PROMPT)
  const [maxTokens, setMaxTokens] = useState('128')
  const [job, setJob] = useState<Job | null>(null)
  const [logs, setLogs] = useState<LogEntry[]>([])
  const [result, setResult] = useState<JobResult | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [submitting, setSubmitting] = useState(false)
  const [cancelError, setCancelError] = useState<unknown>(null)
  const controller = useRef<AbortController | null>(null)
  useEffect(() => () => controller.current?.abort(), [])

  const tokens = Number(maxTokens)
  const validInput = prompt.trim().length > 0 && prompt.length <= 4096 && Number.isInteger(tokens) && tokens >= 1 && tokens <= 1024
  const active = submitting || (job !== null && !TERMINAL.includes(job.status))

  async function run() {
    if (!validInput || active) return
    controller.current?.abort()
    const current = new AbortController()
    controller.current = current
    const { signal } = current
    setSubmitting(true)
    setError(null)
    setCancelError(null)
    setJob(null)
    setLogs([])
    setResult(null)
    let collected: LogEntry[] = []
    let after = 0
    async function moreLogs(jobId: string) {
      const fresh = await fetchLogsAfter(jobId, after, signal)
      if (fresh.length === 0) return
      after = fresh[fresh.length - 1].sequence
      collected = [...collected, ...fresh]
      setLogs(collected)
    }
    try {
      const created = await api.createJob({
        host_id: hostId, recommendation_id: recommendation.recommendation_id, candidate_id: candidate.candidate_id,
        plan_id: plan.plan_id, consent_id: consent.consent_id, configuration: candidate.configuration, dataset: null,
        input: { prompt, max_tokens: tokens },
      })
      setJob(created)
      setSubmitting(false)
      await poll(async () => {
        const value = await api.getJob(created.job_id, signal)
        await moreLogs(created.job_id)
        return value
      }, value => TERMINAL.includes(value.status), timing.jobTimeoutMs, signal, setJob)
      await moreLogs(created.job_id)
      setResult(await api.getJobResult(created.job_id, signal))
    } catch (failure) {
      if (!signal.aborted) setError(failure)
    } finally {
      if (!signal.aborted) setSubmitting(false)
    }
  }

  async function cancel() {
    if (!job) return
    setCancelError(null)
    try { await api.cancelJob(job.job_id) } catch (failure) { setCancelError(failure) }
  }

  const performance = parsePerformance(logs)
  const offload = parseOffload(logs)
  const preview = parseOutputPreview(logs)
  const peakMemory = parsePeakMemory(logs)
  // "speculative=draft:<draft_model_id>/<num_draft_tokens>" (MLX with a draft model); "none" otherwise.
  const draft = /^draft:(.+)\/(\d+)$/.exec(performance?.speculative ?? '')
  const gpu = candidate.runtime.backend !== 'cpu'
  // mlx_lm runs the whole model on the Apple GPU over unified memory: there are no layers to offload.
  const mlx = candidate.runtime.backend === 'mlx'
  const fullOffload = offload !== null && offload.offloaded === offload.total && /^\d+$/.test(offload.offloaded)
  return <section className="job-page">
    <p className="page-description">동의한 설치 계획으로 이 PC에서 추론 작업을 실행합니다. 처음 실행할 때는 런타임과 모델을 내려받느라 시간이 더 걸립니다.</p>

    <section className="card">
      <h3>1. 실행 입력</h3>
      <div className="info-row"><span>실행 대상</span><strong>{candidate.configuration.model_id} · <RuntimeBadge runtime={candidate.runtime} /> {deviceLabel(candidate.runtime)}</strong></div>
      <div className="info-row"><span>동의</span><strong>{consent.status === 'active' ? '유효' : consent.status} · {formatTime(consent.expires_at)}까지</strong></div>
      <div className="form-field">
        <label htmlFor="job-prompt">프롬프트</label>
        <textarea id="job-prompt" rows={3} maxLength={4096} value={prompt} disabled={active} onChange={event => setPrompt(event.target.value)} />
      </div>
      <div className="form-field">
        <label htmlFor="job-max-tokens">최대 생성 토큰 (1–1024)</label>
        <input id="job-max-tokens" type="number" min={1} max={1024} step={1} value={maxTokens} disabled={active} aria-invalid={!validInput} onChange={event => setMaxTokens(event.target.value)} />
      </div>
      <div className="button-group">
        {active && job && <button type="button" className="cancel-button" disabled={job.cancel_requested} onClick={() => void cancel()}>{job.cancel_requested ? '취소 요청됨' : '작업 취소'}</button>}
        <button type="button" className="confirm-button" disabled={!validInput || active} onClick={() => void run()}>{submitting ? '작업 생성 중…' : result ? '다시 실행' : '작업 실행'}</button>
      </div>
      {error !== null && <ErrorNotice error={error} title={job ? '작업 상태를 확인하지 못했습니다.' : '작업을 시작하지 못했습니다.'} onRetry={job ? undefined : () => void run()}>
        {needsFreshReport(error) && <button type="button" className="confirm-button" onClick={onRediagnose}>하드웨어 다시 진단</button>}
        {!job && <button type="button" className="cancel-button" onClick={onChangeCandidate}>다른 후보 선택</button>}
      </ErrorNotice>}
      {cancelError !== null && <ErrorNotice error={cancelError} title="작업을 취소하지 못했습니다." />}
    </section>

    {job && <section className="card" aria-label="진행 상황">
      <h3>2. 진행 상황</h3>
      <div className="notice" role="status"><strong>{statusLabels[job.status]}</strong>{job.cancel_requested && !TERMINAL.includes(job.status) && <p>취소를 요청했습니다. 에이전트가 중지를 확인하면 종료됩니다.</p>}</div>
      <div className="info-row"><span>작업 식별값</span><strong>{job.job_id}</strong></div>
      <h4 className="section-heading">작업 로그</h4>
      {logs.length === 0 ? <p className="field-help">아직 로그가 없습니다.</p> : <ol className="job-logs" aria-label="작업 로그">{logs.map(entry => <li key={entry.log_id} className={`log-${entry.level}`}>
        <span className="log-meta">{levels[entry.level]} · {formatTime(entry.recorded_at)}</span>
        <span className="log-message">{entry.message.startsWith('Output preview') ? entry.message.split('\n')[0] : entry.message}</span>
      </li>)}</ol>}
    </section>}

    {result && <section className="card" aria-label="실행 결과">
      <h3>3. 실행 결과</h3>
      <div className="info-row"><span>결과</span><strong className={result.status === 'succeeded' ? 'connection-online' : 'unknown'}>{statusLabels[result.status]} · {validation[result.execution_validation]}{result.failure_code ? ` · ${result.failure_code}` : ''}</strong></div>
      <div className="job-metrics" aria-label="성능">
        <Metric label="생성 속도" value={performance?.generation_tokens_per_second} unit="tok/s" />
        <Metric label="프롬프트 처리 속도" value={performance?.prompt_tokens_per_second} unit="tok/s" />
        <Metric label="생성 토큰" value={performance?.generated_tokens} unit="개" />
        <Metric label="모델 로드" value={performance?.load_ms} unit="ms" />
      </div>
      {performance && <div className="info-row"><span>실행 백엔드</span><strong>{backendLabels[performance.backend as keyof typeof backendLabels] ?? performance.backend}{performance.device && performance.device !== 'none' ? ` · ${performance.device}` : ''}</strong></div>}
      <div className="info-row"><span>GPU 오프로드</span><strong className={gpu && !mlx && !fullOffload ? 'unknown' : undefined}>
        {offload ? `${offload.device} · ${offload.offloaded}/${offload.total} 레이어${fullOffload ? ' (전체 GPU 처리)' : ''}` : mlx ? '해당 없음 (MLX는 통합 메모리에서 전체 모델을 GPU로 실행)' : gpu ? '확인되지 않음' : 'CPU 실행 (GPU 미사용)'}
      </strong></div>
      {peakMemory !== null && <div className="info-row"><span>MLX 최대 메모리</span><strong>{peakMemory} GB <small>(mlx_lm 보고값)</small></strong></div>}
      {draft && <div className="info-row"><span>추측 디코딩</span><strong>초안 모델 {draft[1]} · 초안 토큰 {draft[2]}개</strong></div>}
      {!performance && <p className="field-help">에이전트가 성능 수치(Performance 로그)를 보고하지 않았습니다.</p>}
      {result.artifacts.filter(item => item.kind === 'output').map(item => <div className="info-row" key={item.artifact_id}><span>출력 파일</span><strong>{formatBytes(item.size_bytes)} · {item.checksum.slice(0, 19)}…</strong></div>)}
      <h4 className="section-heading">출력 미리보기</h4>
      {preview ? <><p className="field-help">{preview.note}</p><pre className="output-preview">{preview.text}</pre></> : <p className="field-help">출력 미리보기가 없습니다.</p>}
    </section>}

    <div className="wizard-actions"><button type="button" disabled={active} onClick={onChangeCandidate}>← 다른 후보 선택</button><span className="status-text">{result ? '같은 동의로 다시 실행할 수 있습니다.' : ''}</span></div>
  </section>
}
