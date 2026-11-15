import { useEffect, useRef, useState } from 'react'
import ConnectPage from './pages/ConnectPage'
import HardwarePage from './pages/HardwarePage'
import type { Diagnosis } from './pages/HardwarePage'
import RecommendationPage from './pages/RecommendationPage'
import type { StoredRecommendation } from './pages/RecommendationPage'
import ReviewPage from './pages/ReviewPage'
import GuidePage from './pages/GuidePage'
import PlanPage from './pages/PlanPage'
import JobPage from './pages/JobPage'
import HistoryPage from './pages/HistoryPage'
import type { Rerun } from './pages/HistoryPage'
import ChoiceStep from './components/ChoiceStep'
import type { Candidate, Consent, Host, Plan } from './api/types'
import type { Preferences } from './types/preferences'
import { recommendationRequest } from './types/preferences'
import { STEP } from './types/steps'
import './App.css'

const pageTitles = ['이 PC를 연결해 주세요', '하드웨어 진단', '로컬 모델을 사용해 보셨나요?', '어떤 작업을 하고 싶으세요?', '가장 중요한 기준은 무엇인가요?', '입력 정보를 확인해 주세요', '추천 결과', '맞춤 가이드', '설치 계획을 확인해 주세요', '작업 실행']
const steps = ['PC 연결', '하드웨어 진단', '사용 경험', '사용 목적', '추천 우선순위', '입력 정보 확인', '추천 결과', '맞춤 가이드', '설치 계획·동의', '작업 실행']
const last = steps.length - 1

