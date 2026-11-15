import type { Candidate, GenerationDefaults, MetricSource } from '../api/types'

const sources: Record<MetricSource, string> = { measured: '자체 실측', leaderboard: '표준 리더보드', model_card: '모델 카드 · 저자 자체 보고' }
export function GenerationSettings({ defaults }: { defaults?: GenerationDefaults | null }) {
  return <section><h4>대화 생성 기본값</h4>{defaults ? <><p className="field-help">모델 게시자가 제공한 권장값이며 최적 품질을 보장하지 않습니다. 단일 실행 측정은 greedy 설정입니다.</p><dl className="rec-values">{Object.entries(defaults).filter(([key, value]) => key !== 'source' && value != null).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl><a href={defaults.source} target="_blank" rel="noreferrer">생성 설정 원문</a></> : <p className="field-help">모델별 권장값 없음 · Qwen3 비사고 모드 호환 기본값(temperature 0.7, top_p 0.8, top_k 20, min_p 0)을 사용합니다. 이 모델에서 최적화·검증된 값은 아닙니다.</p>}</section>
}
export default function ModelEvidence({ candidate }: { candidate: Candidate }) {
  const score = candidate.purpose_score
  return <section className="model-evidence"><h4>성능 수치와 출처</h4><p>{candidate.source === 'live' ? 'Hugging Face 실시간 발견' : '큐레이션 카탈로그'} · 발견 여부는 실행 검증이 아닙니다.</p>{score && <p>목적 점수 {score.value.toFixed(3)} · {sources[score.source]} · 비교 그룹 <code>{score.comparison_group}</code> · {score.benchmarks.join(', ')}</p>}{candidate.metrics?.length ? <div className="comparison-scroll"><table><thead><tr><th>벤치마크</th><th>수치</th><th>근거</th><th>비교 그룹</th></tr></thead><tbody>{candidate.metrics.map((metric, i) => <tr key={i}><th>{metric.benchmark}</th><td>{metric.value}</td><td><a href={metric.url} target="_blank" rel="noreferrer">{sources[metric.source]}</a></td><td>{metric.comparison_group}</td></tr>)}</tbody></table></div> : <p className="field-help">이 응답에는 성능 수치가 없습니다. 검증된 품질 점수로 해석하지 마세요.</p>}<GenerationSettings defaults={candidate.generation_defaults} /></section>
}
