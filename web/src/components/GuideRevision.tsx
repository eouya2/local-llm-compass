import { useState } from 'react'
import type { ReactNode } from 'react'
import type { Configuration } from '../api/types'
import { GUIDE_KEYS, currentOf, fallbackOf, revisionAnchor, revisionsOf, reviewRoleLabels, verificationLabels } from '../guide/publishing'
import type { Review, Revision } from '../guide/publishing'

const statusLabels: Record<Revision['status'], string> = { published: '발행됨', withdrawn: '철회됨' }
const isPending = (review: Review) => review.status === 'pending'

/** Revision id, status, publish date, applicability, verification labels, reviews and automated checks. */
export function RevisionMeta({ revision, configuration = null }: { revision: Revision; configuration?: Configuration | null }) {
  const pending = revision.reviews.filter(isPending).map(review => reviewRoleLabels[review.role])
  const { applicability } = revision
  return <div className="revision-meta" role="group" aria-label={`${revision.id} 발행 정보`}>
    <p className="revision-line">
      <code>{revision.id}</code> · {statusLabels[revision.status]} · 발행 {revision.publishedAt} · {revision.commit ? `커밋 ${revision.commit}` : '이번 변경(병합 전)'}
      {revision.verification.map((claim, index) => <span key={index} className={`revision-label label-${claim.label}`}>{claim.label}</span>)}
      {pending.length > 0 && <span className="revision-pending">검수 대기(pending): {pending.join(' · ')}</span>}
    </p>
    <p className="revision-line">적용: {applicability.os} · {applicability.runner} · 설정 {applicability.configVersion}</p>
    <details className="revision-details">
      <summary>적용 조건·검증·검수 기록</summary>
      <dl className="guide-terms">
        <dt>적용 조건</dt>
        <dd>OS: {applicability.os}<br />runner/backend: {applicability.runner}<br />
          모델 revision: {applicability.modelRevision}{configuration && <> (이 설정: <code>{configuration.model_revision.slice(0, 12)}</code>)</>}<br />
          설정 버전: {applicability.configVersion}{configuration && ` (이 설정: ${configuration.schema_version})`}</dd>
        <dt>검증 표기</dt>
        <dd><ul className="guide-list">{revision.verification.map((claim, index) => <li key={index}>
          <strong>{verificationLabels[claim.label]}</strong> — {claim.scope} · 출처 <code>{claim.source}</code> · 근거일 {claim.evidenceDate ?? '날짜 없음'}
        </li>)}</ul></dd>
        <dt>역할별 검수</dt>
        <dd><ul className="guide-list">{revision.reviews.map(review => <li key={review.role}>
          {reviewRoleLabels[review.role]}: {review.status === 'approved'
            ? `승인 · ${review.reviewer} · ${review.reviewedAt} · ${review.record}`
            : '대기(pending) — 해당 역할의 검수 기록이 아직 없습니다'}
        </li>)}</ul></dd>
        {revision.reproduction.length > 0 && <>
          <dt>자동 재현 확인 (작성자가 실행 · 사람 검수 아님)</dt>
          <dd><ul className="guide-list">{revision.reproduction.map(item => <li key={item.command}>
            <code>{item.command}</code> · {item.checkedAt} · {item.result === 'pass' ? '통과' : '실패'} · {item.observed} · 기록 <code>{item.evidence}</code>
          </li>)}</ul></dd>
        </>}
      </dl>
    </details>
  </div>
}

type RevisionSelection = { revisions: Revision[]; current: Revision | null; shown: Revision | null; select: (id: string | null) => void }

/** One key's selected revision; an earlier revision can be selected (restored) on this screen only. */
function useRevision(revisions: Revision[]): RevisionSelection {
  const [selected, setSelected] = useState<string | null>(null)
  const current = currentOf(revisions)
  const shown = revisions.find(revision => revision.id === selected) ?? current
  return { revisions, current, shown, select: setSelected }
}

