import type { CandidateEvidence, EvidenceKind, MemoryBasis } from '../api/types'

type Field = 'memory' | 'speed' | 'quality'
const fields: [Field, string][] = [['memory', '메모리'], ['speed', '속도'], ['quality', '품질']]
const kinds: Record<EvidenceKind, string> = { measured: '실측', estimated: '추정' }
// An estimated memory figure says how it was estimated; a measured one stays plain 실측.
const memoryBases: Partial<Record<MemoryBasis, string>> = { fitted: '모델 기반 추정', extrapolated: '외삽 추정', borrowed: '타 장비 실측 차용 추정' }
const memoryTitles: Partial<Record<MemoryBasis, string>> = {
  fitted: '모델과 설정으로 계산한 메모리이며 실행 실측값이 아닙니다.',
  extrapolated: '이 문맥 길이는 실측하지 않아 같은 장비의 더 짧은 문맥 실측에 KV 캐시 증가분을 더했습니다.',
  borrowed: '이 장비 계열에서 실측하지 않아 다른 장비 계열의 실측값을 사용했습니다.',
}
// A training candidate borrows from the same model and recipe measured on the bundled sample dataset.
const SAMPLE_DATASET = { label: '예제 데이터 실측 차용', title: '이 데이터 파일로는 재지 않았고, 같은 모델·학습 설정을 예제 데이터로 잰 값을 사용했습니다.' }

/** One 실측/추정 badge per evidence field (C8); nothing for a field without a value or an older server. */
export default function EvidenceBadges({ evidence, training = false }: { evidence?: CandidateEvidence | null; training?: boolean }) {
  if (!evidence) return null
  const shown = fields.filter(([field]) => evidence[field])
  if (!shown.length) return null
  return <ul className="evidence-badges" aria-label="수치 근거">{shown.map(([field, label]) => {
    const kind = evidence[field] as EvidenceKind
    const basis = field === 'memory' && kind === 'estimated' && evidence.memory_basis ? evidence.memory_basis : null
    const sample = training && basis === 'borrowed'
    return <li key={field} className={`evidence-badge is-${kind}`} title={sample ? SAMPLE_DATASET.title : (basis && memoryTitles[basis]) || undefined}>
      {label} {sample ? SAMPLE_DATASET.label : (basis && memoryBases[basis]) || kinds[kind]}
    </li>
  })}</ul>
}
