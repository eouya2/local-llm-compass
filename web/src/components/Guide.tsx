import type { ReactNode } from 'react'
import { backendLabels, deviceLabel, formatBytes, formatTime, formatTokensPerSecond, modelFiles, pythonWheels, summarizeReport } from '../api/format'
import type { Candidate, Configuration, HardwareReport, Plan } from '../api/types'
import { FAILURES, VERIFICATION, failureEntry, guideAnchor, memoryEvidenceNote, qualityEvidenceNotes, speedEvidenceNotes, verificationFor } from '../guide/content'
import type { FailureEntry, Verification } from '../guide/content'
import { configKeyFor, currentRevision, failureKey } from '../guide/publishing'
import type { SectionId } from '../guide/publishing'
import { RevisionMeta, RevisionedContent } from './GuideRevision'
import RuntimeBadge from './RuntimeBadge'
import './Guide.css'

type Props = {
  configuration: Configuration
  candidate: Candidate | null
  plan: Plan | null
  report: HardwareReport | null
  // The failure code of the job this guide is shown for; its troubleshooting entry is highlighted.
  failureCode: string | null
}

const confidence = { low: '낮음', medium: '보통', high: '높음', unknown: '미확인' }
const verificationLabels: Record<Verification['status'], string> = { verified: '실기기 검증됨', partial: '일부 환경만 검증됨', not_tested: '미검증 (NOT_TESTED)', unsupported: '지원하지 않음' }

function Row({ label, children }: { label: string; children: ReactNode }) {
  return <div className="info-row"><span>{label}</span><strong>{children}</strong></div>
}

/** One failure code's cause and remedy, linked to its entry in the guide's troubleshooting table. */
export function FailureHelp({ code }: { code: string }) {
  const entry = failureEntry(code)
  return <div className="notice error-notice" role="note" aria-label={`오류 ${code} 해결`}>
    <strong>{code}{entry ? ` · ${entry.title}` : ''}</strong>
    {entry ? <><p>원인: {entry.cause}</p><p>조치: {entry.action}</p></> : <p>가이드에 없는 실패 코드입니다. 작업 로그의 오류 줄을 확인해 주세요.</p>}
    <a href={`#${guideAnchor(code)}`}>가이드의 오류 해결 항목으로 이동</a>
  </div>
}

/** One failure code's row; its earlier (withdrawn) revisions can be selected in place. */
function FailureRow({ entry, current }: { entry: FailureEntry; current: boolean }) {
  return <tr id={guideAnchor(entry.code)} className={current ? 'is-current' : undefined} aria-current={current ? 'true' : undefined}>
    <th scope="row"><code>{entry.code}</code><small>근거: {entry.source}</small></th>
    <td colSpan={2}><RevisionedContent itemKey={failureKey(entry.code)}>{revision => <>
      <strong>{revision.body?.title}</strong>
      <p>{revision.body?.text}</p>
      <p>조치: {revision.body?.action}</p>
    </>}</RevisionedContent></td>
  </tr>
}

