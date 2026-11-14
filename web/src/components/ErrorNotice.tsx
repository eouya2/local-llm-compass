import type { ReactNode } from 'react'
import { describeError, errorDetail } from '../api/errors'

export default function ErrorNotice({ error, title, onRetry, children }: { error: unknown; title: string; onRetry?: () => void; children?: ReactNode }) {
  const detail = errorDetail(error)
  return <div className="notice error-notice" role="alert">
    <strong>{title}</strong>
    <p>{describeError(error)}</p>
    {detail && <p className="field-help">서버 응답: {detail}</p>}
    {(onRetry || children) && <div className="button-group">{children}{onRetry && <button type="button" className="cancel-button" onClick={onRetry}>다시 시도</button>}</div>}
  </div>
}
