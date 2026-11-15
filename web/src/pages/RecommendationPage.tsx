import { Fragment, useState } from 'react'
import { responseFor } from '../data/recommendations'
import type { Scenario } from '../data/recommendations'
import type { Choice, RecommendationResponse, Workload } from '../types/recommendation'
import type { Preferences } from '../types/preferences'
import { experienceLabels, priorityLabels } from '../types/preferences'
import './RecommendationPage.css'

const tasks: [Workload, string][] = [['inference', '추론'], ['lora', 'LoRA'], ['qlora', 'QLoRA']]
const labels = { ready: '추천 준비됨', needs_information: '추가 정보 필요', no_candidates: '조건에 맞는 후보 없음', invalid_request: '잘못된 요청' }
const confidence = { low: '낮음', medium: '보통', high: '높음' }
const fieldLabels: Record<string, string> = { available_bytes: '실행 환경의 가용 메모리', reserved_bytes: '시스템 예약 메모리', dataset_revision: '학습 데이터 버전', model_revision: '모델 고정 버전', license: '라이선스', addressable_memory_limit_bytes: 'GPU 메모리 할당 한도', runtime_id: '실행 환경', device_id: '실행 장치', memory_pool_id: '메모리 영역' }
const fieldName = (value: string) => fieldLabels[value] || '추가 입력 항목'
const bytes = (value: number) => `${value.toLocaleString('ko-KR')} bytes`
const execution = (choice: Choice) => choice.execution_validation === 'NOT_TESTED' ? '실행 미검증' : '실행 검증 통과'
function Values({ rows }: { rows: (string | number)[][] }) {
  return <dl className="rec-values">{rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
}
function Settings({ choice }: { choice: Choice }) {
  return <Values rows={[
    ['실행 방식', { 'cpu-native': 'CPU 직접 실행', 'mlx-native': 'Apple MLX 직접 실행', 'cuda-worker': 'CUDA 작업 실행기' }[choice.runner] || choice.runner],
    ['실행 엔진', `${choice.backend} ${choice.backend_version}`], ['양자화', choice.quantization ?? '적용 안 함'],
    ['문맥 길이', `${choice.context_tokens} 토큰`], ['배치 크기', choice.batch_size],
    ...(choice.training ? [['LoRA 학습 차원', choice.training.lora_rank]] : []),
  ]} />
}
function ModelDetails({ choice }: { choice: Choice }) {
  return <details className="model-details"><summary>모델·설정 세부 정보</summary><Values rows={[
    ['모델 고정 버전', choice.model_revision || '누락'], ['라이선스', choice.license || '누락'],
    ['운영체제', { linux: 'Linux', macos: 'macOS', windows: 'Windows' }[choice.os] || choice.os], ['설정 버전', choice.config_version],
    ...(choice.training ? [['학습 데이터 버전', choice.training.dataset_revision]] : []),
  ]} /></details>
}
function Candidate({ choice }: { choice: Choice }) {
  const missing = !choice.model_revision?.trim() || !choice.license?.trim()
  return <section className="recommended-model" aria-label="가장 적합한 모델">
    <div className="model-overview"><div><p className="model-label">가장 적합한 모델</p><h3>{choice.model_id}</h3><p className="model-license">라이선스 · {choice.license || '누락'}</p><div className="model-status"><span>지원 조건 충족</span><span>{execution(choice)}</span></div></div>
      <div className="memory-estimate"><span>예상 메모리</span><strong>{bytes(choice.estimated_memory_bytes)}</strong><small>추정치 · 실측값 아님</small></div>
    </div>
    {missing && <p className="validation-message" role="alert">모델 고정 버전 또는 라이선스가 누락되어 실행할 수 없습니다.</p>}
    <div className="recommendation-columns"><section><h4>추천 근거</h4><ul className="rec-reasons">{choice.reasons.map((reason, i) => <li key={i}>{reason}</li>)}</ul><p className="field-help">추정 신뢰도: {confidence[choice.confidence]}</p></section><section><h4>실행 설정</h4><Settings choice={choice} /></section></div>
    <ModelDetails choice={choice} />
    <div className="rec-execute"><p id="rec-execution-help">실제 작업 제출은 아직 연결되지 않았습니다.</p><button type="button" className="confirm-button" disabled aria-describedby="rec-execution-help">실행</button></div>
  </section>
}
function Alternatives({ choices }: { choices: Choice[] }) {
  return <section className="rec-alternatives"><h3>대안 모델</h3>{choices.length ? <div className="comparison-scroll"><table><caption className="sr-only">응답 순서에 따른 대안 모델 비교</caption><thead><tr><th scope="col">모델</th><th scope="col">예상 메모리</th><th scope="col">지원·실행 검증</th></tr></thead><tbody>{choices.map((choice, i) => <Fragment key={choice.candidate_id}><tr><th scope="row"><h4>대안 {i + 1} · {choice.model_id}</h4></th><td>{bytes(choice.estimated_memory_bytes)}</td><td>지원 · {execution(choice)}</td></tr><tr><td colSpan={3}><details className="alternative-details"><summary>설정과 추천 근거</summary><Settings choice={choice} /><ul>{choice.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul><p>추정 신뢰도: {confidence[choice.confidence]}</p><ModelDetails choice={choice} /></details></td></tr></Fragment>)}</tbody></table></div> : <p className="field-help">이번 결과에는 대안 모델이 제공되지 않았습니다.</p>}</section>
}
export function RecommendationResult({ response }: { response: RecommendationResponse }) {
  return <div className="recommendation-result" aria-live="polite">
    <h2 className={response.status === 'ready' ? 'result-status' : 'result-title'}>{labels[response.status]}</h2>
    {response.placeholder && <p className="example-notice">테스트용 합성 예시입니다. 입력값·선택 기준을 반영한 실제 추천이 아니며, 설치·실행 승인에 사용할 수 없습니다.</p>}
    {response.status === 'ready' && <><Candidate choice={response.selected} /><Alternatives choices={response.alternatives} /></>}
    {response.status === 'needs_information' && <section className="result-message"><h3>확인할 정보</h3><p>{response.question}</p><ul>{response.missing_fields.map(field => <li key={field}>{fieldName(field)}</li>)}</ul><p className="field-help">미확인은 미지원 판정이 아닙니다. 이전 단계에서 정보를 수정할 수 있습니다.</p></section>}
    {response.status === 'no_candidates' && <section className="result-message"><h3>제외 이유</h3><ul>{response.reasons.map((reason, i) => <li key={i}>{reason}</li>)}</ul><p className="field-help">조건에 맞는 후보가 없다는 뜻이며, 모든 하드웨어가 미지원이라는 뜻은 아닙니다.</p></section>}
    {response.status === 'invalid_request' && <section className="result-message" role="alert"><h3>입력을 수정해 주세요</h3><p>{fieldName(response.field)}: {response.message}</p></section>}
    <details className="rec-notes"><summary>결과를 해석할 때 알아둘 점</summary><p>지원 여부는 계약상 적합한 조합인지, 실행 검증은 실제 실행을 확인했는지를 나타냅니다. 미확인은 판단에 필요한 정보가 부족한 상태이며 미지원과 다릅니다.</p><p>근거 링크·수집 시각·메모리 계산식·가정·오차 범위·여유 폭은 현재 응답에 제공되지 않습니다.</p></details>
    {import.meta.env.DEV && <details className="developer-tools"><summary>개발 정보 · 계약 및 재현 정보</summary><p>BE-05 HTTP 응답이 아닌 REC-07 내부 응답입니다.</p><Values rows={[
      ['계약 버전', response.contract_version], ['보고서 식별값', response.report_id], ['카탈로그 버전', response.catalog_revision], ['알고리즘 버전', response.algorithm_revision], ['응답 상태', response.status],
    ]} />{response.status === 'ready' && <Values rows={[[ '선택 후보 식별값', response.selected.candidate_id ], ['실행 검증 원본', response.selected.execution_validation]]} />}</details>}
  </div>
}
export default function RecommendationPage({ onBack, initialTask = 'inference', onTaskChange, preferences }: { onBack: () => void; initialTask?: Workload; onTaskChange?: (task: Workload) => void; preferences?: Preferences }) {
  const [task, setTask] = useState<Workload>(initialTask)
  const [scenario, setScenario] = useState<Scenario>(initialTask === 'inference' ? 'ready' : initialTask)
  function selectTask(value: Workload) { setTask(value); setScenario(value === 'inference' ? 'ready' : value); onTaskChange?.(value) }
  return <section className="recommendation-page" aria-label="추천 결과">
    {preferences && <p className="preference-summary"><span>{preferences.experience ? experienceLabels[preferences.experience] : '경험 미선택'}</span><span>요청 우선순위: {preferences.priority ? priorityLabels[preferences.priority] : '미선택'}</span></p>}
    <div className="rec-tabs" role="group" aria-label="작업 유형">{tasks.map(([value, label]) => <button type="button" key={value} aria-pressed={task === value} onClick={() => selectTask(value)}>{label}</button>)}</div>
    <RecommendationResult response={responseFor(scenario)} />
    <div className="wizard-actions"><button type="button" onClick={onBack}>← 입력 정보 확인</button><span className="field-help">실제 실행은 준비 중입니다.</span></div>
    {import.meta.env.DEV && <details className="developer-tools"><summary>시연 도구 · 추천 응답 전환</summary><p>예시는 메모리 기준으로 고정됨 · 입력값으로 순위를 계산하지 않습니다.</p><label htmlFor="rec-scenario">예제 응답 상태</label>{' '}<select id="rec-scenario" value={scenario} onChange={event => setScenario(event.target.value as Scenario)}><option value={task === 'inference' ? 'ready' : task}>추천 준비됨</option>{task === 'inference' && <><option value="unknown">추가 정보 필요</option><option value="over-budget">예산 초과</option><option value="invalid">잘못된 요청</option></>}</select></details>}
  </section>
}
