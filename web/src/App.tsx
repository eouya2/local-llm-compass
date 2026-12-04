import { useEffect, useRef, useState } from 'react'
import ConnectPage from './pages/ConnectPage'
import HardwarePage from './pages/HardwarePage'
import type { Diagnosis } from './pages/HardwarePage'
import RecommendationPage from './pages/RecommendationPage'
import TuningPage from './pages/TuningPage'
import type { StoredRecommendation } from './pages/RecommendationPage'
import ReviewPage from './pages/ReviewPage'
import PlanPage from './pages/PlanPage'
import JobPage from './pages/JobPage'
import ManualPreview from './components/ManualPreview'
import GuidePage from './pages/GuidePage'
import HistoryPage from './pages/HistoryPage'
import type { Rerun } from './pages/HistoryPage'
import ChoiceStep from './components/ChoiceStep'
import WorkloadStep from './components/WorkloadStep'
import type { Candidate, Consent, Host, Plan } from './api/types'
import type { ChatSetting } from './api/tuning'
import { isJobId } from './api/client'
import type { Preferences } from './types/preferences'
import { recommendationRequestKey } from './types/preferences'
import { STEP } from './types/steps'
import './App.css'

const pageTitles = ['이 PC를 연결해 주세요', '하드웨어 진단', '로컬 모델을 사용해 보셨나요?', '어떤 작업을 하고 싶으세요?', '가장 중요한 기준은 무엇인가요?', '입력 정보를 확인해 주세요', '추천 결과', '설치 계획을 확인해 주세요', '작업 실행']
const steps = ['PC 연결', '하드웨어 진단', '사용 경험', '사용 목적', '추천 우선순위', '입력 정보 확인', '추천 결과', '설치 계획·동의', '작업 실행']
const last = steps.length - 1

