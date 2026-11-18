import { useWorkloadAvailability } from '../api/availability'
import type { Workload } from '../api/types'
import type { Preferences } from '../types/preferences'
import { purposeLabels } from '../types/preferences'
import ChoiceStep from './ChoiceStep'
import ErrorNotice from './ErrorNotice'

export default function WorkloadStep({ hostId, reportId, preferences, onChange, onBack, onNext }: {
  hostId: string; reportId: string; preferences: Preferences; onChange: (value: Preferences) => void; onBack: () => void; onNext: () => void
}) {
  const { value, error, retry } = useWorkloadAvailability(hostId, reportId)
  const options = [
    { value: 'inference', title: '모델 대화', description: '모델을 띄워 두고 계속 대화합니다. 답변 하나만 받는 구동 확인도 선택할 수 있습니다.' },
    ...(value?.training.lora.available ? [{ value: 'lora', title: 'LoRA 학습', description: `이 진단에서 실측 지원 후보 ${value.training.lora.candidate_count}개가 확인됐습니다. 고정 데이터셋이 필요합니다.` }] : []),
    ...(value?.training.qlora.available ? [{ value: 'qlora', title: 'QLoRA 학습', description: `이 진단에서 실측 지원 후보 ${value.training.qlora.candidate_count}개가 확인됐습니다. 고정 데이터셋이 필요합니다.` }] : []),
  ]
  const selected = options.some(option => option.value === preferences.workload) ? preferences.workload : ''
  return <>
    <div className="form-field"><label htmlFor="model-purpose">모델 사용 목적</label><select id="model-purpose" value={preferences.purpose ?? 'chat'} onChange={event => onChange({ ...preferences, purpose: event.target.value as Preferences['purpose'] })}>{Object.entries(purposeLabels).map(([purpose, label]) => <option key={purpose} value={purpose}>{label}</option>)}</select><p className="field-help">대화는 한국어와 일반 대화 벤치마크를 함께 참고합니다.</p></div>
    {!value && error === null && <p role="status">이 PC의 학습 실측 지원·메모리·런타임을 확인하고 있습니다…</p>}
    {error !== null && <ErrorNotice error={error} title="학습 가능 여부를 확인하지 못했습니다. 확인 전에는 학습을 선택할 수 없습니다." onRetry={retry} />}
    {value && <section className="notice" aria-label="이 PC의 학습 가능 여부"><h2>이 PC의 학습 가능 여부</h2>{(['lora', 'qlora'] as const).map(workload => <p key={workload}>{workload === 'lora' ? 'LoRA' : 'QLoRA'}: {value.training[workload].available ? '선택 가능' : '현재 선택 불가'} · {value.training[workload].detail}{value.training[workload].reason && <> (<code>{value.training[workload].reason}</code>)</>}</p>)}<p>미측정·메모리 부족·런타임 미지원은 서로 다른 사유이며, 이 장비에서 원천적으로 학습이 불가능하다는 뜻은 아닙니다.</p></section>}
    <ChoiceStep name="workload" title="어떤 작업을 하고 싶으세요?" description="계속 대화하기가 기본입니다. 학습은 현재 진단에 맞는 실측 지원 후보가 있을 때만 선택할 수 있습니다." value={selected} onChange={workload => onChange({ ...preferences, workload: workload as Workload })} onBack={onBack} onNext={() => { if (selected) onNext() }} options={options} />
    {value && <p className="field-help" aria-label="런타임 에이전트 기능">{value.local_agent.connected ? '런타임 에이전트 연결됨' : '런타임 에이전트 연결 안 됨'} · {value.local_agent.detail} 대화 가능 표시는 연결과 실행 런타임 조건이며 모델이 이미 로드됐다는 뜻은 아닙니다. 로컬 파일·셸 도구: 연결 안 됨.</p>}
  </>
}
