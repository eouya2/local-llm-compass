import { useEffect, useState } from 'react'
import { api } from '../api/client'
import type { Guidebook as GuidebookContent } from '../api/types'
import ErrorNotice from './ErrorNotice'

export default function Guidebook() {
  const [content, setContent] = useState<GuidebookContent | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    api.getGuidebook(controller.signal).then(value => {
      if (!controller.signal.aborted) { setContent(value); setError(null) }
    }, failure => { if (!controller.signal.aborted) setError(failure) })
    return () => controller.abort()
  }, [attempt])
  return <section className="card" aria-label="독립 사용 안내서">
    <h2>{content?.title ?? '로컬 LLM 사용 안내서'}</h2>
    <p>모델 선택이나 진단 없이 읽는 공통 안내서입니다. 열람은 설치·동의·작업을 만들지 않습니다. 터미널에서도 같은 안내서를 오프라인으로 읽을 수 있습니다.</p>
    {!content && error === null && <p role="status">안내서를 불러오는 중…</p>}
    {error !== null && <ErrorNotice error={error} title="안내서를 불러오지 못했습니다." onRetry={() => { setError(null); setAttempt(current => current + 1) }} />}
    {content?.chapters.map(chapter => <details key={chapter.chapter_id} className="guide-section">
      <summary>{chapter.title}</summary>
      <h3>{chapter.title}</h3>
      {chapter.markdown.split('\n\n').map((paragraph, index) => <p key={index} style={{ whiteSpace: 'pre-line' }}>{paragraph}</p>)}
    </details>)}
  </section>
}
