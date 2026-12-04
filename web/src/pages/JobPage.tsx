import { useEffect, useRef, useState } from 'react'
import { api, ApiError, fetchLogsAfter, poll, prepareJobCreation, timing } from '../api/client'
import type { JobCreationRequest } from '../api/client'
import { needsFreshReport } from '../api/errors'
import { backendLabels, deviceLabel, formatBytes, formatProgress, formatTime, isProgressLine, parseDraftAcceptance, parseOffload, parseOutputPreview, parsePeakMemory, parseProgress, parsePerformance } from '../api/format'
import type { Candidate, Consent, Host, Job, JobInput, JobMode, JobResult, JobStatus, LogEntry, Plan, Recommendation } from '../api/types'
import ChatPanel from '../components/ChatPanel'
import ErrorNotice from '../components/ErrorNotice'
import RuntimeBadge from '../components/RuntimeBadge'
import { GenerationSettings } from '../components/ModelEvidence'
import TrainingResults from '../components/TrainingResults'

type Props = {
  hostId: string
  recommendation: Recommendation
  candidate: Candidate
  plan: Plan
  consent: Consent
  onChangeCandidate: () => void
  onRediagnose: () => void
  onCreated?: (jobId: string) => void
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
const chatRunning = '대화 중 · 모델을 메모리에 올려 두고 메시지를 기다리고 있습니다'
const modes: [JobMode, string, string][] = [
  ['chat', '계속 대화', '모델을 띄워 둔 채 여러 번 주고받습니다. 대화 종료를 누르거나 대기 시간이 지나면 끝납니다.'],
  ['single', '구동 확인', '프롬프트 하나에 답변 하나를 받고 모델을 내립니다. 지속 대화가 아닌 실행 점검입니다.'],
]

function Metric({ label, value, unit }: { label: string; value: string | undefined; unit?: string }) {
  const known = value !== undefined && value !== 'unknown'
  return <div className="job-metric"><span>{label}</span><strong>{known ? value : '확인되지 않음'}{known && unit ? <small> {unit}</small> : null}</strong></div>
}

export default function JobPage({ hostId, recommendation, candidate, plan, consent, onChangeCandidate, onRediagnose, onCreated }: Props) {
  const replyLimit = Math.min(1024, Math.floor(candidate.configuration.context_length / 4))
  const [mode, setMode] = useState<JobMode>('chat')
  const [prompt, setPrompt] = useState(DEFAULT_PROMPT)
  const [maxTokens, setMaxTokens] = useState(String(replyLimit))

  const switchMode = (next: JobMode) => {
    setMode(next)
    // Keep the default reply within the selected model's context budget.
    setMaxTokens(current => current === String(Math.min(128, replyLimit)) || current === String(replyLimit)
      ? String(next === 'chat' ? replyLimit : Math.min(128, replyLimit)) : current)
  }
  const [idleMinutes, setIdleMinutes] = useState('10')
  const [job, setJob] = useState<Job | null>(null)
  const [logs, setLogs] = useState<LogEntry[]>([])
  const [result, setResult] = useState<JobResult | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [submitting, setSubmitting] = useState(false)
  const [pendingCreation, setPendingCreation] = useState<JobCreationRequest | null>(null)
  const creationRequest = useRef<JobCreationRequest | null>(null)
  const [logError, setLogError] = useState<unknown>(null)
  const logCursor = useRef(0)
  const [cancelError, setCancelError] = useState<unknown>(null)
  const [hostConnection, setHostConnection] = useState<Host['connection'] | null>(null)
  const [connectionError, setConnectionError] = useState<unknown>(null)
  const [checkingConnection, setCheckingConnection] = useState(false)
  const controller = useRef<AbortController | null>(null)
  useEffect(() => () => controller.current?.abort(), [])

  const training = candidate.configuration.workload !== 'inference'
  const trainingConfig = candidate.configuration.training
  const tokens = Number(maxTokens)
  const minutes = Number(idleMinutes)
  const chatInput = mode === 'chat'
  const validIdle = !chatInput || (Number.isInteger(minutes) && minutes >= 1 && minutes <= 60)
  const validInput = training ? !!trainingConfig && !!recommendation.input.dataset : prompt.trim().length > 0 && prompt.length <= 4096 && Number.isInteger(tokens) && tokens >= 1 && tokens <= replyLimit && validIdle
  const active = submitting || pendingCreation !== null || (job !== null && !TERMINAL.includes(job.status))
  // The created job's own input decides: a backend without chat support runs it as a single job.
  const chat = job?.input?.mode === 'chat'
  const agentOffline = hostConnection !== null && hostConnection !== 'online'

  async function checkConnection(signal = controller.current?.signal) {
    setCheckingConnection(true)
    try {
      const host = await api.getHost(hostId, signal)
      if (signal?.aborted) return
      setHostConnection(host.connection)
      setConnectionError(null)
    } catch (failure) {
      if (!signal?.aborted) setConnectionError(failure)
    } finally {
      if (!signal?.aborted) setCheckingConnection(false)
    }
  }

  async function moreLogs(jobId: string, signal: AbortSignal) {
    try {
      const fresh = await fetchLogsAfter(jobId, logCursor.current, signal)
      if (signal.aborted) return
      // Ignore overlapping pages and repeated sequences, including after a manual recovery.
      const seen = new Set<number>()
      const unique = fresh.filter(entry => {
        if (entry.sequence <= logCursor.current || seen.has(entry.sequence)) return false
        seen.add(entry.sequence)
        return true
      })
      if (unique.length) {
        logCursor.current = Math.max(...unique.map(entry => entry.sequence))
        setLogs(previous => [...previous, ...unique])
      }
      setLogError(null)
    } catch (failure) {
      if (!signal.aborted) setLogError(failure)
    }
  }

  async function monitor(existing: Job, knownResult?: JobResult) {
    // Only one monitor can own state updates; recovery/cancel abort the previous one.
    controller.current?.abort()
    const current = new AbortController()
    controller.current = current
    const { signal } = current
    setError(null)
    try {
      if (!TERMINAL.includes(existing.status)) {
        const timeout = existing.input?.mode === 'chat' ? Number.POSITIVE_INFINITY : timing.jobTimeoutMs
        await poll(async () => {
          const value = await api.getJob(existing.job_id, signal)
          if (signal.aborted) throw signal.reason
          setJob(value)
          if (existing.input?.mode === 'chat' && !TERMINAL.includes(value.status)) await checkConnection(signal)
          await moreLogs(existing.job_id, signal)
          return value
        }, value => TERMINAL.includes(value.status), timeout, signal)
      }
      await moreLogs(existing.job_id, signal)
      const finished = knownResult ?? await api.getJobResult(existing.job_id, signal)
      if (!signal.aborted) setResult(finished)
    } catch (failure) {
      if (!signal.aborted) setError(failure)
    }
  }

  async function run() {
    if (submitting || (job !== null && !TERMINAL.includes(job.status)) || (!creationRequest.current && !validInput)) return
    controller.current?.abort()
    const current = new AbortController()
    controller.current = current
    const { signal } = current
    if (!creationRequest.current) {
      const input: JobInput | null = training ? null : chatInput
        ? { prompt, max_tokens: tokens, mode: 'chat', idle_timeout_seconds: minutes * 60 }
        : { prompt, max_tokens: tokens }
      creationRequest.current = prepareJobCreation({
        host_id: hostId, recommendation_id: recommendation.recommendation_id, candidate_id: candidate.candidate_id,
        plan_id: plan.plan_id, consent_id: consent.consent_id, configuration: candidate.configuration, dataset: training ? recommendation.input.dataset ?? null : null, input,
      })
      setPendingCreation(creationRequest.current)
      setJob(null)
      setLogs([])
      logCursor.current = 0
      setLogError(null)
      setResult(null)
      setHostConnection(null)
      setConnectionError(null)
    }
    setSubmitting(true)
    setError(null)
    setCancelError(null)
    try {
      const created = await api.createJob(creationRequest.current, signal)
      if (signal.aborted) return
      creationRequest.current = null
      setPendingCreation(null)
      setJob(created)
      onCreated?.(created.job_id)
      setSubmitting(false)
      void monitor(created)
    } catch (failure) {
      if (signal.aborted) return
      // A definite rejection permits editing; an ambiguous response must retain its identity.
      if (failure instanceof ApiError && failure.status >= 400 && failure.status < 500) {
        creationRequest.current = null
        setPendingCreation(null)
      }
      setError(failure)
      setSubmitting(false)
    }
  }

  async function cancel() {
    if (!job) return
    const signal = controller.current?.signal
    setCancelError(null)
    try {
      const response = await api.cancelJob(job.job_id, signal)
      if (signal?.aborted) return
      const updated = { ...job, ...response }
      setJob(updated)
      if ('execution_validation' in response) setResult(response)
      void monitor(updated, 'execution_validation' in response ? response : undefined)
    } catch (failure) {
      if (!signal?.aborted) setCancelError(failure)
    }
  }

  const performance = parsePerformance(logs)
  // The agent's latest "Progress:" line while the job runs; agents that predate it send none.
  const progress = job?.status === 'running' ? parseProgress(logs) : null
  const visibleLogs = logs.filter(entry => !isProgressLine(entry))
  const offload = parseOffload(logs)
  const preview = parseOutputPreview(logs)
  const peakMemory = parsePeakMemory(logs)
  const acceptance = parseDraftAcceptance(logs)
  // "speculative=draft:<draft_model_id>/<num_draft_tokens>" (MLX or llama.cpp with a draft model); "none" otherwise.
  const draft = /^draft:(.+)\/(\d+)$/.exec(performance?.speculative ?? '')
  const gpu = candidate.runtime.backend !== 'cpu'
  // mlx_lm runs the whole model on the Apple GPU over unified memory: there are no layers to offload.
  const mlx = candidate.runtime.backend === 'mlx'
  const fullOffload = offload !== null && offload.offloaded === offload.total && /^\d+$/.test(offload.offloaded)
  return <section className="job-page">
    <p className="page-description">{training ? '동의한 설정으로 학습합니다. 런타임·모델·체크섬 고정 데이터셋을 준비한 뒤 학습 전후 평가와 어댑터를 보고합니다.' : '동의한 설치 계획으로 이 PC에서 모델을 띄워 계속 대화합니다. 구동 확인은 답변 하나만 받고 끝납니다. 처음 실행할 때는 런타임과 모델을 내려받느라 시간이 더 걸립니다.'}</p>

    <section className="card">
      <h3>1. 실행 입력</h3>
      <div className="info-row"><span>실행 대상</span><strong>{candidate.configuration.model_id} · <RuntimeBadge runtime={candidate.runtime} /> {deviceLabel(candidate.runtime)}</strong></div>
      <div className="info-row"><span>동의</span><strong>{consent.status === 'active' ? '유효' : consent.status} · {formatTime(consent.expires_at)}까지</strong></div>
      {training && <section aria-label="학습 실행 설정"><h4>학습 실행 설정</h4>{candidate.evidence?.memory_basis === 'fitted' && <p className="notice">추정 학습 설정입니다. 메모리는 예상치이며 속도·품질·학습 성공 여부는 확인되지 않았습니다.</p>}<p>데이터셋: {recommendation.input.dataset?.dataset_id ?? '미선택'}</p>{trainingConfig ? <dl className="rec-values">{[['반복 수 (iterations)', trainingConfig.iters], ['LoRA rank (저랭크 크기)', trainingConfig.lora_rank], ['학습 레이어 수', trainingConfig.num_layers], ['배치 크기', candidate.configuration.batch_size], ['최대 시퀀스', trainingConfig.max_seq_length]].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl> : <p className="notice">지원 확인된 학습 설정이 없어 실행할 수 없습니다.</p>}<p className="field-help">반복 수는 업데이트 횟수, rank는 학습 어댑터의 크기, 레이어 수는 학습 대상 범위입니다. 동의한 계획과 일치하도록 변경할 수 없습니다. 샘플 평가는 학습 사실 암기 확인이며 일반 지능 향상을 보장하지 않습니다.</p></section>}
      {!training && <>
      <fieldset className="choice-group job-mode" disabled={active}><legend>실행 방식</legend>{modes.map(([value, title, description]) => <label className={`choice-card ${mode === value ? 'is-selected' : ''}`} key={value}>
        <input type="radio" name="job-mode" value={value} checked={mode === value} onChange={() => switchMode(value)} />
        <span className="choice-content"><strong>{title}</strong><span>{description}</span></span><span className="choice-check">{mode === value ? '✓ 선택됨' : '선택'}</span>
      </label>)}</fieldset>
      <p className="field-help">이 대화에는 로컬 파일 읽기·수정 또는 셸 명령 실행 도구가 연결되어 있지 않습니다. 런타임 에이전트 연결은 모델의 로컬 도구 연결과 다릅니다.</p>
      <div className="form-field">
        <label htmlFor="job-prompt">{chatInput ? '첫 메시지' : '프롬프트'}</label>
        <textarea id="job-prompt" rows={3} maxLength={4096} value={prompt} disabled={active} onChange={event => setPrompt(event.target.value)} />
      </div>
      <div className="form-field">
        <label htmlFor="job-max-tokens">{chatInput ? `답변당 최대 생성 토큰 (1–${replyLimit})` : `최대 생성 토큰 (1–${replyLimit})`}</label>
        <input id="job-max-tokens" type="number" min={1} max={replyLimit} step={1} value={maxTokens} disabled={active} aria-invalid={!validInput} onChange={event => setMaxTokens(event.target.value)} />
        {chatInput && <><p className="field-help">전체 문맥 {candidate.configuration.context_length.toLocaleString('ko-KR')} 토큰 · 답변 예약 {tokens.toLocaleString('ko-KR')} 토큰 · 입력·대화 기록·템플릿에 최대 {(candidate.configuration.context_length - tokens).toLocaleString('ko-KR')} 토큰 (실제 남은 양은 대화 길이에 따라 감소)</p>{candidate.configuration.context_length < 8192 ? <div className="notice" role="note">8,192 토큰 미만의 제한된 대화 문맥으로 실행합니다. 긴 입력이나 여러 차례의 대화 기록은 문맥에 담기지 않을 수 있습니다. 답변 상한은 전체 문맥의 1/4입니다. <button type="button" disabled={active} onClick={onChangeCandidate}>더 긴 문맥 후보 선택</button></div> : candidate.configuration.context_length < 16384 ? <p className="notice" role="note">8k 대화 문맥 대체 설정입니다. 메모리가 허용되면 16,384 토큰 이상 후보를 권장합니다.</p> : <p className="field-help">16k 이상 대화 문맥을 사용할 수 있습니다.</p>}<GenerationSettings defaults={candidate.generation_defaults ?? plan.changes.find(change => change.model)?.model?.generation_defaults} /></>}
      </div>
      {chatInput && <div className="form-field">
        <label htmlFor="job-idle-minutes">대화 대기 시간 (분, 1–60)</label>
        <input id="job-idle-minutes" type="number" min={1} max={60} step={1} value={idleMinutes} disabled={active} aria-invalid={!validIdle} onChange={event => setIdleMinutes(event.target.value)} />
        <p className="field-help">마지막 메시지 뒤 이 시간 동안 새 메시지가 없으면 대화를 끝내고 모델을 내립니다.</p>
      </div>}
      </>}
      <div className="button-group">
        {active && job && !chat && <button type="button" className="cancel-button" disabled={job.cancel_requested} onClick={() => void cancel()}>{job.cancel_requested ? '취소 요청됨' : '작업 취소'}</button>}
        <button type="button" className="confirm-button" disabled={!validInput || submitting || (job !== null && !TERMINAL.includes(job.status))} onClick={() => void run()}>{submitting ? '작업 생성 중…' : pendingCreation ? '같은 작업 생성 다시 시도' : training ? '학습 실행' : chatInput ? (result ? '새 대화 시작' : '대화 시작') : result ? '구동 다시 확인' : '구동 확인'}</button>
      </div>
      {pendingCreation && !submitting && <p className="notice">작업 생성 여부가 확인되지 않았습니다. 입력을 잠근 채 같은 요청만 다시 전달합니다. 확인 전에는 새 작업을 만들지 않습니다.</p>}
      {error !== null && <ErrorNotice error={error} title={job ? '작업 상태를 확인하지 못했습니다.' : '작업을 시작하지 못했습니다.'}>
        {job ? <button type="button" onClick={() => void monitor(job)}>상태 다시 확인</button> : <button type="button" disabled={submitting} onClick={() => void run()}>다시 시도</button>}
        {needsFreshReport(error) && !pendingCreation && <button type="button" className="confirm-button" onClick={onRediagnose}>하드웨어 다시 진단</button>}
        {!job && !pendingCreation && <button type="button" className="cancel-button" onClick={onChangeCandidate}>다른 후보 선택</button>}
      </ErrorNotice>}
      {cancelError !== null && <ErrorNotice error={cancelError} title="작업을 취소하지 못했습니다." />}
    </section>

    {job && chat && !TERMINAL.includes(job.status) && <>
      {agentOffline && <div className="notice error-notice" role="alert" aria-label="에이전트 연결 끊김">
        <p>서버가 에이전트의 오프라인 상태를 확인했습니다. 작업 <code>{job.job_id}</code>의 서버 상태는 <code>{job.status}</code>이며 작업 실패로 바꾸거나 취소·재실행하지 않았습니다.</p>
        <p>이 PC의 에이전트 서비스를 다시 시작하거나 연결을 복구하세요. 기존 작업의 상태는 계속 확인합니다.</p>
        <button type="button" disabled={checkingConnection} onClick={() => void checkConnection()}>에이전트 연결 다시 확인</button>
      </div>}
      {connectionError !== null && <ErrorNotice error={connectionError} title="에이전트 연결 상태를 확인하지 못했습니다. 응답 오류만으로 오프라인이라고 판단하지 않습니다." onRetry={() => void checkConnection()} />}
    </>}
    {job && chat && <ChatPanel key={job.job_id} job={job} finished={TERMINAL.includes(job.status)} agentOffline={agentOffline} progress={progress} />}

    {job && <section className="card" aria-label="진행 상황">
      <h3>{chat ? 3 : 2}. 진행 상황</h3>
      <div className="notice" role="status"><strong>{chat && job.status === 'running' ? chatRunning : statusLabels[job.status]}</strong>{progress && <p className="job-progress">{formatProgress(progress)}</p>}{job.cancel_requested && !TERMINAL.includes(job.status) && <p>{chat ? '대화 종료를 요청했습니다. 에이전트가 모델을 내리면 끝납니다.' : '취소를 요청했습니다. 에이전트가 중지를 확인하면 종료됩니다.'}</p>}</div>
      <div className="info-row"><span>작업 식별값</span><strong>{job.job_id}</strong></div>
      <h4 className="section-heading">작업 로그</h4>
      {logError !== null && <ErrorNotice error={logError} title="작업 로그를 가져오지 못했습니다. 작업 상태 확인은 계속합니다."><button type="button" onClick={() => void monitor(job)}>상태 다시 확인</button></ErrorNotice>}
      {visibleLogs.length === 0 ? <p className="field-help">아직 로그가 없습니다.</p> : <ol className="job-logs" aria-label="작업 로그">{visibleLogs.map(entry => <li key={entry.log_id} className={`log-${entry.level}`}>
        <span className="log-meta">{levels[entry.level]} · {formatTime(entry.recorded_at)}</span>
        <span className="log-message">{entry.message.startsWith('Output preview') ? entry.message.split('\n')[0] : entry.message}</span>
      </li>)}</ol>}
    </section>}

    {result && <section className="card" aria-label="실행 결과">
      <h3>{chat ? 4 : 3}. 실행 결과</h3>
      <div className="info-row"><span>결과</span><strong className={result.status === 'succeeded' ? 'connection-online' : 'unknown'}>{statusLabels[result.status]} · {validation[result.execution_validation]}{result.failure_code ? ` · ${result.failure_code}` : ''}</strong></div>
      {training && <TrainingResults result={result} />}
      {!training && <>
      {(!chat || performance) && <div className="job-metrics" aria-label="성능">
        <Metric label="생성 속도" value={performance?.generation_tokens_per_second} unit="tok/s" />
        <Metric label="프롬프트 처리 속도" value={performance?.prompt_tokens_per_second} unit="tok/s" />
        <Metric label="생성 토큰" value={performance?.generated_tokens} unit="개" />
        <Metric label="모델 로드" value={performance?.load_ms} unit="ms" />
      </div>}
      {performance && <div className="info-row"><span>실행 백엔드</span><strong>{backendLabels[performance.backend as keyof typeof backendLabels] ?? performance.backend}{performance.device && performance.device !== 'none' ? ` · ${performance.device}` : ''}</strong></div>}
      <div className="info-row"><span>GPU 오프로드</span><strong className={gpu && !mlx && !fullOffload ? 'unknown' : undefined}>
        {offload ? `${offload.device} · ${offload.offloaded}/${offload.total} 레이어${fullOffload ? ' (전체 GPU 처리)' : ''}` : mlx ? '해당 없음 (MLX는 통합 메모리에서 전체 모델을 GPU로 실행)' : gpu ? '확인되지 않음' : 'CPU 실행 (GPU 미사용)'}
      </strong></div>
      {peakMemory !== null && <div className="info-row"><span>MLX 최대 메모리</span><strong>{peakMemory} GB <small>(mlx_lm 보고값)</small></strong></div>}
      {draft && <div className="info-row"><span>추측 디코딩</span><strong>초안 모델 {draft[1]} · 초안 토큰 {draft[2]}개</strong></div>}
      {acceptance && <div className="info-row"><span>초안 수락률</span><strong>{acceptance.percent}% ({acceptance.accepted}/{acceptance.drafted} 토큰)</strong></div>}
      {!performance && <p className="field-help">{chat ? '답변별 생성 속도는 위 대화 기록에 있습니다.' : '에이전트가 성능 수치(Performance 로그)를 보고하지 않았습니다.'}</p>}
      {result.artifacts.filter(item => item.kind === 'output').map(item => <div className="info-row" key={item.artifact_id}><span>출력 파일</span><strong>{formatBytes(item.size_bytes)} · {item.checksum.slice(0, 19)}…</strong></div>)}
      {!chat && <>
        <h4 className="section-heading">출력 미리보기</h4>
        {preview ? <><p className="field-help">{preview.note}</p><pre className="output-preview">{preview.text}</pre></> : <p className="field-help">출력 미리보기가 없습니다.</p>}
      </>}
      </>}
    </section>}

    <div className="wizard-actions"><button type="button" disabled={active} onClick={onChangeCandidate}>← 다른 후보 선택</button><span className="status-text">{result ? '같은 동의로 다시 실행할 수 있습니다.' : ''}</span></div>
  </section>
}
