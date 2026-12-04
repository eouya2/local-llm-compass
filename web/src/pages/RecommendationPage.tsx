import { Fragment, useEffect, useMemo, useState } from 'react'
import { api } from '../api/client'
import { useWorkloadAvailability } from '../api/availability'
import { needsFreshReport } from '../api/errors'
import { deviceLabel, formatBytes, formatTime, formatTokensPerSecond } from '../api/format'
import type { Candidate, Dataset, DatasetRecord, HardwareReport, Priority, Recommendation, Workload } from '../api/types'
import ErrorNotice from '../components/ErrorNotice'
import EvidenceBadges from '../components/EvidenceBadges'
import ModelDiscovery from '../components/ModelDiscovery'
import RuntimeBadge from '../components/RuntimeBadge'
import ModelEvidence from '../components/ModelEvidence'
import type { Preferences } from '../types/preferences'
import { experienceLabels, priorityLabels, purposeLabels, MIN_CONTEXT_TOKENS, recommendationRequestKey } from '../types/preferences'
import './RecommendationPage.css'

const tasks: [Workload, string][] = [['inference', '모델 대화'], ['lora', 'LoRA'], ['qlora', 'QLoRA']]
const labels = { ready: '추천 준비됨', needs_information: '추가 정보 필요', no_candidates: '조건에 맞는 후보 없음' }
const confidence = { low: '낮음', medium: '보통', high: '높음', unknown: '미확인' }
const validation = { PASSED: '실행 검증 통과', FAILED: '실행 검증 실패', NOT_TESTED: '실행 미검증' }
const memoryNotes = { measured: '실측 근거 기반 예상치', estimated: '추정치 · 이 설정의 실측값 아님' }
const fieldLabels: Record<string, string> = {
  available_bytes: '실행 환경의 가용 메모리', reserved_bytes: '시스템 예약 메모리', memory_reservation_policy: '메모리 예약 정책',
  dataset: '학습 데이터셋', dataset_revision: '학습 데이터 버전', model_revision: '모델 고정 버전', license: '라이선스',
  addressable_memory_limit_bytes: 'GPU 메모리 할당 한도', runtime_id: '실행 환경', device_id: '실행 장치', memory_pool_id: '메모리 영역',
  platform: '플랫폼 정보', cpu_model: 'CPU 모델', report_id: '하드웨어 진단 결과',
  os: '운영체제', architecture: 'CPU 아키텍처', ram_total_bytes: '총 RAM',
  quality_rank: '후보별 품질 순위 근거', speed_rank: '후보별 속도 순위 근거',
}

