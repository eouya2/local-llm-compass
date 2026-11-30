import { useEffect, useRef, useState } from 'react'
import { api, sleep, timing } from '../api/client'
import { formatProgress, formatTokensPerSecond } from '../api/format'
import type { Progress } from '../api/format'
import type { ChatMessage, Job } from '../api/types'
import ErrorNotice from './ErrorNotice'

const MAX_MESSAGE_LENGTH = 8000
const MESSAGE_PAGE_SIZE = 200

/** Messages by id in server order: a fresh copy of a known message replaces it. */
function merge(current: ChatMessage[], fresh: ChatMessage[]) {
  const byId = new Map(current.map(message => [message.message_id, message]))
  for (const message of fresh) byId.set(message.message_id, message)
  return [...byId.values()]
}

function Reply({ message }: { message: ChatMessage }) {
  const { performance } = message
  return <li className="chat-message chat-assistant">
    <span className="chat-role">모델</span>
    {message.status === 'failed' && <p className="chat-failed">답변을 만들지 못했습니다.</p>}
    {message.content && <p className="chat-content">{message.content}</p>}
    {performance && <span className="chat-speed">생성 {formatTokensPerSecond(performance.generation_tokens_per_second)} tok/s
      {performance.prompt_tokens_per_second !== null && ` · 프롬프트 처리 ${formatTokensPerSecond(performance.prompt_tokens_per_second)} tok/s`}
      {` · 토큰 ${performance.generated_tokens}개`}</span>}
  </li>
}

/** `progress`: the agent's latest step while the job runs (download, verify, load), when it reports one. */
type Props = { job: Job; finished: boolean; agentOffline?: boolean; progress?: Progress | null }

/** Poll new messages by cursor, draining every saved page even after a job has ended.
 * Sends one message at a time; 대화 종료 cancels the job. */
