import type { JobResult } from '../api/types'
import { api } from '../api/client'
import { formatBytes } from '../api/format'

/** Adapter files the agent uploaded: the server re-hashes them before every download. */
export function AdapterDownloads({ result }: { result: JobResult }) {
  const adapters = result.artifacts.filter(item => item.kind === 'adapter')
  if (adapters.length === 0) return null
  return <section aria-label="어댑터 파일"><h4>어댑터 파일</h4><p className="field-help">에이전트가 학습 직후 서버에 올린 LoRA 어댑터입니다. 내려받은 파일의 SHA-256이 아래 값과 같은지 확인하세요.</p><ul className="artifact-list">{adapters.map(item => <li key={item.artifact_id}>{item.stored
    ? <a href={api.artifactDownloadUrl(result.job_id, item.artifact_id)} download={item.file_name ?? undefined}>{item.file_name ?? item.artifact_id} 내려받기</a>
    : <span>{item.file_name ?? '어댑터 파일'} · 서버에 보관되지 않음(학습한 PC의 에이전트 작업 폴더에만 있음)</span>} · {formatBytes(item.size_bytes)}<br /><code>{item.checksum}</code></li>)}</ul></section>
}

export default function TrainingResults({ result }: { result: JobResult }) {
  const metrics = result.training_metrics
  if (!metrics) return <p className="notice">전후 학습 측정 결과가 보고되지 않았습니다. 성공 상태만으로 학습 효과가 검증되었다고 판단하지 마세요.</p>
  // validation_prompt_responses: no prompt has expected keywords (an owner's uploaded dataset), so nothing is scored.
  const scored = metrics.evaluation_scope !== 'validation_prompt_responses'
  const keyed = metrics.eval_results.filter(item => item.expected_keywords.length > 0).length
  const hitRate = (hits: number) => keyed > 0 ? `${hits}/${keyed} (${(hits / keyed * 100).toFixed(1)}%)` : '평가 항목 없음'
  return <section aria-label="학습 전후 비교"><h4>학습 전후 비교</h4><p className="notice">{scored
    ? '동일한 greedy 설정으로 비교한 학습 사실 암기 평가입니다. 키워드 적중률 상승은 일반 지능·범용 성능 향상을 뜻하지 않습니다. 학습 내용과 겹치지 않는 별도 데이터로 확인하세요.'
    : '학습에 쓰지 않은 검증 질문의 응답을 전후로 비교합니다 · 자동 채점 없음'}</p><dl className="rec-values">{[
    ...(scored ? [['키워드 적중률 · 전', hitRate(metrics.keyword_hits_before)], ['키워드 적중률 · 후', hitRate(metrics.keyword_hits_after)]] : []),
    ['검증 손실 · 전', metrics.validation_loss_before ?? '미보고'], ['검증 손실 · 후', metrics.validation_loss_after ?? '미보고'],
    ['학습 시간', metrics.seconds == null ? '미보고' : `${metrics.seconds.toFixed(2)}초`], ['반복당 시간', metrics.seconds_per_iter == null ? '미보고' : `${metrics.seconds_per_iter.toFixed(3)}초`],
    ['최대 프레임워크 메모리', formatBytes(metrics.peak_memory_bytes)], ['최대 RSS', formatBytes(metrics.peak_rss_bytes)], ['어댑터 크기', formatBytes(metrics.adapter_bytes)],
  ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl><p className="field-help">검증 손실은 낮을수록 해당 검증 텍스트 예측이 좋아졌다는 뜻입니다.{scored && ' 적중률은 정답 키워드 확인에 불과하며 문장의 정확성 전체를 채점하지 않습니다.'}</p><AdapterDownloads result={result} /><div className="comparison-scroll"><table><caption>같은 프롬프트에 대한 학습 전후 출력</caption><thead><tr><th>{scored ? '평가 프롬프트·기대 키워드' : '검증 질문'}</th><th>학습 전</th><th>학습 후</th></tr></thead><tbody>{metrics.eval_results.map((item, i) => <tr key={i}><th>{item.prompt}<p className="field-help">{item.expected_keywords.length > 0 ? item.expected_keywords.join(', ') : '자동 채점 없음 · 두 답변을 직접 비교하세요'}</p></th><td><pre className="output-preview">{item.before}</pre></td><td><pre className="output-preview">{item.after}</pre></td></tr>)}</tbody></table></div></section>
}