/** Withdrawal reason with a link to the replacement or previous revision, the history picker and the way back. */
function RevisionHistory({ itemKey, selection }: { itemKey: string; selection: RevisionSelection }) {
  const { revisions, current, shown, select } = selection
  if (!shown) return null
  const fallback = shown.status === 'withdrawn' ? fallbackOf(shown, revisions) : null
  const replacement = fallback !== null && fallback.id === shown.withdrawn?.replacedBy
  return <>
    {shown.withdrawn && <div className="notice withdrawn-notice" role="note" aria-label={`${shown.id} 철회`}>
      <strong>철회된 revision</strong> ({shown.withdrawn.at}) 사유: {shown.withdrawn.reason}{' '}
      {fallback
        ? <a href={`#${revisionAnchor(itemKey)}`} onClick={() => select(fallback.id)}>{replacement ? '대체' : '이전'} revision {fallback.id} 보기</a>
        : '대체하거나 되돌릴 발행 revision이 없습니다. 이 안내를 따르지 마세요.'}
    </div>}
    {revisions.length > 1 && <label className="revision-select">revision 기록{' '}
      <select value={shown.id} onChange={event => select(event.target.value)}>
        {revisions.map(revision => <option key={revision.id} value={revision.id}>{revision.id} · {statusLabels[revision.status]} · {revision.publishedAt}</option>)}
      </select>
    </label>}
    {current && shown.id !== current.id && <p className="field-help" role="status">
      {shown.id}을(를) 이 화면에서만 복구해 표시하고 있습니다. 서버나 다른 화면의 가이드는 바뀌지 않습니다.{' '}
      <button type="button" className="link-button" onClick={() => select(null)}>현재 revision {current.id}로 돌아가기</button>
    </p>}
  </>
}

/** A revisioned content item (configuration key or failure code) rendered through `children`. */
export function RevisionedContent({ itemKey, revisions = revisionsOf(itemKey), configuration = null, children }: {
  itemKey: string; revisions?: Revision[]; configuration?: Configuration | null; children: (revision: Revision) => ReactNode
}) {
  const selection = useRevision(revisions)
  if (!selection.shown) return null
  return <div className="revisioned" id={revisionAnchor(itemKey)}>
    {children(selection.shown)}
    <RevisionHistory itemKey={itemKey} selection={selection} />
    <RevisionMeta revision={selection.shown} configuration={configuration} />
  </div>
}

/** Every key's current revision, its status and the reviews still pending. */
export function PublishingStatus() {
  const rows = GUIDE_KEYS.map(key => ({ key, revisions: revisionsOf(key), current: currentOf(revisionsOf(key)) }))
  const count = (status: Review['status']) => rows.reduce((sum, row) => sum + (row.current?.reviews.filter(review => review.status === status).length ?? 0), 0)
  return <details className="guide-details">
    <summary>가이드 발행·검수 현황 · 콘텐츠 키 {rows.length}개 · 검수 승인 {count('approved')}건 · 검수 대기 {count('pending')}건</summary>
    <p className="field-help">검수 승인은 해당 역할(하드웨어·추천)의 검수자가 직접 기록할 때만 바뀝니다. 작성자가 실행한 자동 재현 확인은 검수 승인이 아닙니다.</p>
    <div className="guide-scroll"><table className="guide-table">
      <caption className="sr-only">가이드 콘텐츠 키별 현재 revision과 검수 상태</caption>
      <thead><tr><th scope="col">콘텐츠 키</th><th scope="col">현재 revision</th><th scope="col">검증 표기</th><th scope="col">검수</th><th scope="col">이력</th></tr></thead>
      <tbody>{rows.map(({ key, revisions, current }) => {
        const withdrawn = revisions.filter(revision => revision.status === 'withdrawn').length
        return <tr key={key}>
          <th scope="row"><code>{key}</code></th>
          <td>{current ? `${current.id} · ${statusLabels[current.status]} · ${current.publishedAt}` : '없음'}</td>
          <td>{current?.verification.map(claim => claim.label).join(' · ')}</td>
          <td>{current?.reviews.map(review => `${reviewRoleLabels[review.role]} ${review.status === 'approved' ? '승인' : '대기'}`).join(' · ')}</td>
          <td>revision {revisions.length}개{withdrawn > 0 ? ` · 철회 ${withdrawn}개` : ''}</td>
        </tr>
      })}</tbody>
    </table></div>
  </details>
}
