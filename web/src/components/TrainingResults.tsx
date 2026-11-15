import type { JobResult } from '../api/types'
import { formatBytes } from '../api/format'

export default function TrainingResults({ result }: { result: JobResult }) {
  const metrics = result.training_metrics
  if (!metrics) return <p className="notice">전후 학습 측정 결과가 보고되지 않았습니다. 성공 상태만으로 학습 효과가 검증되었다고 판단하지 마세요.</p>
  const hitRate = (hits: number) => metrics.eval_items > 0 ? `${hits}/${metrics.eval_items} (${(hits / metrics.eval_items * 100).toFixed(1)}%)` : '평가 항목 없음'
  return <section aria-label="학습 전후 비교"><h4>학습 전후 비교</h4><p className="notice">동일한 greedy 설정으로 비교한 학습 사실 암기 평가입니다. 키워드 적중률 상승은 일반 지능·범용 성능 향상을 뜻하지 않습니다. 학습 내용과 겹치지 않는 별도 데이터로 확인하세요.</p><dl className="rec-values">{[
    ['키워드 적중률 · 전', hitRate(metrics.keyword_hits_before)], ['키워드 적중률 · 후', hitRate(metrics.keyword_hits_after)],
    ['검증 손실 · 전', metrics.validation_loss_before ?? '미보고'], ['검증 손실 · 후', metrics.validation_loss_after ?? '미보고'],
    ['학습 시간', metrics.seconds == null ? '미보고' : `${metrics.seconds.toFixed(2)}초`], ['반복당 시간', metrics.seconds_per_iter == null ? '미보고' : `${metrics.seconds_per_iter.toFixed(3)}초`],
    ['최대 프레임워크 메모리', formatBytes(metrics.peak_memory_bytes)], ['최대 RSS', formatBytes(metrics.peak_rss_bytes)], ['어댑터 크기', formatBytes(metrics.adapter_bytes)],
  ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl><p className="field-help">검증 손실은 낮을수록 해당 검증 텍스트 예측이 좋아졌다는 뜻입니다. 적중률은 정답 키워드 확인에 불과하며 문장의 정확성 전체를 채점하지 않습니다.</p>{result.artifacts.filter(item => item.kind === 'adapter').map(item => <p key={item.artifact_id}>어댑터 SHA-256 <code>{item.checksum}</code></p>)}<div className="comparison-scroll"><table><caption>같은 프롬프트에 대한 학습 전후 출력</caption><thead><tr><th>평가 프롬프트·기대 키워드</th><th>학습 전</th><th>학습 후</th></tr></thead><tbody>{metrics.eval_results.map((item, i) => <tr key={i}><th>{item.prompt}<p className="field-help">{item.expected_keywords.join(', ')}</p></th><td><pre className="output-preview">{item.before}</pre></td><td><pre className="output-preview">{item.after}</pre></td></tr>)}</tbody></table></div></section>
}