// Built only from the candidate, plan and host report it is given plus the reviewed content in
// guide/content.ts (each claim there names its repository source).
export default function Guide({ configuration, candidate, plan, report, failureCode }: Props) {
  const runtime = candidate?.runtime ?? null
  const backend = runtime?.backend ?? null
  const mlx = backend === 'mlx' || configuration.backend === 'mlx'
  const gpu = backend !== null && backend !== 'cpu'
  const summary = report ? summarizeReport(report) : null
  const packageChange = plan?.changes.find(change => change.runtime) ?? null
  const modelChange = plan?.changes.find(change => change.model) ?? null
  const draftChange = plan?.changes.find(change => change.speculative) ?? null
  const draft = draftChange?.speculative
    ? { id: draftChange.speculative.draft_model.model_id, tokens: draftChange.speculative.num_draft_tokens }
    : candidate?.speculative ? { id: candidate.speculative.draft_model_id, tokens: candidate.speculative.num_draft_tokens } : null
  const total = plan && plan.changes.every(change => change.download_bytes !== null)
    ? plan.changes.reduce((sum, change) => sum + (change.download_bytes ?? 0), 0) : null
  const training = configuration.workload !== 'inference'
  // Inference verification must never be presented as evidence of training support.
  const verification = !training && runtime ? verificationFor(runtime.profile_id) : null
  const observed = !training ? candidate?.observed_performance ?? null : null
  const engine = configuration.backend === 'pytorch' ? 'PyTorch' : mlx ? 'MLX(mlx-lm)' : 'llama.cpp'
  const contentKey = configKeyFor(configuration, runtime)
  const sectionMeta = (id: SectionId) => {
    const revision = currentRevision(`section.${id}`)
    return revision && <RevisionMeta revision={revision} configuration={configuration} />
  }

  return <article className="guide" aria-label="맞춤 가이드">
    <nav className="guide-toc" aria-label="가이드 목차"><ol>
      <li><a href="#guide-summary">이 설정 한눈에 보기</a></li>
      <li><a href="#guide-combination">이 조합 안내</a></li>
      <li><a href="#guide-terms">이 설정이 무엇인지</a></li>
      <li><a href="#guide-install">설치되는 것</a></li>
      <li><a href="#guide-run">실행 방법</a></li>
      <li><a href="#guide-results">결과 보는 법</a></li>
      <li><a href="#guide-errors">오류 해결</a></li>
      <li><a href="#guide-verification">검증 여부</a></li>
    </ol></nav>

    <section className="guide-section" aria-labelledby="guide-summary">
      <h3 id="guide-summary">이 설정 한눈에 보기</h3>
      {sectionMeta('summary')}
      <Row label="운영체제">{summary?.system ?? '확인되지 않음'}</Row>
      <Row label="실행 장치">{runtime ? <><RuntimeBadge runtime={runtime} /> {deviceLabel(runtime)}</> : '확인되지 않음'}</Row>
      {runtime && <Row label="런타임 프로필">{runtime.profile_id}</Row>}
      <Row label="실행 엔진">{configuration.backend} {configuration.backend_version}</Row>
      <Row label="모델">{configuration.model_id} <code>@{configuration.model_revision.slice(0, 12)}</code></Row>
      <Row label="작업 유형">{configuration.workload}</Row>
      {training && <p className="notice">학습은 해당 환경의 승인된 실측 지원 설정과 데이터셋으로만 실행합니다. 아래 추론 검증 이력은 학습 지원 증거가 아닙니다. NVIDIA 학습 실측은 DGX Spark GB10(Linux aarch64)뿐이며 Linux x86_64·WSL2 외장 GPU는 미검증입니다.</p>}
      <Row label="양자화">{configuration.quantization ?? '적용 안 함'}</Row>
      <Row label="문맥 길이">{configuration.context_length.toLocaleString('ko-KR')} 토큰</Row>
      <Row label="추측 디코딩">{draft ? `초안 모델 ${draft.id} · 한 번에 ${draft.tokens}개 토큰 제안` : '사용 안 함'}</Row>
      <Row label="예상 메모리">{candidate ? `${formatBytes(candidate.estimated_memory_bytes)} · ${memoryEvidenceNote(candidate.evidence)} · 추정 신뢰도 ${confidence[candidate.confidence]}` : '확인되지 않음'}</Row>
      {candidate?.evidence?.speed && <Row label="속도 근거">{speedEvidenceNotes[candidate.evidence.speed]}</Row>}
      {candidate?.evidence?.quality && <Row label="품질 근거">{qualityEvidenceNotes[candidate.evidence.quality]}</Row>}
      {summary && <Row label="진단한 가용 RAM">{summary.ramAvailable} / {summary.ram}</Row>}
      {observed && <Row label="이 PC 실측">{formatTokensPerSecond(observed.generation_tokens_per_second)} tok/s ({formatTime(observed.measured_at)} 작업)</Row>}
      {candidate && candidate.reasons.length > 0 && <>
        <p className="field-help">예상 메모리와 추천의 근거 (추천 서버가 보낸 문장 그대로):</p>
        <ul className="guide-list">{candidate.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>
      </>}
    </section>

    <section className="guide-section" aria-labelledby="guide-combination">
      <h3 id="guide-combination">이 조합 안내</h3>
      <p className="field-help">콘텐츠 키 <code>{contentKey ?? '없음'}</code> · 작업 유형 {configuration.workload} · 실행 장치 {backend ? backendLabels[backend] : '확인되지 않음'}</p>
      {contentKey && currentRevision(contentKey)
        ? <RevisionedContent key={contentKey} itemKey={contentKey} configuration={configuration}>{revision => <>
          <h4>{revision.body?.title}</h4>
          <p>{revision.body?.text}</p>
          <p><strong>다음 행동:</strong> {revision.body?.action}</p>
        </>}</RevisionedContent>
        : <p className="notice">이 조합의 검수된 안내가 없습니다 — 미검증(NOT_TESTED). 실행 장치를 확인할 수 없으면 하드웨어를 다시 진단해 새로 추천받은 후보로 실행하세요.</p>}
    </section>

    <section className="guide-section" aria-labelledby="guide-terms">
      <h3 id="guide-terms">이 설정이 무엇인지</h3>
      {sectionMeta('terms')}
      <dl className="guide-terms">
        <dt>양자화 (Quantization)</dt>
        <dd>모델 숫자의 정밀도를 낮춰 파일 크기와 메모리 사용량을 줄이는 방법입니다. 이 설정은 <strong>{configuration.quantization ?? '양자화하지 않은'}</strong> 모델 파일을 씁니다. 추천 품질은 실측·외부 벤치마크·모델 카드 등 표시된 출처와 조건을 함께 확인하세요.</dd>
        <dt>문맥 길이 (Context length)</dt>
        <dd>모델이 한 번에 참고하는 토큰 수입니다. 이 설정은 <strong>{configuration.context_length.toLocaleString('ko-KR')} 토큰</strong>이며, 길수록 KV 캐시 메모리가 커집니다. 에이전트는 256–32,768 토큰(256 단위)만 실행하고, 최대 생성 토큰은 문맥 길이보다 작아야 합니다.</dd>
        <dt>GPU 오프로드</dt>
        <dd>{configuration.backend === 'pytorch' ? 'PyTorch 학습은 지원된 GPU 설정으로 실행하며, 일부 CPU 오프로드를 정상적인 GPU 학습 실측으로 간주하지 않습니다.' : mlx
          ? 'MLX는 Apple Silicon의 통합 메모리에서 모델 전체를 GPU로 실행하므로 레이어를 나눠 올리는 오프로드 개념이 없습니다.'
          : gpu
            ? 'llama.cpp가 모델의 레이어를 GPU 메모리로 옮겨 계산하는 것입니다. 에이전트는 모든 레이어를 GPU에 올리도록 요청하고, 로그에서 전체(N/N) 오프로드를 확인하지 못하면 결과를 실패로 처리합니다(GPU_OFFLOAD_INCOMPLETE).'
            : '이 설정은 CPU로만 실행하므로 GPU 오프로드를 쓰지 않습니다. GPU 후보는 레이어를 GPU 메모리로 옮겨 계산합니다.'}</dd>
        <dt>추측 디코딩 (Speculative decoding)</dt>
        <dd>작은 초안(draft) 모델이 다음 토큰 몇 개를 먼저 제안하고, 본 모델이 이를 확인해 받아들이는 방식입니다. 초안 모델은 본 모델과 같은 형식·tokenizer여야 합니다. 이 서비스는 같은 장비에서 측정해 빨라진 8B·14B 후보에만 초안 모델을 붙입니다. {draft ? `이 설정은 ${draft.id}를 초안 모델로 씁니다.` : '이 설정은 초안 모델을 쓰지 않습니다.'}</dd>
        <dt>실행 엔진</dt>
        <dd>MLX는 Apple Silicon용 실행 엔진이며, llama.cpp는 GGUF 모델을 실행합니다. PyTorch 학습은 별도 고정 런타임과 지원 검사를 사용합니다. 이 설정은 <strong>{engine}</strong>{backend ? ` · ${backendLabels[backend]}` : ''}입니다. 설치되는 정확한 버전과 파일은 서버 설치 계획에서 확인합니다.</dd>
        <dt>실측과 추정</dt>
        <dd>후보의 메모리·속도·품질 수치에는 근거가 붙습니다. <strong>실측</strong>은 우리 장비에서 그 모델 파일을 측정한 값이고, <strong>추정</strong>은 파라미터 수와 양자화로 계산한 값입니다. 실측 근거가 있어도 예상 메모리는 이 PC에서 잰 값이 아니라 그 근거로 계산한 예상치이며 실제 사용량과 다를 수 있습니다. 서버가 근거를 보내지 않은 수치는 실측으로 보지 않습니다. 문맥 16K·32K는 M5에서만 실측했고 다른 장비는 KV 크기로 외삽해 신뢰도가 낮음(low)입니다. 실행 후 결과 화면의 tok/s와 “이 PC 실측”은 이 PC에서 잰 <strong>실측</strong>입니다. 후보의 “실행 미검증”은 이 후보가 이 PC에서 아직 검증 실행되지 않았다는 뜻입니다.</dd>
      </dl>
    </section>

    <section className="guide-section" aria-labelledby="guide-install">
      <h3 id="guide-install">설치되는 것</h3>
      {sectionMeta('install')}
      {!plan && <p className="field-help">설치 계획을 아직 받지 못해 다운로드 크기를 표시할 수 없습니다. 설치 계획 단계에서 같은 항목을 확인할 수 있습니다.</p>}
      {packageChange?.runtime && (() => {
        const wheels = pythonWheels(packageChange.runtime)
        return <Row label={`런타임 · ${packageChange.name} ${packageChange.version}`}>{formatBytes(packageChange.download_bytes)} 다운로드 · 설치 후 {formatBytes(packageChange.installed_bytes ?? packageChange.runtime.installed_bytes)}{wheels.count > 0 ? ` (Python wheel ${wheels.count}개 ${formatBytes(wheels.bytes)} 포함)` : ''}</Row>
      })()}
      {modelChange?.model && <Row label={`모델 · ${modelChange.name}`}>{formatBytes(modelChange.download_bytes)} · 파일 {modelFiles(modelChange.model).count}개 · {modelChange.model.format.toUpperCase()} · {modelChange.model.license}</Row>}
      {draftChange && <Row label={`초안 모델 · ${draftChange.name}`}>{formatBytes(draftChange.download_bytes)}</Row>}
      {total !== null && <Row label="총 다운로드">{formatBytes(total)}</Row>}
      <ul className="guide-list">
        <li>파일은 에이전트를 실행할 때 지정한 작업 폴더(<code>--job-workspace</code>)에만 저장됩니다. 검증된 런타임·모델 파일은 <code>&lt;작업 폴더&gt;/cache/</code>에 두고 다음 작업에서 다시 씁니다. 작업마다 <code>&lt;작업 폴더&gt;/jobs/</code> 아래 실행 폴더를 만들고, 끝나면 런타임·모델 사본은 지우고 manifest와 로그(프롬프트 포함)는 이 PC에 남깁니다. 운영체제별 기본 경로는 없습니다.</li>
        <li>모든 파일은 고정된 주소에서 받아 크기와 SHA-256을 확인한 뒤에만 사용합니다. 캐시에 있어도 매번 다시 확인합니다.</li>
        <li>받기 전에 캐시가 있는 디스크에 <code>남은 크기 + max(1 GiB, 10%)</code> 이상의 여유 공간이 있는지 확인합니다. 중간에 끊긴 다운로드는 이어받습니다.</li>
        <li>시스템 패키지·드라이버는 설치하지 않으며, 관리자 권한이 필요한 변경은 계획에 넣지 않습니다.</li>
      </ul>
    </section>

    <section className="guide-section" aria-labelledby="guide-run">
      <h3 id="guide-run">실행 방법</h3>
      {sectionMeta('run')}
      <ol className="guide-list">
        <li>이 PC에서 에이전트를 <code>--job-workspace &lt;빈 개인 폴더&gt;</code>와 함께 연결해 둡니다(PC 연결 단계에 표시된 명령). 작업 폴더를 지정하지 않으면 에이전트는 작업을 가져가지 않습니다.</li>
        <li>설치 계획을 확인하고 동의합니다. 동의는 30분 동안 유효하며, 이미 시작한 작업은 그 뒤에도 끊기지 않습니다.</li>
        <li>{training ? '작업 실행 화면에서 고정 학습 설정·데이터셋을 확인하고 학습 실행을 누릅니다. 미측정 조합을 만들거나 승인 차단을 우회하지 마세요.' : <>작업 실행 화면은 <strong>계속 대화</strong>가 기본입니다. 답변 하나로 실행을 점검하려면 <strong>구동 확인</strong>을 고릅니다. 모델의 로컬 파일·명령 실행 도구는 연결되어 있지 않습니다.</>} 첫 실행은 런타임과 모델을 내려받느라 오래 걸립니다.</li>
      </ol>
      <p className="field-help">웹 화면을 쓸 수 없을 때는 저장소의 터미널 도구로 같은 단계를 진행할 수 있습니다.</p>
      <pre className="command-block">{`WEB_PORT=18080 python3 tools/demo_flow.py register --name <장비> --secret-file <파일>
WEB_PORT=18080 python3 tools/demo_flow.py run --host-id <host> --priority quality --yes
# 대화 모드
WEB_PORT=18080 python3 tools/demo_flow.py run --host-id <host> --priority quality --yes --chat \\
  --prompt "한국의 수도는 어디야?" --message "그곳에서 가 볼 만한 곳 하나만 추천해줘."`}</pre>
    </section>

    <section className="guide-section" aria-labelledby="guide-results">
      <h3 id="guide-results">결과 보는 법</h3>
      {sectionMeta('results')}
      <dl className="guide-terms">
        {training && <><dt>학습 결과</dt><dd>작업 상세에서 실제 보고된 학습 시간·메모리·전후 손실·평가 출력·어댑터 checksum을 확인합니다. 보고되지 않은 수치는 성공으로 대체하지 않습니다. 샘플 평가는 학습 사실 암기 범위이며 일반 능력 향상을 보장하지 않습니다.</dd></>}
        <dt>생성 속도 (tok/s)</dt>
        <dd>에이전트 로그의 <code>Performance:</code> 줄에 있는 <code>generation_tokens_per_second</code>로, 실행 엔진이 직접 보고한 값입니다. 프롬프트 처리 속도는 <code>prompt_tokens_per_second</code>입니다. 엔진이 보고하지 않은 값은 <code>unknown</code>이며 화면에 “확인되지 않음”으로 나옵니다(MLX의 모델 로드 시간 등).</dd>
        <dt>GPU 오프로드</dt>
        <dd>{mlx
          ? 'MLX 작업에는 오프로드 줄이 없고, 대신 mlx-lm이 보고한 최대 메모리(MLX peak memory, GB)가 나옵니다.'
          : <>llama.cpp GPU 작업은 <code>GPU offload: device MTL0, 29/29 layers</code>처럼 장치와 올린 레이어 수가 나옵니다. N/N이면 모델 전체가 GPU에서 실행된 것입니다. CPU 작업은 GPU를 쓰지 않습니다.</>}</dd>
        <dt>초안 수락률</dt>
        <dd>{mlx
          ? <>MLX 추측 디코딩은 <code>speculative=draft:&lt;모델&gt;/&lt;N&gt;</code>만 기록하고 수락률은 기록하지 않습니다. 효과는 생성 속도로 확인합니다.</>
          : <>llama.cpp 추측 디코딩 작업은 <code>Draft acceptance: 96/120 drafted tokens accepted (80.0%)</code>처럼 초안이 제안한 토큰 중 본 모델이 받아들인 비율을 남깁니다. 코드처럼 예측하기 쉬운 출력에서 효과가 더 큽니다(M5 Metal 작업 기록: 일반 문장 42.9%, 코드 80.0%).</>}</dd>
        <dt>실행 검증</dt>
        <dd>성공한 작업은 “실행 검증 통과(PASSED)”입니다. 에이전트가 실행 전에 거절했거나 중단된 작업은 “실행 미검증(NOT_TESTED)”, 실행했지만 조건을 만족하지 못한 작업은 “실행 검증 실패(FAILED)”입니다.</dd>
      </dl>
    </section>

    <section className="guide-section" aria-labelledby="guide-errors">
      <h3 id="guide-errors">오류 해결</h3>
      {sectionMeta('errors')}
      <p className="field-help">작업 결과의 실패 코드는 에이전트와 서버가 정해 둔 값만 쓰며, 원문 오류나 로컬 경로는 보내지 않습니다. 자세한 상황은 작업 로그의 오류 줄을 함께 보세요. 철회된 이전 설명은 각 줄의 revision 기록에서 다시 볼 수 있습니다.</p>
      <div className="guide-scroll"><table className="guide-table">
        <caption className="sr-only">실패 코드별 원인과 조치</caption>
        <thead><tr><th scope="col">실패 코드</th><th scope="col" colSpan={2}>원인 · 조치 · revision</th></tr></thead>
        <tbody>{FAILURES.map(entry => <FailureRow key={entry.code} entry={entry} current={entry.code === failureCode} />)}</tbody>
      </table></div>
    </section>

    <section className="guide-section" aria-labelledby="guide-verification">
      <h3 id="guide-verification">검증 여부</h3>
      {sectionMeta('verification')}
      <p className={verification?.status === 'verified' ? 'notice connected-notice' : 'notice'}>
        이 설정의 실행 조합: <strong>{training ? '학습 지원은 추천·계획의 실측 gate로 확인 — 아래 표는 추론만 해당' : verification ? `${verification.platform} · ${verification.runtime} — ${verificationLabels[verification.status]}` : '검증 기록에 없는 조합 — 미검증'}</strong>
        {verification && <><br />{verification.scope}</>}
      </p>
      <p className="field-help">아래는 개발팀 장비의 추론 검증 이력입니다. 학습 실측·승인을 뜻하지 않으며 다른 장비의 결과를 보장하지 않습니다. 감지·파일 검사만 한 조합은 미검증으로 표시합니다.</p>
      <div className="guide-scroll"><table className="guide-table">
        <caption className="sr-only">플랫폼·실행 엔진별 실기기 검증 기록</caption>
        <thead><tr><th scope="col">플랫폼 · 실행 엔진</th><th scope="col">상태</th><th scope="col">확인한 범위</th><th scope="col">근거</th></tr></thead>
        <tbody>{VERIFICATION.map(entry => <tr key={entry.profiles.join() || entry.platform} className={entry === verification ? 'is-current' : undefined}>
          <th scope="row">{entry.platform}<span>{entry.runtime}</span></th><td>{verificationLabels[entry.status]}</td><td>{entry.scope}</td>
          <td>{entry.evidence.map(path => <code key={path}>{path}</code>)}</td>
        </tr>)}</tbody>
      </table></div>
    </section>
  </article>
}
