import { useState } from 'react'
import type { FormEvent } from 'react'
import { api, ApiError } from '../api/client'
import { formatBytes, formatParameters, formatTime, formatTokensPerSecond, hostModelFormats } from '../api/format'
import type { DiscoveredModel, Discovery, DiscoveryExclusion, ExclusionReason, HardwareReport, ModelFormat } from '../api/types'
import ErrorNotice from './ErrorNotice'

// Hugging Face discovery (C7/C10): search allowlisted publishers, compare the found files by their
// estimates, then add the selected ones to the catalog so the next recommendation ranks them too.
const LIMIT = 12
const NONE = '—'
const formatLabels: Record<ModelFormat, string> = { gguf: 'GGUF (llama.cpp)', mlx: 'MLX (Apple Silicon)' }
const reasonLabels: Record<ExclusionReason, string> = {
  license_not_allowed: '허용 목록에 없는 라이선스',
  gated: '접근 승인이 필요한 모델(gated)',
  architecture_unsupported: '실행 엔진이 지원하지 않는 모델 구조',
  moe_not_estimated: 'MoE의 expert 수를 읽지 못해 추정하지 않음',
  split_gguf_unsupported: 'GGUF 분할 파일 집합이 불완전하거나 일치하지 않음',
  no_allowed_quant: '현재 고정 런타임에서 확인한 양자화 형식이 없음',
  no_chat_template: '대화 템플릿 없음',
  too_large: '다운로드 크기 상한 초과',
  metadata_unreadable: '모델 메타데이터를 읽을 수 없음',
}

/** The GGUF file name from the pinned source URL, or the MLX snapshot's file count. */
function fileLabel(model: DiscoveredModel) {
  if (model.files?.length) return `${model.files.length}개 파일`
  const last = model.source.split('/').at(-1) ?? ''
  try { return decodeURIComponent(last) } catch { return last }
}
function bitsLabel(model: DiscoveredModel) {
  const bits = model.architecture?.bits_per_weight
  return [model.quantization, bits ? `${bits.toFixed(1)}비트` : null].filter(Boolean).join(' · ') || '확인되지 않음'
}
function RepoName({ model }: { model: DiscoveredModel }) {
  const url = model.hf?.url
  const name = model.hf?.repo ?? model.model_id
  return url?.startsWith('https://huggingface.co/') ? <a href={url} target="_blank" rel="noreferrer">{name}</a> : <>{name}</>
}

function FoundRow({ model, checked, disabled, onToggle }: { model: DiscoveredModel; checked: boolean; disabled: boolean; onToggle: () => void }) {
  const estimate = model.estimate
  const name = model.hf?.repo ?? model.model_id
  return <tr>
    <td><input type="checkbox" aria-label={`${name} 선택`} checked={checked} disabled={disabled || model.in_catalog} onChange={onToggle} /></td>
    <th scope="row"><RepoName model={model} /><small>{fileLabel(model)}</small></th>
    <td>{model.license}</td>
    <td>{formatParameters(model.architecture?.parameters)}</td>
    <td>{bitsLabel(model)}</td>
    <td>{formatBytes(model.size_bytes)}</td>
    <td>{estimate?.memory_bytes != null ? formatBytes(estimate.memory_bytes) : NONE}</td>
    <td>{estimate?.generation_tokens_per_second != null ? `${formatTokensPerSecond(estimate.generation_tokens_per_second)} tok/s` : NONE}</td>
    <td>{estimate?.quality_score != null ? `${Math.round(estimate.quality_score * 100)}%` : NONE}</td>
    <td>{model.in_catalog ? '카탈로그에 있음' : '추가 가능'}</td>
  </tr>
}
function ExcludedRow({ entry }: { entry: DiscoveryExclusion }) {
  return <tr className="is-excluded">
    <td />
    <th scope="row">{entry.repo}<small>{entry.file ?? NONE}</small></th>
    <td colSpan={7} className="excluded-note">비교 대상에서 제외</td>
    <td>{reasonLabels[entry.reason] ?? entry.reason}</td>
  </tr>
}

function Results({ discovery, selected, busy, onToggle }: { discovery: Discovery; selected: string[]; busy: boolean; onToggle: (modelId: string) => void }) {
  const { found, excluded } = discovery
  const context = found.find(model => model.estimate)?.estimate?.context_length
  return <>
    <p className="field-help">검색한 게시자: {discovery.publishers.join(', ') || NONE} · 조회 {formatTime(discovery.fetched_at)} · 후보 {found.length}개 · 제외 {excluded.length}개</p>
    {discovery.status === 'partial' && <p className="field-help" role="note">
      부분 완료: 일부 저장소·양자화는 확인하지 못했습니다. 완전히 검증된 아래 파일만 추가할 수 있습니다. {discovery.errors.join('; ')}
    </p>}
    {found.length + excluded.length === 0 ? <p className="field-help">조건에 맞는 모델이 없습니다. 검색어를 바꾸거나 비워 보세요.</p> : <>
      <p className="field-help">{context
        ? `예상 메모리·속도·품질은 이 PC의 진단 결과와 ${context.toLocaleString('ko-KR')} 토큰 문맥 기준으로 파라미터 수와 양자화에서 계산한 추정치입니다. 이 PC에서 실행해 비교한 값이 아닙니다.`
        : '이 PC에 맞는 추정식이 없어 예상 메모리·속도·품질을 표시하지 않습니다.'}</p>
      <div className="comparison-scroll"><table className="discovery-table">
        <caption className="sr-only">Hugging Face 검색 결과와 제외 사유</caption>
        <thead><tr>
          <th scope="col"><span className="sr-only">선택</span></th><th scope="col">저장소·파일</th><th scope="col">라이선스</th><th scope="col">파라미터</th>
          <th scope="col">양자화·비트</th><th scope="col">파일 크기</th><th scope="col">예상 메모리</th><th scope="col">예상 속도</th>
          <th scope="col">예상 품질(정답률)</th><th scope="col">상태·제외 사유</th>
        </tr></thead>
        <tbody>
          {found.map(model => <FoundRow key={model.model_id} model={model} checked={selected.includes(model.model_id)} disabled={busy} onToggle={() => onToggle(model.model_id)} />)}
          {excluded.map((entry, index) => <ExcludedRow key={`${entry.repo}|${entry.file ?? ''}|${index}`} entry={entry} />)}
        </tbody>
      </table></div>
    </>}
  </>
}

