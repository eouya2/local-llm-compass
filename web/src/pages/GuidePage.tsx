import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { needsFreshReport } from '../api/errors'
import type { Candidate, HardwareReport, Plan, Recommendation } from '../api/types'
import ErrorNotice from '../components/ErrorNotice'
import Guide from '../components/Guide'

type Props = {
  hostId: string
  recommendation: Recommendation
  candidate: Candidate
  report: HardwareReport
  plan: Plan | null
  onPlan: (plan: Plan) => void
  onNext: () => void
  onRediagnose: () => void
  onBack: () => void
}

// The guide is built from the server's installation plan for this candidate (download sizes, draft
// model); the plan step reuses it instead of generating another version.
export default function GuidePage({ hostId, recommendation, candidate, report, plan, onPlan, onNext, onRediagnose, onBack }: Props) {
  const [error, setError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
  const hasPlan = plan !== null
  useEffect(() => {
    if (hasPlan) return
    const controller = new AbortController()
    api.generatePlan(hostId, recommendation.recommendation_id, candidate.candidate_id, controller.signal)
      .then(onPlan, failure => { if (!controller.signal.aborted) setError(failure) })
    return () => controller.abort()
  }, [hostId, recommendation.recommendation_id, candidate.candidate_id, hasPlan, onPlan, attempt])

  return <section className="guide-page">
    <p className="page-description">선택한 후보·이 PC의 진단 결과·서버 설치 계획으로 만든 안내입니다. 무엇이 설치되고 어떻게 실행되는지, 결과를 읽는 법과 오류가 났을 때 할 일을 확인한 뒤 설치 계획에 동의하세요.</p>
    {!plan && error === null && <p className="notice" role="status">설치 계획을 불러와 다운로드 크기를 확인하고 있습니다…</p>}
    {error !== null && <ErrorNotice error={error} title="설치 계획을 불러오지 못해 다운로드 크기 없이 안내합니다." onRetry={() => { setError(null); setAttempt(value => value + 1) }}>
      {needsFreshReport(error) && <button type="button" className="confirm-button" onClick={onRediagnose}>하드웨어 다시 진단</button>}
    </ErrorNotice>}
    <Guide configuration={candidate.configuration} candidate={candidate} plan={plan} report={report} failureCode={null} />
    <div className="wizard-actions"><button type="button" onClick={onBack}>← 추천 결과</button><button type="button" className="confirm-button" onClick={onNext}>설치 계획 확인 →</button></div>
  </section>
}
