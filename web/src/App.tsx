import { useEffect, useRef, useState } from 'react'
import HardwarePage from './pages/HardwarePage'
import RecommendationPage from './pages/RecommendationPage'
import ReviewPage from './pages/ReviewPage'
import ChoiceStep from './components/ChoiceStep'
import type { HardwareInfo } from './types/hardware'
import type { Preferences } from './types/preferences'
import './App.css'

const pageTitles = ['하드웨어 확인', '로컬 모델을 사용해 보셨나요?', '어떤 작업을 하고 싶으세요?', '가장 중요한 기준은 무엇인가요?', '입력 정보를 확인해 주세요', '추천 결과']
const steps = ['하드웨어 확인', '사용 경험', '사용 목적', '추천 우선순위', '입력 정보 확인', '추천 결과']
function App() {
  const [page, setPage] = useState(0)
  const title = useRef<HTMLHeadingElement>(null)
  const [preferences, setPreferences] = useState<Preferences>({ experience: '', workload: '', priority: '' })
  const [hardware, setHardware] = useState<HardwareInfo>({ cpu: '', gpu: '', ram: '', gpuStatus: 'unknown', memoryType: 'unknown', sharedMemoryGb: '', environment: 'unknown' })
  useEffect(() => { title.current?.focus() }, [page])
  const next = () => setPage(current => Math.min(5, current + 1))
  const back = () => setPage(current => Math.max(0, current - 1))
  return <div className="app-shell">
    <a className="skip-link" href="#flow-title">본문으로 건너뛰기</a>
    <header className="topbar"><a className="brand" href="#flow-title">Local LLM Compass</a></header>
    <div className="workspace-layout"><aside className="sidebar"><p className="sidebar-label">나의 실행 환경</p><nav aria-label="추천 진행 단계"><ol className="step-list">{steps.map((step, index) => <li key={step} aria-current={index === page ? 'step' : undefined}><span className="step-number" aria-hidden="true">{index < page ? '✓' : String(index + 1).padStart(2, '0')}</span><span>{step}</span><span className="sr-only">{index === page ? '현재 단계' : index < page ? '이전 단계' : '이후 단계'}</span></li>)}</ol></nav></aside>
      <div className="workspace-content"><header className="flow-header"><div className="section-title"><h1 id="flow-title" tabIndex={-1} ref={title}>{pageTitles[page]}</h1><span className="step-count">{page + 1} / 6</span></div></header>
        <div className={`flow-body flow-step-${page}`} role={page === 0 ? undefined : "main"}>
          {/* Keep FE-02 mounted: its validation errors and input method survive navigation. */}
          <div hidden={page !== 0} className="hardware-stage"><HardwarePage hardware={hardware} onChange={setHardware} onNext={next} /></div>
          {page === 1 && <ChoiceStep name="experience" title="로컬 모델을 사용해 보셨나요?" description="익숙한 정도를 알려주세요. 잘 모르셔도 괜찮습니다." value={preferences.experience} onChange={value => setPreferences({ ...preferences, experience: value as Preferences['experience'] })} onBack={back} onNext={next} options={[
            { value: 'beginner', title: '처음 사용', description: '모델 실행과 학습이 아직 낯설어요.' },
            { value: 'experienced', title: '사용 경험 있음', description: '로컬 모델을 실행하거나 학습해 봤어요.' },
            { value: 'unknown', title: '현재 확인하기 어려움', description: '잘 모르겠어요. 이대로 진행할게요.' },
          ]} />}
          {page === 2 && <ChoiceStep name="workload" title="어떤 작업을 하고 싶으세요?" description="작업에 따라 필요한 실행 설정과 메모리가 달라집니다." value={preferences.workload} onChange={value => setPreferences({ ...preferences, workload: value as Preferences['workload'] })} onBack={back} onNext={next} options={[
            { value: 'inference', title: '모델 실행(Inference)', description: '준비된 모델로 질문하고 답변을 받아요.' },
            { value: 'lora', title: 'LoRA 학습', description: '일부 파라미터를 학습해 모델을 내 데이터에 맞춰요.' },
            { value: 'qlora', title: 'QLoRA 학습', description: '양자화된 모델을 기반으로 메모리를 절약하며 학습해요.' },
          ]} />}
          {page === 3 && <ChoiceStep name="priority" title="무엇을 가장 중요하게 생각하세요?" description="우선할 기준 하나를 골라 주세요." value={preferences.priority} onChange={value => setPreferences({ ...preferences, priority: value as Preferences['priority'] })} onBack={back} onNext={next} options={[
            { value: 'quality', title: '품질', description: '더 좋은 결과를 우선하고 싶어요.' },
            { value: 'speed', title: '속도', description: '빠르게 응답받고 싶어요.' },
            { value: 'memory', title: '메모리 절약', description: '내 PC의 메모리 부담을 줄이고 싶어요.' },
          ]} />}
          {page === 4 && <ReviewPage hardware={hardware} preferences={preferences} onEdit={setPage} onNext={next} />}
          {page === 5 && <RecommendationPage onBack={back} initialTask={preferences.workload || 'inference'} preferences={preferences} onTaskChange={workload => setPreferences({ ...preferences, workload })} />}
        </div>
      </div>
    </div>
  </div>
}
export default App