function Values({ rows }: { rows: (string | number)[][] }) {
  return <dl className="rec-values">{rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
}
function Settings({ candidate }: { candidate: Candidate }) {
  const { configuration, runtime } = candidate
  return <><Values rows={[
    ['실행 장치', deviceLabel(runtime)], ['런타임 프로필', runtime.profile_id],
    ['실행 엔진', `${configuration.backend} ${configuration.backend_version}`], ['양자화', configuration.quantization ?? '적용 안 함'],
    ['문맥 길이', `${configuration.context_length.toLocaleString('ko-KR')} 토큰`], ['배치 크기', configuration.batch_size],
  ]} />{configuration.training && <Values rows={[['학습 반복 수 (iterations)', configuration.training.iters], ['LoRA rank', configuration.training.lora_rank], ['학습 레이어 수', configuration.training.num_layers], ['학습 최대 시퀀스', configuration.training.max_seq_length]]} />}<ModelEvidence candidate={candidate} /></>
}
function ModelDetails({ candidate }: { candidate: Candidate }) {
  return <details className="model-details"><summary>모델·설정 세부 정보</summary><Values rows={[
    ['모델 고정 버전', candidate.configuration.model_revision], ['설정 버전', candidate.configuration.schema_version],
    ['작업 유형', candidate.configuration.workload], ['후보 식별값', candidate.candidate_id],
  ]} /></details>
}
// Measured on this host by its latest succeeded job with the same model, backend and context.
function ObservedSpeed({ candidate }: { candidate: Candidate }) {
  const observed = candidate.observed_performance
  if (!observed || candidate.configuration.workload !== 'inference') return null
  return <p className="observed-speed">이 PC 실측 {formatTokensPerSecond(observed.generation_tokens_per_second)} tok/s <small>({formatTime(observed.measured_at)} 작업 기준)</small></p>
}
// Without onChoose the result is a non-executable preview (manual snapshot): no plan, consent or job path.
type Choices = { onChoose?: (candidate: Candidate) => void; onTune?: (candidate: Candidate) => void }
function Best({ candidate, onChoose, onTune }: { candidate: Candidate } & Choices) {
  const tunable = onTune && candidate.configuration.workload === 'inference'
  return <section className="recommended-model" aria-label="가장 적합한 모델">
    <div className="model-overview"><div><p className="model-label">가장 적합한 모델</p><h3>{candidate.configuration.model_id}</h3><p className="model-license"><RuntimeBadge runtime={candidate.runtime} /> {deviceLabel(candidate.runtime)}</p><div className="model-status"><span>지원 조건 충족</span><span>{validation[candidate.execution_validation]}</span></div><EvidenceBadges evidence={candidate.evidence} training={!!candidate.configuration.training} /><ObservedSpeed candidate={candidate} /></div>
      <div className="memory-estimate"><span>예상 메모리</span><strong>{formatBytes(candidate.estimated_memory_bytes)}</strong><small>{candidate.evidence?.memory ? memoryNotes[candidate.evidence.memory] : '추정치 · 실측값 아님'}</small></div>
    </div>
    <div className="recommendation-columns"><section><h4>추천 근거</h4>{candidate.reasons.length ? <ul className="rec-reasons">{candidate.reasons.map((reason, i) => <li key={i}>{reason}</li>)}</ul> : <p className="field-help">서버가 제공한 추천 근거가 없습니다.</p>}<p className="field-help">추정 신뢰도: {confidence[candidate.confidence]}</p></section><section><h4>실행 설정</h4><Settings candidate={candidate} /></section></div>
    <ModelDetails candidate={candidate} />
    {onChoose ? <><div className="rec-execute"><p>설치 계획을 확인한 뒤 동의해야 실행됩니다.</p><div className="button-group">{tunable && <button type="button" onClick={() => onTune(candidate)}>자동 튜닝</button>}<button type="button" className="confirm-button" onClick={() => onChoose(candidate)}>설치 계획 보기</button></div></div>
      {tunable && <p className="field-help">자동 튜닝은 이 모델을 실행 엔진별로, 초안 모델을 붙였을 때와 뗐을 때의 생성 속도를 이 PC에서 직접 재서 가장 빠른 설정을 찾습니다. 파일 목록을 확인하고 동의한 뒤에만 내려받아 실행합니다.</p>}</>
      : <p className="notice">미리보기 후보는 설치·실행할 수 없습니다. 에이전트를 연결하고 하드웨어 진단을 마친 뒤 다시 추천을 받으세요.</p>}
  </section>
}
function Alternatives({ candidates, onChoose, onTune }: { candidates: Candidate[] } & Choices) {
  return <section className="rec-alternatives"><h3>대안 모델</h3>{candidates.length ? <div className="comparison-scroll"><table><caption className="sr-only">추천 순서에 따른 대안 모델 비교</caption><thead><tr><th scope="col">모델</th><th scope="col">실행 장치</th><th scope="col">예상 메모리</th><th scope="col">실행 검증</th><th scope="col"><span className="sr-only">선택</span></th></tr></thead><tbody>{candidates.map((candidate, i) => <Fragment key={candidate.candidate_id}><tr><th scope="row"><h4>대안 {i + 1} · {candidate.configuration.model_id}</h4><EvidenceBadges evidence={candidate.evidence} training={!!candidate.configuration.training} /><ObservedSpeed candidate={candidate} /></th><td><RuntimeBadge runtime={candidate.runtime} /></td><td>{formatBytes(candidate.estimated_memory_bytes)}</td><td>{validation[candidate.execution_validation]}</td><td>{onChoose ? <><button type="button" aria-label={`대안 ${i + 1} 설치 계획 보기`} onClick={() => onChoose(candidate)}>선택</button>{onTune && candidate.configuration.workload === 'inference' && <button type="button" aria-label={`대안 ${i + 1} 자동 튜닝`} onClick={() => onTune(candidate)}>튜닝</button>}</> : '미리보기'}</td></tr><tr><td colSpan={5}><details className="alternative-details"><summary>설정과 추천 근거</summary><Settings candidate={candidate} /><ul>{candidate.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul></details></td></tr></Fragment>)}</tbody></table></div> : <p className="field-help">다른 후보가 없습니다.</p>}</section>
}

export function RecommendationResult({ recommendation, onChoose, onTune, onRediagnose }: { recommendation: Recommendation; onRediagnose?: () => void } & Choices) {
  const [best, ...rest] = recommendation.candidates
  // Per-candidate paths (candidates.<id>.quality_rank) collapse to the field they name.
  const missing = [...new Set(recommendation.missing_fields.map(field => field.split('.').at(-1) ?? field))]
  return <div className="recommendation-result" aria-live="polite">
    {recommendation.live_search && <p className="notice" role="status">실시간 검색: {recommendation.live_search.status === 'completed' ? '완료' : recommendation.live_search.status === 'partial' ? '부분 완료' : recommendation.live_search.status === 'disabled' ? '사용 안 함' : '사용 불가'} · {recommendation.live_search.formats.join(' → ')} {recommendation.live_search.fetched_at && `· ${formatTime(recommendation.live_search.fetched_at)}`}{recommendation.live_search.message && ` · ${recommendation.live_search.message}`}</p>}
    {recommendation.notices?.map((notice, i) => <p className="notice" key={i}>{notice}</p>)}
    {!!recommendation.exclusions?.length && <details className="rec-notes"><summary>제외된 모델과 사유 ({recommendation.exclusions.length})</summary><ul>{recommendation.exclusions.map((item, i) => <li key={i}>{item.model_id ?? item.repo ?? item.backend ?? '후보'}: {({ no_performance_figures: '비교 가능한 성능 수치 없음', training_not_measured: '이 플랫폼·런타임에서 학습 실측 지원 미확인', training_runtime_unavailable: '학습 실행기·고정 런타임 미연결', insufficient_resources: '학습 자원 부족으로 실행 불가 예상' } as Record<string, string>)[item.reason] ?? item.reason} <code>{item.reason}</code>{item.detail && ` · ${item.detail}`}</li>)}</ul></details>}
    <h2 className={recommendation.status === 'ready' ? 'result-status' : 'result-title'}>{labels[recommendation.status]}</h2>
    {recommendation.status === 'ready' && best && <><Best candidate={best} onChoose={onChoose} onTune={onTune} /><Alternatives candidates={rest} onChoose={onChoose} onTune={onTune} /></>}
    {recommendation.status === 'needs_information' && <section className="result-message"><h3>확인할 정보</h3><p>추천에 필요한 정보가 부족합니다. 아래 항목을 확인할 수 없었습니다.</p><ul>{missing.map(field => <li key={field}>{fieldLabels[field] ?? '추가 입력 항목'} <code>{field}</code></li>)}</ul><p className="field-help">미확인은 미지원 판정이 아닙니다. {onRediagnose ? '하드웨어를 다시 진단하거나 작업 유형을 바꿔 보세요.' : '위 항목을 입력하거나 에이전트를 연결해 진단해 보세요.'}</p>{onRediagnose && <button type="button" onClick={onRediagnose}>하드웨어 다시 진단</button>}</section>}
    {recommendation.status === 'no_candidates' && <section className="result-message"><h3>조건에 맞는 후보가 없습니다</h3><p>이 PC의 자원·런타임 지원과 선택한 조건(최소 문맥 {(recommendation.input.min_context_tokens ?? MIN_CONTEXT_TOKENS).toLocaleString('ko-KR')} 토큰)을 모두 만족하는 모델이 없습니다.</p><p className="field-help">모든 하드웨어가 미지원이라는 뜻은 아닙니다. 우선순위나 작업 유형을 바꾸거나, 메모리를 확보한 뒤 다시 진단해 보세요.</p>{onRediagnose && <button type="button" onClick={onRediagnose}>하드웨어 다시 진단</button>}</section>}
    <details className="rec-notes"><summary>결과를 해석할 때 알아둘 점</summary><p>GPU 후보가 먼저, CPU 후보가 그다음입니다. 실시간 검색은 가용 메모리별 모델 규모 구간과 용도·인기·다운로드를 함께 살피며 양자화별 대안을 보존합니다. 제한 표본이며 인기 자체를 품질 점수로 쓰지 않습니다.</p><p>한국어·일반 대화: IFEval·MMLU-PRO·BBH(한국어는 한국어 실측·KMMLU 포함), 코딩: HumanEval·MBPP·LiveCodeBench·BBH, 추론: MATH·GPQA·GSM8K, 문서: IFEval·MUSR·MMLU-PRO를 사용합니다. 자체 실측·리더보드·모델 카드 수치를 표시하되 같은 출처·평가 조건·벤치마크 집합 안에서만 점수를 비교합니다. 비교 불가·미평가 후보는 모델 규모와 양자화를 참고해 배치하며 전역 품질 우열을 보장하지 않습니다. 원본 모델 평가는 해당 양자화 파일의 실측 성능이 아닙니다.</p><p>예상 메모리는 전체 가중치와 캐시를 포함한 추정치이고 실행 검증과 다릅니다. 작은 문맥의 큰 모델도 절충안으로 유지합니다. “실측”은 우리 장비에서 측정한 해당 수치의 근거입니다. “이 PC 실측”은 이 PC의 최근 성공 작업 속도이며 추천 순위에는 영향을 주지 않습니다.</p></details>
    {import.meta.env.DEV && <details className="developer-tools"><summary>개발 정보 · 추천 재현 정보</summary><Values rows={[
      ['추천 식별값', recommendation.recommendation_id], ['진단 결과 식별값', recommendation.input.report_id ?? '-'],
      ['카탈로그 버전', recommendation.catalog_revision], ['알고리즘 버전', recommendation.algorithm_revision], ['응답 상태', recommendation.status],
    ]} /></details>}
  </div>
}

// A recommendation with the request it answers, so revisiting the page with the same inputs reuses it.
export type StoredRecommendation = { request: string; value: Recommendation }

type Props = {
  hostId: string
  reportId: string
  report: HardwareReport
  preferences: Preferences
  recommendation: StoredRecommendation | null
  onRecommendation: (recommendation: StoredRecommendation) => void
  onTaskChange: (task: Workload) => void
  onChoose: (candidate: Candidate) => void
  /** Measure the candidate's engine and draft settings on this PC (inference only). */
  onTune?: (candidate: Candidate) => void
  /** Models were added to the catalog: the stored recommendation is stale. */
  onCatalogChanged: () => void
  onRediagnose: () => void
  onBack: () => void
}

export default function RecommendationPage({ hostId, reportId, report, preferences, recommendation, onRecommendation, onTaskChange, onChoose, onTune, onCatalogChanged, onRediagnose, onBack }: Props) {
  const task: Workload = preferences.workload || 'inference'
  const priority: Priority = preferences.priority || 'quality'
  const [attempt, setAttempt] = useState(0)
  // A failure belongs to the request it came from; changing the inputs starts a clean request.
  const purpose = preferences.purpose ?? 'chat'
  const [liveSearch, setLiveSearch] = useState(recommendation?.value.input.live_search ?? preferences.live_search ?? true)
  const [datasets, setDatasets] = useState<DatasetRecord[] | null>(null)
  const [datasetId, setDatasetId] = useState(recommendation?.value.input.dataset?.dataset_id ?? 'compass-ko-sample-v1')
  const [datasetError, setDatasetError] = useState<unknown>(null)
  const training = task !== 'inference'
  const availability = useWorkloadAvailability(hostId, reportId)
  const trainingAllowed = !training || availability.value?.training[task].available === true
  const selected = datasets?.find(item => item.dataset_id === datasetId)
  const dataset = useMemo<Dataset | null>(() => selected ? Object.fromEntries(Object.entries(selected).filter(([key]) => key !== 'active')) as Dataset : null, [selected])
  useEffect(() => {
    if (!training) return
    const controller = new AbortController()
    api.listDatasets(controller.signal).then(items => setDatasets(items.filter(item => item.active)), error => { if (!controller.signal.aborted) setDatasetError(error) })
    return () => controller.abort()
  }, [training])
  const request = recommendationRequestKey({ host_id: hostId, report_id: reportId, workload: task, priority, purpose, live_search: liveSearch, dataset })
  const requestKey = `${request}|${attempt}`
  const [failure, setFailure] = useState<{ key: string; error: unknown } | null>(null)
  const error = failure?.key === requestKey ? failure.error : null
  const current = recommendation?.request === request ? recommendation.value : null

  const hasCurrent = current !== null
  useEffect(() => {
    if (hasCurrent) return
    if (training && (!dataset || !trainingAllowed)) return
    const controller = new AbortController()
    api.createRecommendation({ host_id: hostId, report_id: reportId, workload: task, priority, purpose, live_search: liveSearch, dataset: training ? dataset : null, min_context_tokens: training ? 256 : MIN_CONTEXT_TOKENS }, controller.signal)
      .then(value => onRecommendation({ request, value }), error => { if (!controller.signal.aborted) setFailure({ key: requestKey, error }) })
    return () => controller.abort()
  }, [hostId, reportId, task, priority, purpose, liveSearch, training, trainingAllowed, dataset, request, requestKey, hasCurrent, onRecommendation])

  return <section className="recommendation-page" aria-label="추천 결과">
    <p className="preference-summary"><span>{preferences.experience ? experienceLabels[preferences.experience] : '경험 미선택'}</span><span>요청 우선순위: {priorityLabels[priority]}</span></p>
    <p className="preference-summary">사용 목적: {purposeLabels[purpose]}</p>
    {training
      ? <p className="field-help">학습은 이 장치 유형에서 고정된 모델·런타임 목록에서 실측 또는 메모리 추정 기반 설정을 추천하며 Hugging Face 실시간 검색을 사용하지 않습니다.</p>
      : <><label><input type="checkbox" checked={liveSearch} onChange={event => setLiveSearch(event.target.checked)} /> 신뢰 게시자 안에서 Hugging Face 실시간 검색 (트렌딩·다운로드순)</label>
        <p className="field-help">검색에는 수 분이 걸릴 수 있습니다. Apple Silicon은 MLX를 먼저 검색합니다. 실시간 인기와 성능은 다른 지표이며, 성능 수치 없는 모델은 제외합니다.</p></>}
    {training && <section className="card"><h3>학습 데이터셋 선택</h3>{datasets === null && !datasetError && <p role="status">데이터셋을 불러오는 중…</p>}{datasetError !== null && <ErrorNotice error={datasetError} title="학습 데이터셋을 불러오지 못했습니다." />}<label htmlFor="training-dataset">데이터셋</label><select id="training-dataset" value={datasetId} onChange={event => setDatasetId(event.target.value)}><option value="">선택해 주세요</option>{datasets?.map(item => <option value={item.dataset_id} key={item.dataset_id}>{item.dataset_id} · {item.license}</option>)}</select>{selected && <><p>버전 <code>{selected.revision}</code> · {selected.license}</p><p className="field-help">샘플은 제품 사실과 응답 형식 학습용입니다. 전후 키워드 적중률은 학습 사실 암기 확인이며 일반 지능 향상을 뜻하지 않습니다. 학습 반복 수·rank·레이어는 선택한 후보의 설정으로 고정됩니다.</p></>}{datasets?.length === 0 && <p>등록된 학습 데이터셋이 없습니다.</p>}</section>}
    <div className="rec-tabs" role="group" aria-label="작업 유형">{tasks.filter(([value]) => value === 'inference' || availability.value?.training[value].available).map(([value, label]) => <button type="button" key={value} aria-pressed={task === value} onClick={() => onTaskChange(value)}>{label}</button>)}</div>
    {availability.error !== null && <ErrorNotice error={availability.error} title="학습 가능 여부를 확인하지 못했습니다. 확인 전에는 학습을 시작할 수 없습니다." onRetry={availability.retry} />}
    {availability.value && <details className="rec-notes"><summary>이 PC의 학습 가능 여부</summary>{(['lora', 'qlora'] as const).map(value => <p key={value}>{value === 'lora' ? 'LoRA' : 'QLoRA'}: {availability.value!.training[value].detail}</p>)}</details>}
    {training && !trainingAllowed && <p className="notice" role="status">{availability.value ? availability.value.training[task].detail : '현재 진단의 학습 가능 여부를 확인하기 전에는 학습 후보를 실행할 수 없습니다.'}</p>}
    {!current && error === null && trainingAllowed && (!training || dataset) && <p className="notice" role="status">이 PC에 맞는 모델을 계산하고 있습니다…</p>}
    {error !== null && <ErrorNotice error={error} title="추천을 받지 못했습니다." onRetry={() => setAttempt(value => value + 1)}>
      {needsFreshReport(error) && <button type="button" className="confirm-button" onClick={onRediagnose}>하드웨어 다시 진단</button>}
    </ErrorNotice>}
    {current && trainingAllowed && <RecommendationResult recommendation={current} onChoose={onChoose} onTune={onTune} onRediagnose={onRediagnose} />}
    <ModelDiscovery report={report} reportId={reportId} onImported={onCatalogChanged} />
    <details className="rec-notes"><summary>Hugging Face 토큰 안내</summary><p>토큰은 선택 사항입니다. <a href="https://huggingface.co/join" target="_blank" rel="noreferrer">회원 가입</a> → Settings → Access Tokens → New token에서 Read 권한 토큰을 만드세요. 서버 .env의 HF_TOKEN에 넣고 서버를 재시작합니다. 이 화면에 토큰을 붙여 넣지 마세요. 접근 제한 모델은 토큰이 있어도 제외합니다. <a href="https://huggingface.co/docs/hub/security-tokens" target="_blank" rel="noreferrer">공식 토큰 안내</a></p></details>
    <div className="wizard-actions"><button type="button" onClick={onBack}>← 입력 정보 확인</button><span className="field-help">후보를 고르면 설치 계획을 확인합니다.</span></div>
  </section>
}
