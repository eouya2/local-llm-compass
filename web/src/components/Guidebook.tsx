import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import type { Guidebook as GuidebookContent } from '../api/types'
import ErrorNotice from './ErrorNotice'
import './Guide.css'

// guidebook-v1 uses blank-line blocks, not arbitrary Markdown or HTML.
function ChapterBody({ text }: { text: string }) {
  return text.trim().split(/\r?\n\s*\r?\n/).map((block, index) => {
    const lines = block.split(/\r?\n/)
    if (lines.length === 1 && block.startsWith('### ')) return <h4 key={index}>{block.slice(4)}</h4>
    if (lines.every(line => /^\d+\.\s+/.test(line))) {
      return <ol key={index} start={parseInt(lines[0], 10)}>{lines.map((line, i) => <li key={i}>{line.replace(/^\d+\.\s+/, '')}</li>)}</ol>
    }
    if (lines.every(line => line.startsWith('- '))) {
      return <ul key={index}>{lines.map((line, i) => <li key={i}>{line.slice(2)}</li>)}</ul>
    }
    return <p key={index}>{block}</p>
  })
}

function searchable(text: string) {
  return text.normalize('NFC').toLowerCase()
}

function excerpt(text: string, query: string) {
  const line = text.split(/\r?\n/).find(line => searchable(line).includes(query))
  if (!line) return null
  const plain = line.normalize('NFC').replace(/^(### |- |\d+\.\s+)/, '')
  const hit = Math.max(0, searchable(plain).indexOf(query))
  const start = Math.max(0, hit - 24)
  const end = Math.min(plain.length, hit + query.length + 48)
  return `${start ? '…' : ''}${plain.slice(start, end)}${end < plain.length ? '…' : ''}`
}

export default function Guidebook() {
  const [content, setContent] = useState<GuidebookContent | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
  const [query, setQuery] = useState('')
  const [opened, setOpened] = useState<string | null>(null)
  const searchInput = useRef<HTMLInputElement>(null)
  useEffect(() => {
    const controller = new AbortController()
    api.getGuidebook(controller.signal).then(value => {
      if (!controller.signal.aborted) { setContent(value); setError(null) }
    }, failure => { if (!controller.signal.aborted) setError(failure) })
    return () => controller.abort()
  }, [attempt])
  const term = searchable(query.trim())
  const chapters = content?.chapters ?? []
  const matches = chapters.map((chapter, index) => ({ chapter, index }))
    .filter(({ chapter }) => !term || searchable(chapter.title).includes(term) || searchable(chapter.markdown).includes(term))
  return <section className="card guidebook" aria-labelledby="guidebook-title">
    <h2 id="guidebook-title">{content?.title ?? '로컬 LLM 사용 안내서'}</h2>
    <p className="guidebook-intro">지금 궁금한 질문을 펼쳐 보세요. PC를 연결하지 않아도 읽을 수 있고, 읽는 동안 파일을 받거나 모델을 실행하지 않습니다.</p>
    {!content && error === null && <p role="status">안내서를 불러오는 중…</p>}
    {error !== null && <ErrorNotice error={error} title="안내서를 불러오지 못했습니다." onRetry={() => { setError(null); setAttempt(current => current + 1) }} />}
    {content && <>
      <label className="guidebook-label" htmlFor="guidebook-search">제목·본문 검색</label>
      <div className="guidebook-search">
        <input id="guidebook-search" ref={searchInput} type="search" value={query} placeholder="예: 첫 대화, 메모리, 다운로드"
          onChange={event => { setQuery(event.target.value); setOpened(null) }} />
        {query && <button type="button" onClick={() => { setQuery(''); setOpened(null); searchInput.current?.focus() }}>검색어 지우기</button>}
      </div>
      <p className="guidebook-count" role="status">{term
        ? matches.length ? `검색 결과 ${matches.length}개` : '일치하는 장이 없습니다. 다른 단어로 찾아보세요.'
        : chapters.length ? `목차 · 전체 ${chapters.length}개 장` : '아직 등록된 장이 없습니다.'}</p>
      {matches.length > 0 && <ol className="guidebook-contents" aria-label={term ? '장 검색 결과' : '가이드북 목차'}>
        {matches.map(({ chapter, index }) => {
          const isOpen = opened === chapter.chapter_id
          const panel = `guidebook-body-${chapter.chapter_id}`
          const preview = term && !isOpen ? excerpt(chapter.markdown, term) : null
          return <li key={chapter.chapter_id}>
            <h3><button type="button" aria-expanded={isOpen} aria-controls={panel} onClick={() => setOpened(isOpen ? null : chapter.chapter_id)}>
              <span className="guidebook-number" aria-hidden="true">{String(index + 1).padStart(2, '0')}</span>
              {chapter.title}
            </button></h3>
            {preview && <p className="guidebook-excerpt">{preview}</p>}
            <div id={panel} className="guidebook-body" hidden={!isOpen}>{isOpen && <ChapterBody text={chapter.markdown} />}</div>
          </li>
        })}
      </ol>}
    </>}
  </section>
}
