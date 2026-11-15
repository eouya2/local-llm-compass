import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { ApiError, api, fetchAllJobs, fetchLogsAfter } from '../api/client'
import { backendLabels, deviceLabel, formatBytes, formatTime, formatTokensPerSecond, parseDraftAcceptance, parseOffload, parsePeakMemory, parsePerformance, summarizeReport } from '../api/format'
import { rerunSameChoice } from '../api/rerun'
import type { RerunOutcome, RerunStage } from '../api/rerun'
import type { Candidate, HardwareReport, Host, Job, JobResult, JobStatus, LogEntry, Plan, Priority, Recommendation, Workload } from '../api/types'
import ErrorNotice from '../components/ErrorNotice'
import Guide, { FailureHelp } from '../components/Guide'
import RuntimeBadge from '../components/RuntimeBadge'
import { memoryEvidenceNote } from '../guide/content'
import type { Diagnosis } from './HardwarePage'
import './HistoryPage.css'

export type Rerun = { host: Host; diagnosis: Diagnosis; workload: Workload; priority: Priority; recommendation: Recommendation; candidate: Candidate | null }

const statusLabels: Record<JobStatus, string> = { queued: '대기 중', running: '실행 중', succeeded: '완료', failed: '실패', cancelled: '취소됨', timed_out: '시간 초과' }
const validation = { PASSED: '실행 검증 통과', FAILED: '실행 검증 실패', NOT_TESTED: '실행 미검증' }
const diagnosticLabels = { queued: '에이전트가 진단 요청을 받기를 기다리는 중', running: '에이전트가 하드웨어를 확인하는 중', succeeded: '완료', failed: '실패', cancelled: '취소됨', timed_out: '시간 초과' }
const levels = { info: '정보', warning: '경고', error: '오류' }

function Row({ label, children }: { label: string; children: ReactNode }) {
  return <div className="info-row"><span>{label}</span><strong>{children}</strong></div>
}

/** A missing optional record (404, or 409 for a result that does not exist yet) is shown as absent, not as an error. */
async function optional<T>(load: () => Promise<T>): Promise<T | null> {
  try { return await load() } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 409)) return null
    throw error
  }
}

type Detail = {
  result: JobResult | null
  logs: LogEntry[]
  recommendation: Recommendation | null
  candidate: Candidate | null
  plan: Plan | null
  report: HardwareReport | null
}

async function loadDetail(job: Job, signal: AbortSignal): Promise<Detail> {
  const [result, logs, recommendation, plan] = await Promise.all([
    optional(() => api.getJobResult(job.job_id, signal)),
    fetchLogsAfter(job.job_id, 0, signal),
    optional(() => api.getRecommendation(job.recommendation_id, signal)),
    optional(() => api.getPlan(job.plan_id, signal)),
  ])
  const candidate = recommendation?.candidates.find(item => item.candidate_id === job.candidate_id) ?? null
  const reportId = recommendation?.input.report_id
  const report = reportId ? (await optional(() => api.getCapabilityReport(job.host_id, reportId, signal)))?.report ?? null : null
  return { result, logs, recommendation, candidate, plan, report }
}

function downloadJson(name: string, value: unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2) + '\n'], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = name
  document.body.append(link)
  link.click()
  link.remove()
  // Revoked after the click has handed the blob to the browser's download.
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

function EvidenceBundle({ job }: { job: Job }) {
  const [state, setState] = useState<{ kind: 'idle' | 'busy' } | { kind: 'done'; checksum: string } | { kind: 'error'; error: unknown }>({ kind: 'idle' })
  async function exportBundle() {
    setState({ kind: 'busy' })
    try {
      const bundle = await api.exportEvidenceBundle(job.job_id)
      downloadJson(`evidence-bundle-${job.job_id}.json`, bundle)
      setState({ kind: 'done', checksum: bundle.checksum })
    } catch (error) {
      setState({ kind: 'error', error })
    }
  }
  return <section className="card" aria-label="증적 번들">
    <h3>증적 번들</h3>
    <p className="description">진단·추천·추정 메모리·동의한 계획 digest·작업 이벤트·결과·산출물 checksum을 한 JSON 파일로 내려받습니다. 비밀값과 인증 토큰은 포함되지 않으며, 백엔드의 <code>python -m evidence_bundle bundle.json</code>으로 checksum을 검증할 수 있습니다. 내보내기는 감사 기록에 남습니다.</p>
    <div className="button-group"><button type="button" disabled={state.kind === 'busy'} onClick={() => void exportBundle()}>{state.kind === 'busy' ? '번들 만드는 중…' : '증적 번들 내려받기'}</button></div>
    {state.kind === 'done' && <p className="notice" role="status">내려받았습니다 · checksum <code>{state.checksum}</code></p>}
    {state.kind === 'error' && <ErrorNotice error={state.error} title={state.error instanceof ApiError && state.error.status === 404 ? '이 서버는 증적 번들을 내보내지 않습니다.' : '증적 번들을 내려받지 못했습니다.'} />}
  </section>
}

