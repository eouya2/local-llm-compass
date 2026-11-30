import { useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { api } from '../api/client'
import { needsFreshReport } from '../api/errors'
import { backendLabels, deviceLabel, formatBytes, formatTime, modelFiles, pythonWheels } from '../api/format'
import { flowPurpose, formatSpeed, isDraftRefusal, readTuning, rememberedSetting, tuneLabel, tunePurposeLabels } from '../api/tuning'
import type { ChatSetting } from '../api/tuning'
import type { Candidate, Consent, Plan, PlanChange, Recommendation } from '../api/types'
import ErrorNotice from '../components/ErrorNotice'
import RuntimeBadge from '../components/RuntimeBadge'

type Props = {
  hostId: string
  recommendation: Recommendation
  candidate: Candidate
  onConsented: (plan: Plan, consent: Consent) => void
  onRediagnose: () => void
  /** The setting auto-tuning just measured as fastest; without it a remembered result for the flow's purpose applies. */
  setting?: ChatSetting | null
  onBack: () => void
}

const REMEMBERED_REFUSED = '기억한 초안 설정을 지금은 쓸 수 없어 추천 기본 설정으로 진행합니다'

const kinds: Record<PlanChange['kind'], string> = { package: '런타임 패키지', image: '컨테이너 이미지', model: '모델 파일', configuration: '실행 설정' }
const privileges: Record<PlanChange['privilege'], string> = { user: '사용자 권한', administrator: '관리자 권한 필요' }

function Row({ label, children }: { label: string; children: ReactNode }) {
  return <div className="info-row"><span>{label}</span><strong>{children}</strong></div>
}

// Sizes are the plan's own: a package change's download_bytes/installed_bytes already include the
// runtime's extra artifacts (Python wheels, CUDA runtime); the wheel row is only a breakdown.
export function Change({ change }: { change: PlanChange }) {
  const runtime = change.runtime
  const model = change.model
  const wheels = runtime ? pythonWheels(runtime) : null
  const files = model ? modelFiles(model) : null
  return <div className="plan-change">
    <h4>{kinds[change.kind]} · {change.name} {change.version}</h4>
    <p className="description">{change.description}</p>
    <Row label="다운로드 용량">{formatBytes(change.download_bytes)}</Row>
    <Row label="필요한 권한">{privileges[change.privilege]}</Row>
    {runtime && wheels && <>
      <Row label="실행 백엔드"><RuntimeBadge runtime={runtime} /> {backendLabels[runtime.backend]}{runtime.accelerator?.device ? ` · 장치 ${runtime.accelerator.device}` : ''}</Row>
      {wheels.count > 0 && <Row label="Python 휠 (포함)">{wheels.count}개 · {formatBytes(wheels.bytes)}</Row>}
      <Row label="설치 후 용량">{formatBytes(change.installed_bytes ?? runtime.installed_bytes)}</Row>
      <Row label="런타임 라이선스">{runtime.license}</Row>
    </>}
    {model && files && <>
      <Row label="모델 형식">{model.format.toUpperCase()} · {formatBytes(model.size_bytes)}</Row>
      {model.files?.length ? <Row label="모델 구성 파일">{files.count}개 · 합계 {formatBytes(files.bytes)}</Row> : null}
      <Row label="모델 라이선스">{model.license}</Row>
      <Row label="모델 고정 버전">{model.revision}</Row>
    </>}
  </div>
}

export default function PlanPage({ hostId, recommendation, candidate, setting = null, onConsented, onRediagnose, onBack }: Props) {
  const [plan, setPlan] = useState<Plan | null>(null)
  const [planError, setPlanError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
  const [agreed, setAgreed] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [consentError, setConsentError] = useState<unknown>(null)
  const [remembered] = useState(() => setting ? null : readTuning(hostId, candidate, flowPurpose(recommendation)))
  const [refused, setRefused] = useState(false)
  const applied = setting ?? (remembered && !refused ? rememberedSetting(candidate, remembered) : null)
  const speculative = applied?.speculative ?? 'default'
  const draftTokens = applied?.draftTokens ?? null

  useEffect(() => {
    const controller = new AbortController()
    api.generatePlan(hostId, recommendation.recommendation_id, candidate.candidate_id, controller.signal, speculative, draftTokens)
      .then(setPlan, error => {
        if (controller.signal.aborted) return
        // A remembered draft the server no longer leases: plan the recommendation's own setting instead.
        if (!setting && remembered && !refused && isDraftRefusal(error)) setRefused(true)
        else setPlanError(error)
      })
    return () => controller.abort()
  }, [hostId, recommendation.recommendation_id, candidate.candidate_id, speculative, draftTokens, setting, remembered, refused, attempt])

  async function consent() {
    if (!plan || !agreed) return
    setSubmitting(true)
    setConsentError(null)
    try {
      onConsented(plan, await api.createConsent(plan))
    } catch (error) {
      setConsentError(error)
    } finally {
      setSubmitting(false)
    }
  }

  const total = plan?.changes.reduce((sum, change) => sum + (change.download_bytes ?? 0), 0) ?? 0
  const { configuration } = candidate
  return <section className="plan-page">
    <p className="page-description">이 PC에 내려받아 설치할 항목입니다. 내용을 확인하고 동의하면 다음 단계에서 작업을 실행할 수 있습니다.</p>

    <section className="card">
      <h3>1. 선택한 후보</h3>
      <Row label="모델">{configuration.model_id}</Row>
      <Row label="실행 장치"><RuntimeBadge runtime={candidate.runtime} /> {deviceLabel(candidate.runtime)}</Row>
      <Row label="런타임 프로필">{candidate.runtime.profile_id}</Row>
      <Row label="실행 엔진">{configuration.backend} {configuration.backend_version}</Row>
      <Row label="양자화">{configuration.quantization ?? '적용 안 함'}</Row>
      <Row label="문맥 길이">{configuration.context_length.toLocaleString('ko-KR')} 토큰</Row>
      <Row label="예상 메모리">{formatBytes(candidate.estimated_memory_bytes)}</Row>
      {setting && <Row label={`자동 튜닝에서 고른 설정(${tunePurposeLabels[setting.purpose]})`}>{tuneLabel({ engine: candidate.runtime.backend, candidate, draftTokens: setting.draftTokens,
        draft: setting.speculative === 'probe' || (setting.speculative === 'default' && candidate.speculative != null) }, plan)}</Row>}
      {remembered && !refused && <p className="notice" role="status">자동 튜닝 기록 적용({tunePurposeLabels[remembered.purpose]}) · {remembered.label} · {formatSpeed(remembered.speed)} tok/s · 문맥 {remembered.context.toLocaleString('ko-KR')}에서 측정</p>}
      {refused && <p className="notice" role="status">{REMEMBERED_REFUSED}</p>}
    </section>

    <section className="card" aria-label="설치 계획">
      <h3>2. 설치 계획</h3>
      {!plan && planError === null && <p className="notice" role="status">서버에서 설치 계획을 만들고 있습니다…</p>}
      {planError !== null && <ErrorNotice error={planError} title="설치 계획을 만들지 못했습니다." onRetry={() => { setPlanError(null); setAttempt(value => value + 1) }}>
        {needsFreshReport(planError) && <button type="button" className="confirm-button" onClick={onRediagnose}>하드웨어 다시 진단</button>}
      </ErrorNotice>}
      {plan && <>
        {plan.changes.map((change, index) => <Change key={index} change={change} />)}
        <Row label="총 다운로드 용량">{formatBytes(total)}</Row>
        <Row label="계획 버전">v{plan.version}</Row>
        <Row label="계획 식별값">{plan.plan_id}</Row>
        <Row label="계획 digest"><code>{plan.digest}</code></Row>
        <Row label="계획 유효기간">{formatTime(plan.expires_at)}까지</Row>
        <p className="notice">파일은 에이전트의 작업 폴더에만 내려받으며, 고정된 주소와 SHA-256 checksum이 일치할 때만 사용합니다. 시스템 설정은 바꾸지 않습니다.</p>
      </>}
    </section>

    <section className="card">
      <h3>3. 설치 및 실행 동의</h3>
      <label className="checkbox-row">
        <input type="checkbox" checked={agreed} disabled={!plan} onChange={event => { setAgreed(event.target.checked); setConsentError(null) }} />
        <span>위 설치 계획(다운로드 항목과 용량)을 확인했고, 이 PC에서 내려받아 실행하는 것에 동의합니다.</span>
      </label>
      <div className="button-group">
        <button type="button" className="cancel-button" onClick={onBack}>취소</button>
        <button type="button" className="confirm-button" disabled={!plan || !agreed || submitting} onClick={() => void consent()}>{submitting ? '동의 기록 중…' : '동의하고 계속'}</button>
      </div>
      {consentError !== null && <ErrorNotice error={consentError} title="동의를 기록하지 못했습니다." onRetry={() => void consent()} />}
    </section>
  </section>
}
