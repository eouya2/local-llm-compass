import type { CandidateEvidence, EvidenceKind } from '../api/types'

const fields: [keyof CandidateEvidence, string][] = [['memory', '메모리'], ['speed', '속도'], ['quality', '품질']]
const kinds: Record<EvidenceKind, string> = { measured: '실측', estimated: '추정' }

/** One 실측/추정 badge per evidence field (C8); nothing for a field without a value or an older server. */
export default function EvidenceBadges({ evidence }: { evidence?: CandidateEvidence | null }) {
  if (!evidence) return null
  const shown = fields.filter(([field]) => evidence[field])
  if (!shown.length) return null
  return <ul className="evidence-badges" aria-label="수치 근거">{shown.map(([field, label]) => {
    const kind = evidence[field] as EvidenceKind
    return <li key={field} className={`evidence-badge is-${kind}`}>{label} {kinds[kind]}</li>
  })}</ul>
}