function RerunPanel({ job, recommendation, candidate, onRerun }: { job: Job; recommendation: Recommendation | null; candidate: Candidate | null; onRerun: (value: Rerun) => void }) {
  const [stage, setStage] = useState<RerunStage | null>(null)
  const [outcome, setOutcome] = useState<{ host: Host; value: RerunOutcome } | null>(null)
  const [error, setError] = useState<unknown>(null)
  const controller = useRef<AbortController | null>(null)
  useEffect(() => () => controller.current?.abort(), [])

  async function start() {
    if (!recommendation || !candidate) return
    controller.current?.abort()
    const current = new AbortController()
    controller.current = current
    setOutcome(null)
    setError(null)
    try {
      const host = await api.getHost(job.host_id, current.signal)
      const value = await rerunSameChoice(job.host_id, { recommendation, candidate }, current.signal, setStage)
      setOutcome({ host, value })
    } catch (failure) {
      if (!current.signal.aborted) setError(failure)
    } finally {
      if (!current.signal.aborted) setStage(null)
    }
  }

  function proceed(host: Host, value: Extract<RerunOutcome, { kind: 'recommended' }>) {
    if (!recommendation) return
    onRerun({ host, diagnosis: { reportId: value.reportId, report: value.report }, workload: recommendation.input.workload,
      priority: recommendation.input.priority, recommendation: value.recommendation, candidate: value.candidate })
  }

  const recommended = outcome?.value.kind === 'recommended' ? outcome.value : null
  const summary = recommended ? summarizeReport(recommended.report) : null
  return <section className="card" aria-label="같은 설정으로 다시">
    <h3>같은 설정으로 다시</h3>
    <p className="description">이전 결과를 그대로 다시 실행하지 않습니다. 먼저 이 PC를 다시 진단해 현재 가용 메모리와 환경을 확인하고, 같은 조건으로 추천을 다시 받은 뒤 같은 모델·실행 엔진·문맥 길이 후보를 찾습니다. 설치 계획에는 다시 동의해야 합니다.</p>
    {!recommendation || !candidate
      ? <p className="notice">원래 추천 기록을 불러오지 못해 같은 조건으로 다시 추천할 수 없습니다. 처음부터 진단과 추천을 진행해 주세요.</p>
      : <div className="button-group"><button type="button" className="confirm-button" disabled={stage !== null} onClick={() => void start()}>{stage ? '확인 중…' : '다시 진단하고 같은 설정 찾기'}</button></div>}
    {stage && <div className="notice" role="status"><strong>{stage.kind === 'diagnosing' ? '1/2 하드웨어를 다시 진단하고 있습니다.' : '2/2 같은 조건으로 추천을 다시 계산하고 있습니다.'}</strong>{stage.kind === 'diagnosing' && <p>{diagnosticLabels[stage.status]}</p>}</div>}
    {error !== null && <ErrorNotice error={error} title="다시 실행을 준비하지 못했습니다." onRetry={() => void start()} />}
    {outcome?.value.kind === 'diagnosis_failed' && <div className="notice" role="alert"><strong>하드웨어 진단에 실패했습니다.</strong><p>진단 상태: {diagnosticLabels[outcome.value.diagnostic.status]}{outcome.value.diagnostic.error_code ? ` (${outcome.value.diagnostic.error_code})` : ''}. 에이전트가 실행 중인지 확인한 뒤 다시 시도해 주세요.</p></div>}
    {outcome && recommended && summary && <div aria-label="다시 실행 점검 결과">
      <Row label="지금 진단한 가용 RAM">{summary.ramAvailable} / {summary.ram}</Row>
      {recommended.candidate
        ? <>
          <p className="notice" role="status">같은 설정을 지금도 추천합니다: {recommended.candidate.configuration.model_id} · <RuntimeBadge runtime={recommended.candidate.runtime} /> · 문맥 {recommended.candidate.configuration.context_length.toLocaleString('ko-KR')} 토큰 · 예상 메모리 {formatBytes(recommended.candidate.estimated_memory_bytes)}</p>
          {recommended.candidate.configuration.backend_version !== candidate?.configuration.backend_version && <p className="field-help">실행 엔진 버전이 바뀌었습니다: {candidate?.configuration.backend_version} → {recommended.candidate.configuration.backend_version}</p>}
          {(recommended.candidate.speculative?.draft_model_id ?? null) !== (candidate?.speculative?.draft_model_id ?? null) && <p className="field-help">추측 디코딩 초안 모델이 바뀌었습니다: {candidate?.speculative?.draft_model_id ?? '없음'} → {recommended.candidate.speculative?.draft_model_id ?? '없음'}</p>}
          <div className="button-group"><button type="button" className="confirm-button" onClick={() => proceed(outcome.host, recommended)}>가이드와 설치 계획으로 →</button></div>
        </>
        : <>
          <p className="notice" role="alert">지금 진단 결과로는 같은 모델·실행 엔진·문맥 길이 후보가 추천되지 않습니다. 가용 메모리나 실행 환경이 달라졌을 수 있습니다.</p>
          <div className="button-group"><button type="button" onClick={() => proceed(outcome.host, recommended)}>새 추천 결과 보기</button></div>
        </>}
    </div>}
  </section>
}