type Props = { report: HardwareReport; reportId: string; onImported: (modelIds: string[]) => void }

export default function ModelDiscovery({ report, reportId, onImported }: Props) {
  const formats = hostModelFormats(report)
  const [format, setFormat] = useState<ModelFormat>(formats[0])
  const [query, setQuery] = useState('')
  const [discovery, setDiscovery] = useState<Discovery | null>(null)
  const [selected, setSelected] = useState<string[]>([])
  const [busy, setBusy] = useState<'search' | 'import' | null>(null)
  const [imported, setImported] = useState<string[]>([])
  const [failure, setFailure] = useState<{ action: 'search' | 'import'; error: unknown } | null>(null)

  async function search(event?: FormEvent) {
    event?.preventDefault()
    const text = query.trim()
    setBusy('search'); setFailure(null); setDiscovery(null); setSelected([]); setImported([])
    try {
      setDiscovery(await api.discoverModels({ format, ...(text ? { query: text } : {}), limit: LIMIT, report_id: reportId }))
    } catch (error) {
      setFailure({ action: 'search', error })
    } finally {
      setBusy(null)
    }
  }
  async function addSelected() {
    if (!discovery || !selected.length) return
    setBusy('import'); setFailure(null)
    try {
      const result = await api.importDiscoveredModels(discovery.discovery_id, selected)
      const added = new Set(result.imported)
      setDiscovery({ ...discovery, found: discovery.found.map(model => added.has(model.model_id) ? { ...model, in_catalog: true } : model) })
      setSelected([])
      setImported(result.imported)
      onImported(result.imported)
    } catch (error) {
      setFailure({ action: 'import', error })
    } finally {
      setBusy(null)
    }
  }

  return <details className="model-discovery">
    <summary>Hugging Face에서 모델 찾기 (선택)</summary>
    <section aria-label="Hugging Face에서 모델 찾기">
      <p className="field-help">허용된 게시자와 라이선스의 공개 모델만 검색합니다. 이 PC에서 모델을 실행해 비교하지 않으며, 카탈로그에 추가한 모델은 기존 추천 후보와 함께 비교됩니다.</p>
      <form className="discovery-form" onSubmit={search}>
        <label>형식<select value={format} onChange={event => setFormat(event.target.value as ModelFormat)} disabled={busy !== null}>
          {formats.map(value => <option key={value} value={value}>{formatLabels[value]}</option>)}
        </select></label>
        <label>검색어 (선택)<input type="search" value={query} maxLength={100} placeholder="예: Qwen3, gemma" onChange={event => setQuery(event.target.value)} disabled={busy !== null} /></label>
        <button type="submit" disabled={busy !== null}>{busy === 'search' ? '검색 중…' : '검색'}</button>
      </form>
      {busy === 'search' && <p className="notice" role="status">Hugging Face에서 모델 정보를 가져오고 있습니다… 저장소마다 파일 정보를 읽어 1–2분 걸릴 수 있습니다.</p>}
      {failure && <ErrorNotice error={failure.error} title={failure.action === 'search' ? '모델을 검색하지 못했습니다.' : '카탈로그에 추가하지 못했습니다.'}
        onRetry={() => void (failure.action === 'search' ? search() : addSelected())}>
        {failure.action === 'import' && failure.error instanceof ApiError && failure.error.status === 404
          && <p className="field-help">검색 결과는 24시간 동안만 유지됩니다. 다시 검색한 뒤 추가해 주세요.</p>}
      </ErrorNotice>}
      {discovery && <>
        <Results discovery={discovery} selected={selected} busy={busy !== null}
          onToggle={modelId => setSelected(current => current.includes(modelId) ? current.filter(item => item !== modelId) : [...current, modelId])} />
        {discovery.found.length > 0 && <div className="discovery-actions">
          <button type="button" className="confirm-button" disabled={!selected.length || busy !== null} onClick={() => void addSelected()}>
            {busy === 'import' ? '추가 중…' : `카탈로그에 추가 (${selected.length})`}
          </button>
          <span className="field-help">실측이 없는 모델은 추천 결과에 ‘추정’으로 표시됩니다.</span>
        </div>}
        {imported.length > 0 && <p className="notice" role="status">{imported.length}개 모델을 카탈로그에 추가했습니다. 추천을 다시 계산합니다.</p>}
      </>}
    </section>
  </details>
}
