import type { HardwareInfo } from '../types/hardware'
import type { Preferences } from '../types/preferences'
import { experienceLabels, workloadLabels, priorityLabels } from '../types/preferences'
export default function ReviewPage({ hardware, preferences, onEdit, onNext }: { hardware: HardwareInfo; preferences: Preferences; onEdit: (step: number) => void; onNext: () => void }) {
  const unknown = '확인되지 않음'
  const fields = [
    ['CPU', hardware.cpu.trim() || unknown], ['GPU', hardware.gpu.trim() || unknown],
    ['RAM', hardware.ram ? `${hardware.ram} GB` : unknown],
    ['GPU 정보', { complete: '전체 확인', partial: '일부 확인', unknown }[hardware.gpuStatus]],
    ['메모리 구성', { shared: 'CPU·GPU 공유 메모리', dedicated: '별도 GPU 메모리', unknown }[hardware.memoryType]],
    ...(hardware.memoryType === 'shared' ? [['공유 메모리', hardware.sharedMemoryGb ? `${hardware.sharedMemoryGb} GB` : unknown]] : []),
    ['관찰 환경', { host: '실제 컴퓨터', guest: '가상 실행 환경', unknown }[hardware.environment]],
  ]
  return <section className="review-page"><p className="page-description">입력한 내용을 살펴보고, 필요한 항목만 수정하세요.</p><div className="review-grid">
    <section className="review-section"><div className="section-title"><h2>하드웨어</h2><button type="button" onClick={() => onEdit(0)}>하드웨어 수정</button></div><dl className="summary-list">{fields.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl><p className="field-help">직접 입력하거나 예제에서 선택한 정보입니다. 실제 진단으로 검증되지 않았으며, 공유 메모리는 중복 합산하지 않습니다.</p></section>
    <section className="review-section"><h2>추천 설정</h2><dl className="summary-list">{[
      ['사용 경험', preferences.experience ? experienceLabels[preferences.experience] : unknown, 1],
      ['사용 목적', preferences.workload ? workloadLabels[preferences.workload] : unknown, 2],
      ['추천 우선순위', preferences.priority ? priorityLabels[preferences.priority] : unknown, 3],
    ].map(([label, value, step]) => <div key={label}><dt>{label}</dt><dd>{value}</dd><button type="button" aria-label={`${label} 수정`} onClick={() => onEdit(Number(step))}>수정</button></div>)}</dl></section>
    </div><p className="review-note">다음 화면은 예시 결과입니다. 입력값에 맞춘 실제 추천은 아직 제공되지 않습니다.</p>
    <div className="wizard-actions"><button type="button" onClick={() => onEdit(3)}>← 이전</button><button type="button" className="confirm-button" onClick={onNext}>추천 결과 보기 →</button></div>
  </section>
}