function App() {
  const [initialRoute] = useState(() => new URLSearchParams(window.location.search))
  const [view, setView] = useState<'flow' | 'guide' | 'history' | 'preview'>(() => isJobId(initialRoute.get('job')) ? 'history' : initialRoute.get('view') === 'guide' ? 'guide' : initialRoute.get('view') === 'history' ? 'history' : initialRoute.get('view') === 'preview' ? 'preview' : 'flow')
  const [selectedJob, setSelectedJob] = useState<string | null>(() => { const value = initialRoute.get('job'); return isJobId(value) ? value : null })
  const [page, setPage] = useState<number>(STEP.connect)
  const title = useRef<HTMLHeadingElement>(null)
  const [preferences, setPreferences] = useState<Preferences>({ experience: '', workload: '', priority: '' })
  const [host, setHost] = useState<Host | null>(null)
  const [diagnosis, setDiagnosis] = useState<Diagnosis | null>(null)
  const [recommendation, setRecommendation] = useState<StoredRecommendation | null>(null)
  const [candidate, setCandidate] = useState<Candidate | null>(null)
  // Auto-tuning: the candidate being measured, and the setting it found fastest for the chat it starts.
  const [tuning, setTuning] = useState<Candidate | null>(null)
  const [setting, setSetting] = useState<ChatSetting | null>(null)
  const [approval, setApproval] = useState<{ plan: Plan; consent: Consent } | null>(null)
  useEffect(() => { title.current?.focus() }, [page, view])
  useEffect(() => {
    const query = new URLSearchParams()
    if (selectedJob) query.set('job', selectedJob)
    if (view !== 'flow') query.set('view', view)
    window.history.replaceState(null, '', `${window.location.pathname}${query.size ? `?${query}` : ''}${window.location.hash}`)
  }, [view, selectedJob])
  const next = () => setPage(current => Math.min(last, current + 1))
  const back = () => setPage(current => Math.max(0, current - 1))

  function resetFrom(diagnosisToo: boolean) {
    if (diagnosisToo) setDiagnosis(null)
    setRecommendation(null)
    setCandidate(null)
    setTuning(null)
    setApproval(null)
  }
  function connected(value: Host) {
    if (value.host_id !== host?.host_id) resetFrom(true)
    setHost(value)
  }
  function diagnosed(value: Diagnosis) {
    resetFrom(false)
    setDiagnosis(value)
  }
  function choose(value: Candidate, tuned: ChatSetting | null = null) {
    setCandidate(value)
    setSetting(tuned)
    setTuning(null)
    setApproval(null)
    setPage(STEP.plan)
  }

  function rerun(value: Rerun) {
    setHost(value.host)
    setDiagnosis(value.diagnosis)
    setPreferences(current => ({ ...current, workload: value.recommendation.input.workload, priority: value.recommendation.input.priority, purpose: value.recommendation.input.purpose === 'chat_ko' ? 'chat' : value.recommendation.input.purpose, live_search: value.recommendation.input.live_search }))
    setRecommendation({ request: recommendationRequestKey(value.recommendation.input), value: value.recommendation })
    setCandidate(value.candidate)
    setSetting(null)
    setTuning(null)
    setApproval(null)
    setPage(value.candidate ? STEP.plan : STEP.recommendation)
    setSelectedJob(null)
    setView('flow')
  }

  return <div className="app-shell">
    <a className="skip-link" href="#flow-title">본문으로 건너뛰기</a>
    <header className="topbar"><a className="brand" href="#flow-title" onClick={() => setView('flow')}>Local LLM Compass</a><nav className="app-nav" aria-label="주 메뉴"><button type="button" aria-current={view === 'flow' ? 'page' : undefined} onClick={() => setView('flow')}>기본 여정</button><button type="button" aria-current={view === 'guide' ? 'page' : undefined} onClick={() => setView('guide')}>한국어 가이드북</button><button type="button" aria-current={view === 'history' ? 'page' : undefined} onClick={() => setView('history')}>작업 이력</button></nav>{host && <span className="topbar-host">{host.name} · {host.connection === 'online' ? '연결됨' : '연결 확인 필요'}</span>}</header>
    <div className="workspace-layout"><aside className="sidebar"><p className="sidebar-label">나의 실행 환경</p><nav aria-label="진행 단계"><ol className="step-list">{steps.map((step, index) => <li key={step} aria-current={index === page ? 'step' : undefined}><span className="step-number" aria-hidden="true">{index < page ? '✓' : String(index + 1).padStart(2, '0')}</span><span>{step}</span><span className="sr-only">{index === page ? '현재 단계' : index < page ? '이전 단계' : '이후 단계'}</span></li>)}</ol></nav></aside>
      <div className="workspace-content"><header className="flow-header"><div className="section-title"><h1 id="flow-title" tabIndex={-1} ref={title}>{view === 'guide' ? '한국어 가이드북' : view === 'history' ? '작업 이력' : view === 'preview' ? '사양 입력 미리보기' : page === STEP.recommendation && tuning ? '자동 튜닝' : pageTitles[page]}</h1>{view === 'flow' && <span className="step-count">{page + 1} / {steps.length}</span>}</div></header>
        <div className={`flow-body flow-step-${page}`} role={view === 'flow' ? 'main' : undefined} hidden={view !== 'flow'}>
          {page === STEP.connect && <ConnectPage host={host} onConnected={connected} onNext={next} onPreview={() => setView('preview')} />}
          {page === STEP.hardware && host && <HardwarePage hostId={host.host_id} diagnosis={diagnosis} onDiagnosed={diagnosed} onBack={back} onNext={next} />}
          {page === STEP.experience && <ChoiceStep name="experience" title="로컬 모델을 사용해 보셨나요?" description="익숙한 정도를 알려주세요. 잘 모르셔도 괜찮습니다." value={preferences.experience} onChange={value => setPreferences({ ...preferences, experience: value as Preferences['experience'] })} onBack={back} onNext={next} options={[
            { value: 'beginner', title: '처음 사용', description: '모델 실행과 학습이 아직 낯설어요.' },
            { value: 'experienced', title: '사용 경험 있음', description: '로컬 모델을 실행하거나 학습해 봤어요.' },
            { value: 'unknown', title: '현재 확인하기 어려움', description: '잘 모르겠어요. 이대로 진행할게요.' },
          ]} />}
          {page === STEP.workload && host && diagnosis && <WorkloadStep hostId={host.host_id} reportId={diagnosis.reportId} preferences={preferences} onChange={setPreferences} onBack={back} onNext={next} />}
          {page === STEP.priority && <ChoiceStep name="priority" title="무엇을 가장 중요하게 생각하세요?" description="우선할 기준 하나를 골라 주세요." value={preferences.priority} onChange={value => setPreferences({ ...preferences, priority: value as Preferences['priority'] })} onBack={back} onNext={next} options={[
            { value: 'quality', title: '품질', description: '더 좋은 결과를 우선하고 싶어요.' },
            { value: 'speed', title: '속도', description: '빠르게 응답받고 싶어요.' },
            { value: 'memory', title: '메모리 절약', description: '내 PC의 메모리 부담을 줄이고 싶어요.' },
          ]} />}
          {page === STEP.review && host && diagnosis && <ReviewPage hostName={host.name} report={diagnosis.report} preferences={preferences} onEdit={setPage} onNext={next} />}
          {page === STEP.recommendation && host && diagnosis && !tuning && <RecommendationPage hostId={host.host_id} reportId={diagnosis.reportId} report={diagnosis.report} preferences={preferences} recommendation={recommendation}
            onRecommendation={setRecommendation} onTaskChange={workload => setPreferences({ ...preferences, workload })} onChoose={choose} onTune={setTuning} onCatalogChanged={() => resetFrom(false)}
            onRediagnose={() => setPage(STEP.hardware)} onBack={back} />}
          {page === STEP.recommendation && host && recommendation && tuning && <TuningPage key={tuning.candidate_id} hostId={host.host_id} recommendation={recommendation.value} candidate={tuning}
            onChat={choose} onRediagnose={() => { setTuning(null); setPage(STEP.hardware) }} onBack={() => setTuning(null)} />}
          {page === STEP.plan && host && recommendation && candidate && <PlanPage key={`${candidate.candidate_id}|${setting ? `${setting.speculative}|${setting.draftTokens}|${setting.purpose}` : ''}`} hostId={host.host_id} recommendation={recommendation.value} candidate={candidate} setting={setting}
            onConsented={(plan, consent) => { setApproval({ plan, consent }); setPage(STEP.job) }} onRediagnose={() => setPage(STEP.hardware)} onBack={back} />}
          {page === STEP.job && host && recommendation && candidate && approval && <JobPage hostId={host.host_id} recommendation={recommendation.value} candidate={candidate}
            plan={approval.plan} consent={approval.consent} onCreated={setSelectedJob} onChangeCandidate={() => setPage(STEP.recommendation)} onRediagnose={() => setPage(STEP.hardware)} />}
        </div>
        {view === 'guide' && <main className="flow-body"><GuidePage candidate={candidate} report={diagnosis?.report ?? null} plan={approval?.plan ?? null} onBack={() => setView('flow')} /></main>}
        {view === 'history' && <main className="flow-body"><HistoryPage selectedJobId={selectedJob} onSelect={setSelectedJob} onRerun={rerun} onBack={() => setView('flow')} /></main>}
        {/* Agent-less preview: user-reported specs only, no diagnosis, plan, consent or execution path. */}
        {view === 'preview' && <main className="flow-body"><section aria-label="에이전트 없이 미리보기">
          <p className="page-description">입력한 사양은 사용자 보고값이며 관측값이 아닙니다. 설치·실행은 에이전트를 연결하고 하드웨어 진단을 마친 뒤 기본 여정에서만 할 수 있습니다.</p>
          <ManualPreview initiallyOpen />
          <div className="wizard-actions"><button type="button" onClick={() => setView('flow')}>← PC 연결로 돌아가기</button></div>
        </section></main>}
      </div>
    </div>
  </div>
}
export default App
