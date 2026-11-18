import { summarizeReport } from '../api/format'
import type { HardwareReport } from '../api/types'
import type { Preferences } from '../types/preferences'
import { experienceLabels, workloadLabels, priorityLabels, purposeLabels, MIN_CONTEXT_TOKENS } from '../types/preferences'
import { STEP } from '../types/steps'

export default function ReviewPage({ hostName, report, preferences, onEdit, onNext }: { hostName: string; report: HardwareReport; preferences: Preferences; onEdit: (step: number) => void; onNext: () => void }) {
  const unknown = '확인되지 않음'
  const summary = summarizeReport(report)
  const fields = [
    ['PC', hostName], ['운영체제', summary.system], ['CPU', summary.cpu],
    ['GPU', summary.gpus.map(gpu => gpu.name).join(', ') || (summary.gpuStatus === 'complete' ? '감지된 GPU 없음' : unknown)],
    ['RAM', `${summary.ram} (사용 가능 ${summary.ramAvailable})`],
    ...summary.storage.map(volume => [volume.label, volume.value]),
  ]
  return <section className="review-page"><p className="page-description">입력한 내용을 살펴보고, 필요한 항목만 수정하세요.</p><div className="review-grid">
    <section className="review-section"><div className="section-title"><h2>하드웨어</h2><button type="button" onClick={() => onEdit(STEP.hardware)}>다시 진단</button></div><dl className="summary-list">{fields.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl><p className="field-help">에이전트가 이 PC에서 관측한 진단 결과입니다. 공유 메모리는 중복 합산하지 않습니다.</p></section>
    <section className="review-section"><h2>추천 설정</h2><dl className="summary-list">{[
      ['사용 경험', preferences.experience ? experienceLabels[preferences.experience] : unknown, STEP.experience],
      ['작업 유형', preferences.workload ? workloadLabels[preferences.workload] : unknown, STEP.workload],
      ['사용 목적', purposeLabels[preferences.purpose ?? 'chat_ko'], STEP.workload],
      ['추천 우선순위', preferences.priority ? priorityLabels[preferences.priority] : unknown, STEP.priority],
    ].map(([label, value, step]) => <div key={label}><dt>{label}</dt><dd>{value}</dd><button type="button" aria-label={`${label} 수정`} onClick={() => onEdit(Number(step))}>수정</button></div>)}
      <div><dt>{preferences.workload === 'lora' || preferences.workload === 'qlora' ? '학습 후보 최소 시퀀스' : '최소 문맥 길이'}</dt><dd>{(preferences.workload === 'lora' || preferences.workload === 'qlora' ? 256 : MIN_CONTEXT_TOKENS).toLocaleString('ko-KR')} 토큰</dd></div>
    </dl></section>
    </div><p className="review-note">다음 화면에서 서버가 이 PC의 진단 결과와 선택한 기준으로 실행 가능한 모델을 추천합니다.</p>
    <div className="wizard-actions"><button type="button" onClick={() => onEdit(STEP.priority)}>← 이전</button><button type="button" className="confirm-button" onClick={onNext}>추천 결과 보기 →</button></div>
  </section>
}
