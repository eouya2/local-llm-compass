import type { Candidate, HardwareReport, Plan } from '../api/types'
import Guide from '../components/Guide'
import Guidebook from '../components/Guidebook'
import { PublishingStatus } from '../components/GuideRevision'
import { FAILURES, guideAnchor } from '../guide/content'

type Props = { candidate: Candidate | null; report: HardwareReport | null; plan: Plan | null; onBack: () => void }

export default function GuidePage({ candidate, report, plan, onBack }: Props) {
  return <section className="guide-page">
    <p className="page-description">기본 여정은 PC 연결부터 작업 실행까지 9단계입니다. 이 가이드는 별도로 열 수 있으며, 안내를 읽는 것만으로 설치·동의·작업을 생성하지 않습니다.</p>
    <Guidebook />
    <section className="card" aria-label="사용 순서">
      <h2>처음 사용하는 순서</h2>
      <ol className="guide-list">
        <li>PC를 연결하고 에이전트 서비스를 실행한 뒤 하드웨어를 자동 진단합니다.</li>
        <li>사용 경험·작업 유형·우선순위와 모델 사용 목적을 선택하고 추천을 받습니다. 학습은 고정 데이터셋과 실측 지원 설정이 필요합니다.</li>
        <li>추천 수치의 실측·추정 출처를 확인합니다. Hugging Face 검색 결과는 지원 형식·라이선스·메타데이터 검사 후 카탈로그에 가져와 다시 추천받습니다. 검색·가져오기는 실행 검증이 아닙니다.</li>
        <li>실제 서버 설치 계획의 파일·크기·권한을 확인하고 동의한 뒤 직접 실행합니다. 가이드나 이력 열기는 실행 동의가 아닙니다.</li>
        <li>작업 식별값이 URL에 남습니다. 새로고침하거나 작업 이력에서 식별값으로 열면 기존 상태·로그·결과·대화를 복원하며 새 작업은 만들지 않습니다.</li>
      </ol>
    </section>
    <section className="card" aria-label="학습과 검증 경계">
      <h2>학습과 검증 경계</h2>
      <p>승인된 설치 계획과 해당 환경의 실측 지원이 없는 학습은 실행할 수 없습니다. NVIDIA 학습 실측은 DGX Spark GB10(Linux aarch64)의 고정 제품 런타임 측정뿐이며 Linux x86_64·WSL2 외장 GPU 학습은 미검증입니다. 추론 성공·파일 검사·가짜 실행은 학습 실측을 대신하지 않습니다.</p>
      <p>학습 결과의 손실·시간·메모리·어댑터 checksum과 전후 평가는 작업 상세에서 확인합니다. 샘플 평가는 학습 사실 암기 범위이며 일반 지능 향상을 보장하지 않습니다.</p>
      <p>작업 상태를 알 수 없거나 중지가 확인되지 않으면 성공이나 안전한 재실행으로 해석하지 마세요. LEASE_EXPIRED·RUNNER_CLEANUP_FAILED는 기존 프로세스의 중지·정리를 확인하기 전 재실행하지 않습니다.</p>
    </section>
    {candidate ? <section className="card"><Guide configuration={candidate.configuration} candidate={candidate} plan={plan} report={report} failureCode={null} /></section>
      : <section className="card"><h2>설정별 안내</h2><p>기본 여정에서 후보를 선택하면 해당 후보·진단·동의한 계획을 기준으로 맞춤 안내가 표시됩니다. 기존 작업의 안내는 작업 이력의 상세에서 확인할 수 있습니다.</p>
        <details><summary>실패 코드별 해결 방법</summary><dl className="guide-terms">{FAILURES.map(entry => <div key={entry.code} id={guideAnchor(entry.code)}><dt>{entry.code} · {entry.title}</dt><dd>{entry.cause}<br />조치: {entry.action}</dd></div>)}</dl></details>
      </section>}
    <section className="card" aria-label="가이드 발행 정보">
      <h2>가이드 발행 정보</h2>
      <p>각 안내에는 revision·발행일·상태·적용 조건(OS·runner/backend·모델 revision·설정 버전)과 실측(verified)·추정(estimated)·미검증(NOT_TESTED)·지원 안 함(unsupported) 표기가 붙습니다. 하드웨어 재현 검수와 추천 용어 검수는 해당 역할이 직접 기록하기 전까지 대기(pending)로 표시합니다.</p>
      <PublishingStatus />
    </section>
    <div className="wizard-actions"><button type="button" onClick={onBack}>← 진행 중이던 단계로</button></div>
  </section>
}
