import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { needsFreshReport } from '../api/errors'
import { formatBytes } from '../api/format'
import { engineLabels, flowPurpose, previewTuning, rememberTuning, runTuning, totalDownload, tuneLabel, tuningOutcome, tunePurposeLabels, TUNE_MAX_TOKENS, TUNE_PROMPTS } from '../api/tuning'
import type { ChatSetting, Measurement, TuningPreview, TuningVariant } from '../api/tuning'
import type { Candidate, Job, Purpose, Recommendation } from '../api/types'
import ErrorNotice from '../components/ErrorNotice'
import { Change } from './PlanPage'

type Props = {
  hostId: string
  recommendation: Recommendation
  candidate: Candidate
  /** Start a chat with the fastest setting through the plan → consent → job steps. */
  onChat: (candidate: Candidate, setting: ChatSetting) => void
  onRediagnose: () => void
  onBack: () => void
}

const STALE = '진단 결과의 유효 시간이 지났습니다. 하드웨어를 다시 진단한 뒤 자동 튜닝을 다시 시작해 주세요.'
type Current = { index: number; label: string; job: Job | null; progress: string | null }
const settingKey = (variant: TuningVariant) => `${variant.engine}-${variant.mode}-${variant.draftTokens ?? ''}`

export default function TuningPage({ hostId, recommendation, candidate, onChat, onRediagnose, onBack }: Props) {
  const chosen = candidate.runtime.backend
  const context = candidate.configuration.context_length.toLocaleString('ko-KR')
  const [preview, setPreview] = useState<TuningPreview | null>(null)
  const [previewError, setPreviewError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
  const [single, setSingle] = useState(false)
  const [purpose, setPurpose] = useState<Purpose>(() => flowPurpose(recommendation))
  const [agreed, setAgreed] = useState(false)
  const [phase, setPhase] = useState<'review' | 'measuring' | 'done'>('review')
  const [settings, setSettings] = useState<TuningVariant[]>([])
  const [results, setResults] = useState<Measurement[]>([])
  const [current, setCurrent] = useState<Current | null>(null)
  const [stopRequested, setStopRequested] = useState(false)
  const [stale, setStale] = useState(false)
  const [runError, setRunError] = useState<unknown>(null)
  const [cancelError, setCancelError] = useState<unknown>(null)
  const controller = useRef<AbortController | null>(null)
  const stopped = useRef(false)
  const runningJob = useRef<string | null>(null)
  useEffect(() => () => controller.current?.abort(), [])

  useEffect(() => {
    const request = new AbortController()
    previewTuning(hostId, recommendation, candidate, request.signal)
      .then(value => { if (!request.signal.aborted) setPreview(value) }, error => { if (!request.signal.aborted) setPreviewError(error) })
    return () => request.abort()
  }, [hostId, recommendation, candidate, attempt])

  const runs = preview ? single ? preview.runs.filter(variant => variant.engine === chosen) : preview.runs : []
  const engines = [...new Set(runs.map(variant => variant.engine))]
  const total = engines.reduce((sum, engine) => sum + totalDownload(preview!.previews[engine]!), 0)
  const prompts = TUNE_PROMPTS[purpose]
  const purposeLabel = tunePurposeLabels[purpose]

  async function cancelJob(jobId: string) {
    try { await api.cancelJob(jobId, controller.current?.signal) } catch (error) {
      if (!controller.current?.signal.aborted) setCancelError(error)
    }
  }
  function stop() {
    stopped.current = true
    setStopRequested(true)
    setCancelError(null)
    if (runningJob.current) void cancelJob(runningJob.current)
  }

  async function start() {
    if (!preview || !agreed || phase !== 'review') return
    const run = new AbortController()
    controller.current = run
    setSettings(runs)
    setPhase('measuring')
    let finished: Measurement[] = []
    try {
      await runTuning(hostId, recommendation, runs, purpose, {
        signal: run.signal,
        stopped: () => stopped.current,
        onSettings: setSettings,
        onStart: (index, variant) => {
          runningJob.current = null
          setCurrent({ index, label: tuneLabel(variant, preview.previews[variant.engine]), job: null, progress: null })
        },
        onLabel: label => setCurrent(value => value && { ...value, label }),
        onJob: job => {
          // A stop requested while this job was being created reaches it here.
          if (stopped.current && runningJob.current === null) void cancelJob(job.job_id)
          runningJob.current = job.job_id
          setCurrent(value => value && { ...value, job })
        },
        onProgress: progress => setCurrent(value => value && { ...value, progress }),
        onResult: value => { finished = value; setResults(value) },
      })
    } catch (error) {
      if (run.signal.aborted) return
      if (needsFreshReport(error)) setStale(true)
      else setRunError(error)
    }
    rememberTuning(hostId, finished, purpose)
    runningJob.current = null
    setCurrent(null)
    setPhase('done')
  }

  if (previewError !== null) return <section className="tuning-page" aria-label="자동 튜닝">
    {needsFreshReport(previewError)
      ? <div className="notice" role="alert"><p>{STALE}</p><button type="button" className="confirm-button" onClick={onRediagnose}>하드웨어 다시 진단</button></div>
      : <ErrorNotice error={previewError} title="측정할 설정을 확인하지 못했습니다." onRetry={() => { setPreviewError(null); setAttempt(value => value + 1) }} />}
    <div className="wizard-actions"><button type="button" onClick={onBack}>← 다른 모델 고르기</button></div>
  </section>
  if (!preview) return <section className="tuning-page" aria-label="자동 튜닝"><p className="notice" role="status">측정할 설정과 필요한 파일을 확인하는 중…</p></section>

  const notes = preview.notes.map(note => <p className="notice" key={note}>초안 모델 · {note}</p>)
  if (runs.length < 2) return <section className="tuning-page" aria-label="자동 튜닝">
    {notes}
    <p className="notice" role="status">{single ? '이 엔진에는 비교할 초안 설정이 없습니다.' : '이 모델은 이 PC에서 비교할 다른 설정이 없습니다. 구동 확인으로 실행해 보세요.'}</p>
    <div className="wizard-actions"><button type="button" onClick={onBack}>← 다른 모델 고르기</button></div>
  </section>

  const outcome = phase === 'done' ? tuningOutcome(results, chosen) : null
  const best = outcome?.best ?? null
  return <section className="tuning-page" aria-label="자동 튜닝">
    <p className="page-description">{candidate.configuration.model_id} · 문맥 {context} · 설정 {runs.length}개 · 대상 파일 {formatBytes(total)}</p>
    {notes}

    <section className="card" aria-label="측정 계획">
      <h3>1. 측정할 설정과 파일</h3>
      <fieldset className="choice-group job-mode" disabled={phase !== 'review'}><legend>측정 질문의 용도</legend>{(Object.entries(tunePurposeLabels) as [Purpose, string][]).map(([value, label]) => <label className={`choice-card ${purpose === value ? 'is-selected' : ''}`} key={value}>
        <input type="radio" name="tuning-purpose" value={value} checked={purpose === value} onChange={() => setPurpose(value)} />
        <span className="choice-content"><strong>{label}</strong></span><span className="choice-check">{purpose === value ? '✓ 선택됨' : '선택'}</span>
      </label>)}</fieldset>
      <ol className="tuning-runs">{runs.map((variant, index) => <li key={settingKey(variant)}>측정 {index + 1} · {tuneLabel(variant, preview.previews[variant.engine])}</li>)}</ol>
      {engines.map(engine => <section key={engine} aria-label={`${engineLabels[engine]} 파일`}>
        <h4>{engineLabels[engine]} · {formatBytes(totalDownload(preview.previews[engine]!))}</h4>
        {preview.previews[engine]!.changes.map((change, index) => <Change key={index} change={change} />)}
      </section>)}
      <div className="info-row"><span>총 다운로드 용량</span><strong>{formatBytes(total)}</strong></div>
      <p className="notice">설정마다 모델을 한 번 올려 준비 질문 1개에 답한 뒤 {purposeLabel} 질문 3개에 답하게 합니다(답변당 최대 {TUNE_MAX_TOKENS}토큰, 실제 대화와 같은 설정). 생성 속도는 세 답변의 중앙값입니다. 초안 모델을 붙인 설정에서는 수락률을 함께 재고, 논문 식(Leviathan 외, 2023)으로 더 빠를 것으로 예측되는 초안 토큰 수가 있으면 엔진마다 한 설정을 더 잽니다. 이미 받은 파일은 검증 후 재사용하며 시스템 패키지·드라이버는 바꾸지 않습니다.</p>
      <ol className="field-help" aria-label="측정 질문">
        <li>준비 질문 · 「{prompts[0]}」</li>
        {prompts.slice(1).map((prompt, index) => <li key={index}>{purposeLabel} 질문 {index + 1} · 「{prompt}」</li>)}
      </ol>
    </section>

    {phase === 'review' && <section className="card" aria-label="측정 동의">
      <h3>2. 측정 동의</h3>
      <p className="field-help">동의 전에는 다운로드하거나 실행하지 않습니다. 동의하면 설정마다 설치 계획을 만들고 동의를 기록한 뒤 차례로 실행합니다.</p>
      <label className="checkbox-row">
        <input type="checkbox" checked={agreed} onChange={event => setAgreed(event.target.checked)} />
        <span>위 파일 목록과 용량을 확인했고, 이 PC에서 내려받아 설정 {runs.length}개(논문 식이 권하면 엔진마다 1개 더)를 차례로 측정하는 것에 동의합니다.</span>
      </label>
      <div className="button-group">
        <button type="button" className="cancel-button" onClick={onBack}>다른 모델 고르기</button>
        {engines.length > 1 && <button type="button" onClick={() => { setSingle(true); setAgreed(false) }}>이 엔진만 측정 · {engineLabels[chosen]} 파일만 사용</button>}
        <button type="button" className="confirm-button" disabled={!agreed} onClick={() => void start()}>동의하고 측정</button>
      </div>
    </section>}

    {phase !== 'review' && <section className="card" aria-label="측정 진행">
      <h3>2. 측정</h3>
      <ol className="tuning-runs">{settings.map((variant, index) => {
        const done = results.find(item => item.variant === variant)
        const active = current?.index === index ? current : null
        return <li key={settingKey(variant)} aria-current={active ? 'step' : undefined}>
          측정 {index + 1}/{settings.length} · {done?.label ?? active?.label ?? tuneLabel(variant, preview.previews[variant.engine])} · {done ? done.detail
            : !active ? phase === 'done' ? '측정하지 않음' : '대기'
            : !active.job ? '설치 계획·동의 기록 중'
            : active.job.status === 'queued' ? '대기 중 · 에이전트가 작업을 가져가기를 기다리고 있습니다'
            : active.progress ?? '준비 질문 답변 중'}
        </li>
      })}</ol>
      {phase === 'measuring' && <div className="button-group"><button type="button" className="cancel-button" disabled={stopRequested} onClick={stop}>{stopRequested ? '중단 요청됨' : '측정 중단'}</button></div>}
      {stopRequested && <p className="notice" role="status">{phase === 'measuring' ? '실행 중인 측정의 취소를 요청했습니다. 다음 측정은 시작하지 않습니다.' : '측정을 멈췄습니다. 끝난 측정만 비교합니다.'}</p>}
      {cancelError !== null && <ErrorNotice error={cancelError} title="실행 중인 측정을 취소하지 못했습니다. 작업 이력에서 상태를 확인하세요." />}
      {stale && <div className="notice" role="alert"><p>{STALE} 끝난 측정만 비교합니다.</p><button type="button" className="confirm-button" onClick={onRediagnose}>하드웨어 다시 진단</button></div>}
      {runError !== null && <ErrorNotice error={runError} title="측정을 계속하지 못했습니다. 끝난 측정만 비교합니다. 이미 시작한 작업의 실제 상태는 작업 이력에서 확인하세요." />}
    </section>}

    {outcome && <section className="card" aria-label="튜닝 결과">
      <h3>3. 튜닝 결과</h3>
      <p className="field-help">{candidate.configuration.model_id} · 문맥 {context} · {purposeLabel} 질문 3개 중앙값 · 답변당 {TUNE_MAX_TOKENS}토큰</p>
      {outcome.rows.length > 0 && <table className="tuning-results"><caption className="sr-only">생성 속도가 빠른 순서의 측정 결과</caption>
        <thead><tr><th scope="col">설정</th><th scope="col">생성 속도(중앙값)</th><th scope="col">최소–최대</th><th scope="col">수락률</th><th scope="col">비교</th></tr></thead>
        <tbody>{outcome.rows.map((row, index) => <tr key={index}><th scope="row">{row.label}</th><td>{row.speed ?? '-'}</td><td>{row.spread ?? '-'}</td><td>{row.acceptance ?? '-'}</td><td>{row.note}</td></tr>)}</tbody>
      </table>}
      {best ? outcome.verdict.map(line => <p key={line}>{line}</p>) : <p className="notice" role="status">속도를 잰 설정이 없습니다</p>}
      {outcome.theory.length > 0 && <ul className="field-help" aria-label="논문 식 분석">{outcome.theory.map(line => <li key={line}>{line}</li>)}</ul>}
      <div className="button-group">
        <button type="button" onClick={onBack}>추천 목록으로</button>
        {best && !stale && <button type="button" className="confirm-button"
          onClick={() => onChat(best.variant.candidate, { speculative: best.variant.mode, draftTokens: best.variant.draftTokens, purpose })}>이 설정으로 대화 시작 · {best.label}</button>}
      </div>
    </section>}
  </section>
}