export default function ChatPanel({ job, finished, agentOffline = false, progress = null }: Props) {
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [pollError, setPollError] = useState<unknown>(null)
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [sendError, setSendError] = useState<unknown>(null)
  const [endRequested, setEndRequested] = useState(false)
  const [endError, setEndError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
  const finishedRef = useRef(finished)
  useEffect(() => { finishedRef.current = finished }, [finished])

  const jobId = job.job_id
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    let after: string | null = null
    void (async () => {
      for (;;) {
        const last = finishedRef.current
        try {
          const { messages: fresh } = await api.getChatMessages(jobId, after, signal)
          if (signal.aborted) return
          if (fresh.length > 0) {
            const next = fresh[fresh.length - 1].message_id
            if (fresh.length === MESSAGE_PAGE_SIZE && next === after) throw new Error('Chat message cursor did not advance')
            after = next
            setMessages(current => merge(current, fresh))
          }
          setPollError(null)
          if (fresh.length === MESSAGE_PAGE_SIZE) continue
        } catch (failure) {
          if (signal.aborted) return
          setPollError(failure)
        }
        if (last) return
        try { await sleep(timing.chatPollMs, signal) } catch { return }
      }
    })()
    return () => controller.abort()
  }, [jobId, attempt])

  const replied = new Set(messages.map(message => message.reply_to).filter(Boolean))
  const unanswered = messages.filter(message => message.role === 'user' && !replied.has(message.message_id))
  const answered = messages.filter(message => message.role === 'assistant' && message.status === 'answered')
  const speeds = answered.flatMap(message => message.performance ? [message.performance.generation_tokens_per_second] : [])
  const open = !finished
  const ending = endRequested || job.cancel_requested
  const content = draft.trim()
  const canSend = open && !agentOffline && !ending && !sending && unanswered.length === 0 && content.length > 0 && draft.length <= MAX_MESSAGE_LENGTH
  const idleMinutes = Math.round((job.input?.idle_timeout_seconds ?? 600) / 60)

  async function send() {
    if (!canSend) return
    setSending(true)
    setSendError(null)
    try {
      const created = await api.sendChatMessage(jobId, { content })
      setMessages(current => merge(current, [created]))
      setDraft('')
    } catch (failure) {
      setSendError(failure)
    } finally {
      setSending(false)
    }
  }

  async function end() {
    setEndError(null)
    setEndRequested(true)
    try { await api.cancelJob(jobId) } catch (failure) { setEndRequested(false); setEndError(failure) }
  }

  return <section className="card" aria-label="대화">
    <h3>2. 대화</h3>
    <p className="field-help">모델을 메모리에 올려 둔 채 답변합니다. 마지막 메시지 뒤 {idleMinutes}분 동안 새 메시지가 없으면 대화가 자동으로 끝납니다.</p>
    <p className="notice" role="note" aria-label="대화 기능 범위">로컬 모델과의 텍스트 대화입니다. 런타임 에이전트는 진단·승인된 모델 실행을 담당하며, 모델이 로컬 파일을 읽거나 수정하고 셸 명령을 실행하는 도구는 연결되어 있지 않습니다. 답변이 온다는 사실은 로컬 도구 연결을 뜻하지 않습니다.</p>
    {answered.length > 0 && <div className="info-row"><span>답변</span><strong>{answered.length}개{speeds.length > 0 && ` · 평균 생성 속도 ${formatTokensPerSecond(speeds.reduce((sum, value) => sum + value, 0) / speeds.length)} tok/s`}</strong></div>}
    {messages.length === 0 ? <p className="field-help">대화 내용을 불러오고 있습니다.</p> : <ol className="chat-log" aria-label="대화 기록">
      {messages.map(message => message.role === 'user'
        ? <li key={message.message_id} className="chat-message chat-user"><span className="chat-role">나</span><p className="chat-content">{message.content}</p></li>
        : <Reply key={message.message_id} message={message} />)}
    </ol>}
    {unanswered.length > 0 && <p className="chat-waiting" role="status">{finished
      ? job.status === 'failed' ? '서버 작업이 실패해 답변을 받지 못했습니다. 실행 결과의 실패 코드를 확인하세요.'
        : job.status === 'timed_out' ? '서버 작업의 시간이 초과되어 답변을 받지 못했습니다.'
        : '대화가 끝나 답변을 받지 못했습니다.'
      : agentOffline ? '에이전트 연결 복구를 기다립니다. 서버에 대기 중인 메시지는 그대로 유지됩니다.'
        : job.status === 'queued' ? '서버 작업이 대기 중입니다. 에이전트가 작업을 가져오면 모델 준비와 답변을 시작합니다.'
        : progress && progress.phase !== 'ready' ? `${formatProgress(progress)}…`
        : answered.length === 0 ? '런타임과 모델을 준비하고 첫 답변을 만들고 있습니다. 처음 실행할 때는 내려받기 때문에 오래 걸립니다.' : '답변을 만들고 있습니다…'}</p>}
    {pollError !== null && <ErrorNotice error={pollError} title={finished ? '대화 내용을 가져오지 못했습니다.' : '대화 내용을 가져오지 못했습니다. 계속 다시 시도합니다.'} onRetry={() => setAttempt(value => value + 1)} />}
    {open ? <>
      <div className="form-field">
        <label htmlFor="chat-message">메시지</label>
        <textarea id="chat-message" rows={3} maxLength={MAX_MESSAGE_LENGTH} value={draft} disabled={ending} placeholder="Enter로 보내기 · Shift+Enter로 줄바꿈"
          onChange={event => setDraft(event.target.value)}
          onKeyDown={event => {
            // Korean IME: Enter that commits a composition must not send the message.
            if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void send() }
          }} />
      </div>
      <div className="button-group">
        <button type="button" className="cancel-button" disabled={ending} onClick={() => void end()}>{ending ? '종료 요청됨' : '대화 종료'}</button>
        <button type="button" className="confirm-button" disabled={!canSend} onClick={() => void send()}>{sending ? '보내는 중…' : '보내기'}</button>
      </div>
      {ending && <p className="field-help">대화 종료를 요청했습니다. 에이전트가 모델을 내리면 끝납니다.</p>}
    </> : <p className="field-help">대화가 끝났습니다.</p>}
    {sendError !== null && <ErrorNotice error={sendError} title="메시지를 보내지 못했습니다." />}
    {endError !== null && <ErrorNotice error={endError} title="대화를 종료하지 못했습니다." />}
  </section>
}
