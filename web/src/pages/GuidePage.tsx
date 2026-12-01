import type { Candidate, HardwareReport, Plan } from '../api/types'
import Guide from '../components/Guide'
import Guidebook from '../components/Guidebook'
import { FAILURES, guideAnchor } from '../guide/content'

type Props = { candidate: Candidate | null; report: HardwareReport | null; plan: Plan | null; onBack: () => void }

export default function GuidePage({ candidate, report, plan, onBack }: Props) {
  return <section className="guide-page">
    <Guidebook />
    <section className="card">
      <h2>내 설정과 작업 오류</h2>
      {candidate
        ? <details className="guide-details"><summary>선택한 후보의 맞춤 가이드</summary>
          <Guide configuration={candidate.configuration} candidate={candidate} plan={plan} report={report} failureCode={null} />
        </details>
        : <details className="guide-details"><summary>실패 코드별 해결 방법</summary>
          <dl className="guide-terms">{FAILURES.map(entry => <div key={entry.code} id={guideAnchor(entry.code)}>
            <dt>{entry.code} · {entry.title}</dt><dd>{entry.cause}<br />조치: {entry.action}</dd>
          </div>)}</dl>
        </details>}
    </section>
    <div className="wizard-actions"><button type="button" onClick={onBack}>← 진행 중이던 단계로</button></div>
  </section>
}
