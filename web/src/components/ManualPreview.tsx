import { useState } from 'react'
import type { FormEvent } from 'react'
import { api } from '../api/client'
import type { ManualHardware, Priority, Recommendation } from '../api/types'
import ErrorNotice from './ErrorNotice'
import { RecommendationResult } from '../pages/RecommendationPage'
import { MIN_CONTEXT_TOKENS, priorityLabels } from '../types/preferences'

const GIB = 2 ** 30
const osOptions: [NonNullable<ManualHardware['os']>, string][] = [['windows', 'Windows'], ['linux', 'Linux (WSL 포함)'], ['macos', 'macOS']]
const archOptions: [NonNullable<ManualHardware['architecture']>, string][] = [['x86_64', 'x86_64 (Intel·AMD)'], ['aarch64', 'aarch64 (ARM·Apple Silicon)']]

/** Blank = unknown (null); otherwise a positive GiB amount as whole bytes. undefined = invalid. */
function gibToBytes(value: string): number | null | undefined {
  if (!value.trim()) return null
  const gib = Number(value)
  if (!Number.isFinite(gib) || gib <= 0) return undefined
  const bytes = Math.round(gib * GIB)
  return Number.isSafeInteger(bytes) ? bytes : undefined
}

type State = { kind: 'idle' } | { kind: 'sending' } | { kind: 'done'; recommendation: Recommendation } | { kind: 'error'; error: unknown }

/** Diagnosis-skip preview: user-reported values, never executable (no plan, consent or job path). */
export default function ManualPreview({ initiallyOpen = false }: { initiallyOpen?: boolean }) {
  const [open, setOpen] = useState(initiallyOpen)
  const [os, setOs] = useState('')
  const [architecture, setArchitecture] = useState('')
  const [ram, setRam] = useState('')
  const [gpu, setGpu] = useState('')
  const [priority, setPriority] = useState<Priority>('quality')
  const [state, setState] = useState<State>({ kind: 'idle' })
  const ramBytes = gibToBytes(ram)

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (ramBytes === undefined) return
    setState({ kind: 'sending' })
    try {
      const snapshot = await api.createSnapshot({
        os: (os || null) as ManualHardware['os'], architecture: (architecture || null) as ManualHardware['architecture'],
        ram_total_bytes: ramBytes, gpu_name: gpu.trim() || null, provenance: 'user_report',
      })
      const recommendation = await api.createRecommendation({ snapshot_id: snapshot.snapshot_id, workload: 'inference', priority,
        purpose: 'chat_ko', live_search: false, min_context_tokens: MIN_CONTEXT_TOKENS })
      setState({ kind: 'done', recommendation })
    } catch (error) {
      setState({ kind: 'error', error })
    }
  }

  return <section className="card" aria-label="수동 사양 입력 미리보기">
    <h3>진단 없이 미리보기</h3>
    <p className="description">에이전트 진단 전에 대략적인 추천을 보고 싶다면 사양을 직접 입력하세요. 모르는 항목은 비워 두면 “미확인”으로 처리합니다.</p>
    <button type="button" className="cancel-button" aria-expanded={open} onClick={() => setOpen(value => !value)}>수동으로 사양 입력(미리보기)</button>
    {open && <form onSubmit={event => void submit(event)}>
      <div className="form-field"><label htmlFor="manual-os">운영체제</label><select id="manual-os" value={os} onChange={event => setOs(event.target.value)}><option value="">모름(미확인)</option>{osOptions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></div>
      <div className="form-field"><label htmlFor="manual-arch">CPU 아키텍처</label><select id="manual-arch" value={architecture} onChange={event => setArchitecture(event.target.value)}><option value="">모름(미확인)</option>{archOptions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></div>
      <div className="form-field"><label htmlFor="manual-ram">총 RAM (GiB)</label><input id="manual-ram" inputMode="decimal" value={ram} placeholder="예: 16" aria-invalid={ramBytes === undefined} onChange={event => setRam(event.target.value)} />
        {ramBytes === undefined ? <p className="field-help" role="alert">0보다 큰 숫자를 GiB 단위로 입력하거나 비워 두세요.</p> : <p className="field-help">비워 두면 미확인입니다. 0으로 바꾸지 않습니다.</p>}</div>
      <div className="form-field"><label htmlFor="manual-gpu">GPU 이름</label><input id="manual-gpu" value={gpu} maxLength={200} placeholder="예: Apple M4 Pro, RTX 4070" onChange={event => setGpu(event.target.value)} />
        <p className="field-help">GPU 메모리는 입력받지 않으므로 Apple Silicon Mac 외의 GPU 후보는 미리보기에서 계산하지 않습니다.</p></div>
      <div className="form-field"><label htmlFor="manual-priority">추천 우선순위</label><select id="manual-priority" value={priority} onChange={event => setPriority(event.target.value as Priority)}>{Object.entries(priorityLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></div>
      <div className="button-group"><button type="submit" className="confirm-button" disabled={ramBytes === undefined || state.kind === 'sending'}>{state.kind === 'sending' ? '계산 중…' : '미리보기 추천 보기'}</button></div>
    </form>}
    {state.kind === 'error' && <ErrorNotice error={state.error} title="미리보기 추천을 받지 못했습니다." />}
    {state.kind === 'done' && <div aria-label="미리보기 추천 결과" role="region">
      <p className="notice" role="status"><strong>미리보기</strong> · 사용자가 입력한 값(관측값 아님)으로 계산했습니다. 설치·실행은 에이전트를 연결하고 실제 하드웨어 진단을 마친 뒤에만 가능합니다.</p>
      <RecommendationResult recommendation={state.recommendation} />
    </div>}
  </section>
}