function JobDetail({ job, hostName, onRerun }: { job: Job; hostName: string; onRerun: (value: Rerun) => void }) {
  const [detail, setDetail] = useState<Detail | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    loadDetail(job, controller.signal).then(setDetail, failure => { if (!controller.signal.aborted) setError(failure) })
    return () => controller.abort()
  }, [job, attempt])

  const { configuration } = job
  const performance = detail ? parsePerformance(detail.logs) : null
  const performanceLine = detail?.logs.map(entry => /^Performance: .+$/m.exec(entry.message)?.[0]).find(Boolean) ?? null
  const offload = detail ? parseOffload(detail.logs) : null
  const peakMemory = detail ? parsePeakMemory(detail.logs) : null
  const draft = /^draft:(.+)\/(\d+)$/.exec(performance?.speculative ?? '')
  const acceptance = detail ? parseDraftAcceptance(detail.logs) : null
  const candidate = detail?.candidate ?? null
  const failureCode = detail?.result?.failure_code ?? null
  return <section aria-label="작업 상세">
    <section className="card">
      <h3>설정</h3>
      <Row label="작업 식별값">{job.job_id}</Row>
      <Row label="PC">{hostName}</Row>
      <Row label="모델">{configuration.model_id}</Row>
      <Row label="모델 고정 버전"><code>{configuration.model_revision}</code></Row>
      {candidate && <Row label="실행 장치"><RuntimeBadge runtime={candidate.runtime} /> {deviceLabel(candidate.runtime)}</Row>}
      {candidate && <Row label="런타임 프로필">{candidate.runtime.profile_id}</Row>}
      <Row label="실행 엔진">{configuration.backend} {configuration.backend_version}</Row>
      <Row label="양자화">{configuration.quantization ?? '적용 안 함'}</Row>
      <Row label="문맥 길이">{configuration.context_length.toLocaleString('ko-KR')} 토큰</Row>
      <Row label="배치 크기">{configuration.batch_size}</Row>
      {candidate?.speculative && <Row label="추측 디코딩">초안 모델 {candidate.speculative.draft_model_id} · 초안 토큰 {candidate.speculative.num_draft_tokens}개</Row>}
      {candidate && <Row label="예상 메모리">{formatBytes(candidate.estimated_memory_bytes)} · {memoryEvidenceNote(candidate.evidence)}</Row>}
      {job.input && <Row label="실행 방식">{job.input.mode === 'chat' ? '대화 모드' : '한 번 실행'} · 최대 생성 토큰 {job.input.max_tokens}</Row>}
      {job.retry_of_job_id && <Row label="재시도 원본">{job.retry_of_job_id}</Row>}
    </section>

    <section className="card" aria-label="상태와 결과">
      <h3>상태와 결과</h3>
      {!detail && error === null && <p className="notice" role="status">작업 기록을 불러오고 있습니다…</p>}
      {error !== null && <ErrorNotice error={error} title="작업 기록을 불러오지 못했습니다." onRetry={() => { setError(null); setAttempt(value => value + 1) }} />}
      <Row label="상태">{statusLabels[job.status]}{job.cancel_requested ? ' · 취소 요청됨' : ''}</Row>
      {detail && (detail.result
        ? <Row label="결과">{statusLabels[detail.result.status]} · {validation[detail.result.execution_validation]}{failureCode ? <> · <a href={`#guide-error-${failureCode}`}>{failureCode}</a></> : null}</Row>
        : <Row label="결과">아직 결과가 없습니다</Row>)}
      {failureCode && <FailureHelp code={failureCode} />}
      {detail && <>
        <h4 className="section-heading">성능</h4>
        {performance ? <>
          <Row label="생성 속도">{performance.generation_tokens_per_second && performance.generation_tokens_per_second !== 'unknown' ? `${formatTokensPerSecond(Number(performance.generation_tokens_per_second))} tok/s` : '확인되지 않음'}</Row>
          <Row label="프롬프트 처리 속도">{performance.prompt_tokens_per_second && performance.prompt_tokens_per_second !== 'unknown' ? `${formatTokensPerSecond(Number(performance.prompt_tokens_per_second))} tok/s` : '확인되지 않음'}</Row>
          <Row label="실행 백엔드">{backendLabels[performance.backend as keyof typeof backendLabels] ?? performance.backend}{performance.device && performance.device !== 'none' ? ` · ${performance.device}` : ''}</Row>
          {offload && <Row label="GPU 오프로드">{offload.device} · {offload.offloaded}/{offload.total} 레이어</Row>}
          {peakMemory !== null && <Row label="MLX 최대 메모리">{peakMemory} GB (mlx_lm 보고값)</Row>}
          {draft && <Row label="추측 디코딩">초안 모델 {draft[1]} · 초안 토큰 {draft[2]}개</Row>}
          {acceptance && <Row label="초안 수락률">{acceptance.percent}% ({acceptance.accepted}/{acceptance.drafted} 토큰)</Row>}
          <p className="field-help">에이전트가 남긴 Performance 줄:</p>
          <pre className="command-block">{performanceLine}</pre>
        </> : <p className="field-help">이 작업의 로그에 Performance 줄이 없습니다{job.input?.mode === 'chat' ? ' (대화 모드는 답변별 속도를 대화 기록에 남깁니다)' : ''}.</p>}
        {detail.logs.length > 0 && <details><summary>작업 로그 {detail.logs.length}줄</summary><ol className="job-logs" aria-label="작업 로그">{detail.logs.map(entry => <li key={entry.log_id} className={`log-${entry.level}`}>
          <span className="log-meta">{levels[entry.level]} · {formatTime(entry.recorded_at)}</span>
          <span className="log-message">{entry.message.startsWith('Output preview') ? entry.message.split('\n')[0] : entry.message}</span>
        </li>)}</ol></details>}
      </>}
    </section>

    <EvidenceBundle job={job} />
    {detail && <RerunPanel job={job} recommendation={detail.recommendation} candidate={candidate} onRerun={onRerun} />}
    {detail && <details className="card guide-details" open={failureCode !== null}>
      <summary>이 설정의 맞춤 가이드</summary>
      <Guide configuration={configuration} candidate={candidate} plan={detail.plan} report={detail.report} failureCode={failureCode} />
    </details>}
  </section>
}