function App() {
  const [page, setPage] = useState<number>(STEP.connect)
  const title = useRef<HTMLHeadingElement>(null)
  const [preferences, setPreferences] = useState<Preferences>({ experience: '', workload: '', priority: '' })
  const [host, setHost] = useState<Host | null>(null)
  const [diagnosis, setDiagnosis] = useState<Diagnosis | null>(null)
  const [recommendation, setRecommendation] = useState<StoredRecommendation | null>(null)
  const [candidate, setCandidate] = useState<Candidate | null>(null)
  const [approval, setApproval] = useState<{ plan: Plan; consent: Consent } | null>(null)
  // The installation plan the guide step generated for the chosen candidate; the plan step reuses it.
  const [guidePlan, setGuidePlan] = useState<Plan | null>(null)
  const [view, setView] = useState<'flow' | 'history'>('flow')
  useEffect(() => { title.current?.focus() }, [page, view])
  const next = () => setPage(current => Math.min(last, current + 1))
  const back = () => setPage(current => Math.max(0, current - 1))

  function resetFrom(diagnosisToo: boolean) {
    if (diagnosisToo) setDiagnosis(null)
    setRecommendation(null)
    setCandidate(null)
    setApproval(null)
    setGuidePlan(null)
  }
  function connected(value: Host) {
    if (value.host_id !== host?.host_id) resetFrom(true)
    setHost(value)
  }
  function diagnosed(value: Diagnosis) {
    resetFrom(false)
    setDiagnosis(value)
  }
  function choose(value: Candidate) {
    setCandidate(value)
    setApproval(null)
    setGuidePlan(null)
    setPage(STEP.guide)
  }
  // History "같은 설정으로 다시": the host was diagnosed again and a new recommendation computed.
  function rerun(value: Rerun) {
    setHost(value.host)
    setDiagnosis(value.diagnosis)
    setPreferences(current => ({ ...current, workload: value.workload, priority: value.priority }))
    setRecommendation({ request: recommendationRequest(value.host.host_id, value.diagnosis.reportId, value.workload, value.priority), value: value.recommendation })
    setCandidate(value.candidate)
    setApproval(null)
    setGuidePlan(null)
    setView('flow')
    setPage(value.candidate ? STEP.guide : STEP.recommendation)
  }

  return <div className="app-shell">
    <a className="skip-link" href="#flow-title">본문으로 건너뛰기</a>
    <header className="topbar"><a className="brand" href="#flow-title">Local LLM Compass</a><span className="topbar-actions">{host && <span className="topbar-host">{host.name} · {host.connection === 'online' ? '연결됨' : '연결 확인 필요'}</span>}<button type="button" className="topbar-history" aria-pressed={view === 'history'} onClick={() => setView(current => current === 'history' ? 'flow' : 'history')}>작업 이력</button></span></header>
    <div className="workspace-layout"><aside className="sidebar"><p className="sidebar-label">나의 실행 환경</p><nav aria-label="진행 단계"><ol className="step-list">{steps.map((step, index) => <li key={step} aria-current={view === 'flow' && index === page ? 'step' : undefined}><span className="step-number" aria-hidden="true">{index < page ? '✓' : String(index + 1).padStart(2, '0')}</span><span>{step}</span><span className="sr-only">{index === page ? '현재 단계' : index < page ? '이전 단계' : '이후 단계'}</span></li>)}</ol></nav></aside>
      {view === 'history' ? <div className="workspace-content"><header className="flow-header"><div className="section-title"><h1 id="flow-title" tabIndex={-1} ref={title}>작업 이력</h1></div></header>
        <div className="flow-body" role="main"><HistoryPage onRerun={rerun} onBack={() => setView('flow')} /></div>
      </div> : <div className="workspace-content"><header className="flow-header"><div className="section-title"><h1 id="flow-title" tabIndex={-1} ref={title}>{pageTitles[page]}</h1><span className="step-count">{page + 1} / {steps.length}</span></div></header>
        <div className={`flow-body flow-step-${page}`} role="main">
          {page === STEP.connect && <ConnectPage host={host} onConnected={connected} onNext={next} />}
          {page === STEP.hardware && host && <HardwarePage hostId={host.host_id} diagnosis={diagnosis} onDiagnosed={diagnosed} onBack={back} onNext={next} />}
          {page === STEP.experience && <ChoiceStep name="experience" title="로컬 모델을 사용해 보셨나요?" description="익숙한 정도를 알려주세요. 잘 모르셔도 괜찮습니다." value={preferences.experience} onChange={value => setPreferences({ ...preferences, experience: value as Preferences['experience'] })} onBack={back} onNext={next} options={[
            { value: 'beginner', title: '처음 사용', description: '모델 실행과 학습이 아직 낯설어요.' },
            { value: 'experienced', title: '사용 경험 있음', description: '로컬 모델을 실행하거나 학습해 봤어요.' },
            { value: 'unknown', title: '현재 확인하기 어려움', description: '잘 모르겠어요. 이대로 진행할게요.' },
          ]} />}
          {page === STEP.workload && <ChoiceStep name="workload" title="어떤 작업을 하고 싶으세요?" description="작업에 따라 필요한 실행 설정과 메모리가 달라집니다. 현재는 모델 실행(추론)만 이 PC에서 실행할 수 있습니다." value={preferences.workload} onChange={value => setPreferences({ ...preferences, workload: value as Preferences['workload'] })} onBack={back} onNext={next} options={[
            { value: 'inference', title: '모델 실행(Inference)', description: '준비된 모델로 질문하고 답변을 받아요.' },
            { value: 'lora', title: 'LoRA 학습', description: '일부 파라미터를 학습해 모델을 내 데이터에 맞춰요. 학습 데이터셋이 필요합니다.' },
            { value: 'qlora', title: 'QLoRA 학습', description: '양자화된 모델을 기반으로 메모리를 절약하며 학습해요. 학습 데이터셋이 필요합니다.' },
          ]} />}
          {page === STEP.priority && <ChoiceStep name="priority" title="무엇을 가장 중요하게 생각하세요?" description="우선할 기준 하나를 골라 주세요." value={preferences.priority} onChange={value => setPreferences({ ...preferences, priority: value as Preferences['priority'] })} onBack={back} onNext={next} options={[
            { value: 'quality', title: '품질', description: '더 좋은 결과를 우선하고 싶어요.' },
            { value: 'speed', title: '속도', description: '빠르게 응답받고 싶어요.' },
            { value: 'memory', title: '메모리 절약', description: '내 PC의 메모리 부담을 줄이고 싶어요.' },
          ]} />}
          {page === STEP.review && host && diagnosis && <ReviewPage hostName={host.name} report={diagnosis.report} preferences={preferences} onEdit={setPage} onNext={next} />}
          {page === STEP.recommendation && host && diagnosis && <RecommendationPage hostId={host.host_id} reportId={diagnosis.reportId} report={diagnosis.report} preferences={preferences} recommendation={recommendation}
            onRecommendation={setRecommendation} onTaskChange={workload => setPreferences({ ...preferences, workload })} onChoose={choose} onCatalogChanged={() => resetFrom(false)}
            onRediagnose={() => setPage(STEP.hardware)} onBack={back} />}
          {page === STEP.guide && host && diagnosis && recommendation && candidate && <GuidePage key={candidate.candidate_id} hostId={host.host_id} recommendation={recommendation.value} candidate={candidate}
            report={diagnosis.report} plan={guidePlan} onPlan={setGuidePlan} onNext={next} onRediagnose={() => setPage(STEP.hardware)} onBack={() => setPage(STEP.recommendation)} />}
          {page === STEP.plan && host && recommendation && candidate && <PlanPage key={candidate.candidate_id} hostId={host.host_id} recommendation={recommendation.value} candidate={candidate} initialPlan={guidePlan}
            onConsented={(plan, consent) => { setApproval({ plan, consent }); setPage(STEP.job) }} onRediagnose={() => setPage(STEP.hardware)} onBack={back} />}
          {page === STEP.job && host && recommendation && candidate && approval && <JobPage hostId={host.host_id} recommendation={recommendation.value} candidate={candidate}
            plan={approval.plan} consent={approval.consent} report={diagnosis?.report ?? null} onChangeCandidate={() => setPage(STEP.recommendation)} onRediagnose={() => setPage(STEP.hardware)} />}
        </div>
      </div>}
    </div>
  </div>
}
export default App
