export type Option = { value: string; title: string; description: string }
export default function ChoiceStep({ title, description, name, options, value, onChange, onBack, onNext }: {
  title: string; description: string; name: string; options: Option[]; value: string
  onChange: (value: string) => void; onBack: () => void; onNext: () => void
}) {
  return <section className={`choice-step choice-${name}`}>
    <p className="page-description">{description}</p>
    <fieldset className="choice-group"><legend className="sr-only">{title}</legend>{options.map(option => <label className={`choice-card ${value === option.value ? 'is-selected' : ''}`} key={option.value}>
      <input type="radio" name={name} value={option.value} checked={value === option.value} onChange={() => onChange(option.value)} />
      <span className="choice-content"><strong>{option.title}</strong><span>{option.description}</span></span><span className="choice-check">{value === option.value ? '✓ 선택됨' : '선택'}</span>
    </label>)}</fieldset>
    <p className="sr-only">키보드의 Tab으로 선택 영역에 이동하고 방향키로 항목을 바꿀 수 있습니다.</p>
    <div className="wizard-actions"><button type="button" onClick={onBack}>← 이전</button><button type="button" className="confirm-button" disabled={!value} onClick={onNext}>다음 →</button></div>
  </section>
}