export default function HistoryPage({ onRerun, onBack }: { onRerun: (value: Rerun) => void; onBack: () => void }) {
  const [jobs, setJobs] = useState<Job[] | null>(null)
  const [hosts, setHosts] = useState<Map<string, string>>(new Map())
  const [error, setError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
  const [selected, setSelected] = useState<string | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    Promise.all([fetchAllJobs(controller.signal), api.listHosts(controller.signal)]).then(([jobList, hostList]) => {
      setJobs(jobList)
      setHosts(new Map(hostList.map(host => [host.host_id, host.name])))
    }, failure => { if (!controller.signal.aborted) setError(failure) })
    return () => controller.abort()
  }, [attempt])

  const job = jobs?.find(item => item.job_id === selected) ?? null
  return <section className="history-page">
    <p className="page-description">이 소유자가 실행한 작업입니다. 작업을 고르면 설정·결과·성능·오류 해결 방법을 보고, 증적 번들을 내려받거나 같은 설정으로 다시 실행할 수 있습니다.</p>
    <section className="card" aria-label="작업 목록">
      <h3>작업 목록</h3>
      {jobs === null && error === null && <p className="notice" role="status">작업 이력을 불러오고 있습니다…</p>}
      {error !== null && <ErrorNotice error={error} title="작업 이력을 불러오지 못했습니다." onRetry={() => { setError(null); setAttempt(value => value + 1) }} />}
      {jobs?.length === 0 && <p className="notice">아직 실행한 작업이 없습니다.</p>}
      {jobs && jobs.length > 0 && <>
        <ul className="history-list">{jobs.map(item => <li key={item.job_id}>
          <button type="button" aria-pressed={item.job_id === selected} onClick={() => setSelected(item.job_id)}>
            <span className="history-model">{item.configuration.model_id}</span>
            <span>{item.configuration.backend} · 문맥 {item.configuration.context_length.toLocaleString('ko-KR')}{item.input?.mode === 'chat' ? ' · 대화' : ''}</span>
            <span>{hosts.get(item.host_id) ?? item.host_id}</span>
            <span className={`history-status status-${item.status}`}>{statusLabels[item.status]}</span>
          </button>
        </li>)}</ul>
        <p className="field-help">서버가 작업 생성 시각을 제공하지 않아 작업 식별값 순서로 표시합니다. 각 작업의 시각은 상세의 로그에 있습니다.</p>
      </>}
    </section>
    {job && <JobDetail key={job.job_id} job={job} hostName={hosts.get(job.host_id) ?? job.host_id} onRerun={onRerun} />}
    <div className="wizard-actions"><button type="button" onClick={onBack}>← 진행 중이던 단계로</button></div>
  </section>
}
