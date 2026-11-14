import { useEffect, useRef, useState } from 'react'
import { api, poll, timing } from '../api/client'
import { formatTime } from '../api/format'
import type { Host } from '../api/types'
import ErrorNotice from '../components/ErrorNotice'

type Props = {
  host: Host | null
  onConnected: (host: Host) => void
  onNext: () => void
}

// The one-time secret lives only in this component's state: never in App state, storage or logs.
type Registration = { hostId: string; runnerId: string; expiresAt: string; secret: string }

const connectionLabels: Record<Host['connection'], string> = { online: '연결됨', offline: '연결 끊김', never_connected: '연결 전' }
const WORKSPACE = '~/compass-jobs'

function agentCommand(origin: string, hostId: string, runnerId: string) {
  const insecure = origin.startsWith('http://') ? ' --allow-insecure-loopback' : ''
  return `python -m compass_agent connect --server-url ${origin}${insecure} --host-id ${hostId} --runner-id ${runnerId} `
    + `--heartbeat-interval 5 --enrollment-secret-stdin --job-workspace ${WORKSPACE}`
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false)
  return <button type="button" className="cancel-button" onClick={() => {
    void navigator.clipboard?.writeText(text).then(() => setCopied(true), () => setCopied(false))
  }}>{copied ? '복사됨 ✓' : label}</button>
}

export default function ConnectPage({ host, onConnected, onNext }: Props) {
  const [hosts, setHosts] = useState<Host[] | null>(null)
  const [listError, setListError] = useState<unknown>(null)
  const [listVersion, setListVersion] = useState(0)
  const [name, setName] = useState('내 PC')
  const [registering, setRegistering] = useState(false)
  const [registerError, setRegisterError] = useState<unknown>(null)
  const [registration, setRegistration] = useState<Registration | null>(null)
  const [waiting, setWaiting] = useState<Host | null>(null)
  const [waitError, setWaitError] = useState<unknown>(null)
  const [waitVersion, setWaitVersion] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    api.listHosts(controller.signal).then(setHosts, error => { if (!controller.signal.aborted) setListError(error) })
    return () => controller.abort()
  }, [listVersion])

  // Latest callback without restarting the poll when the parent re-renders.
  const connectedCallback = useRef(onConnected)
  useEffect(() => { connectedCallback.current = onConnected })

  const waitingId = waiting?.host_id
  useEffect(() => {
    if (!waitingId) return
    const controller = new AbortController()
    poll(() => api.getHost(waitingId, controller.signal), value => value.connection === 'online', timing.connectTimeoutMs,
      controller.signal, value => setWaiting(value))
      .then(online => {
        setRegistration(null)
        setWaiting(null)
        setHosts(current => current && [online, ...current.filter(item => item.host_id !== online.host_id)])
        connectedCallback.current(online)
      }, error => { if (!controller.signal.aborted) setWaitError(error) })
    return () => controller.abort()
  }, [waitingId, waitVersion])

  function chooseHost(item: Host) {
    setRegistration(null)
    setWaitError(null)
    if (item.connection === 'online') {
      setWaiting(null)
      onConnected(item)
    } else {
      setWaiting(item)
    }
  }

  async function register() {
    const trimmed = name.trim()
    if (!trimmed) return
    setRegistering(true)
    setRegisterError(null)
    try {
      const created = await api.createHost(trimmed)
      const runner = await api.createAgentRunner(created.host_id, `${trimmed}-agent`)
      setRegistration({ hostId: created.host_id, runnerId: runner.runner.runner_id, expiresAt: runner.expires_at, secret: runner.enrollment_secret })
      setHosts(current => [created, ...(current ?? [])])
      setWaitError(null)
      setWaiting(created)
    } catch (error) {
      setRegisterError(error)
    } finally {
      setRegistering(false)
    }
  }

  const connected = host?.connection === 'online' ? host : null
  const command = registration ? agentCommand(window.location.origin, registration.hostId, registration.runnerId) : ''

  return <section className="connect-page">
    <p className="page-description">이 PC에서 에이전트를 실행하면 하드웨어 진단과 모델 실행을 이 화면에서 진행할 수 있습니다. 이미 등록한 PC를 고르거나 새로 등록해 주세요.</p>

    <section className="card">
      <h3>등록된 PC</h3>
      {listError !== null && <ErrorNotice error={listError} title="PC 목록을 불러오지 못했습니다." onRetry={() => { setListError(null); setListVersion(v => v + 1) }} />}
      {hosts === null && listError === null && <p className="notice" role="status">PC 목록을 불러오고 있습니다.</p>}
      {hosts?.length === 0 && <p className="notice">등록된 PC가 없습니다. 아래에서 이 PC를 등록해 주세요.</p>}
      {hosts?.map(item => <div className="info-row host-row" key={item.host_id}>
        <span>{item.name} <small className="host-id">{item.host_id}</small></span>
        <strong className={item.connection === 'online' ? 'connection-online' : 'unknown'}>{connectionLabels[item.connection]}</strong>
        <button type="button" className="cancel-button" aria-label={`${item.name} 사용`} aria-pressed={connected?.host_id === item.host_id || waiting?.host_id === item.host_id} onClick={() => chooseHost(item)}>이 PC 사용</button>
      </div>)}
    </section>

    <section className="card">
      <h3>새 PC 등록</h3>
      <div className="form-field">
        <label htmlFor="host-name">PC 이름</label>
        <input id="host-name" type="text" value={name} maxLength={100} onChange={event => setName(event.target.value)} />
      </div>
      <div className="button-group"><button type="button" className="confirm-button" disabled={registering || !name.trim()} onClick={() => void register()}>{registering ? '등록 중…' : 'PC 등록'}</button></div>
      {registerError !== null && <ErrorNotice error={registerError} title="PC를 등록하지 못했습니다." onRetry={() => void register()} />}
    </section>

    {registration && <section className="card agent-setup" aria-label="에이전트 실행 방법">
      <h3>에이전트 실행</h3>
      <p className="notice" role="note"><strong>아래 등록 비밀값은 지금 한 번만 표시됩니다.</strong> 저장되지 않으며, 이 화면을 벗어나면 다시 볼 수 없습니다. {formatTime(registration.expiresAt)}까지 한 번 사용할 수 있습니다.</p>
      <ol className="agent-steps">
        <li>작업 폴더를 만듭니다: <code>mkdir -p -m 700 {WORKSPACE}</code></li>
        <li>에이전트를 설치한 Python 환경(<code>pip install './agent[plan]'</code>)의 터미널에서 다음 명령을 실행합니다.
          <pre className="command-block">{command}</pre>
          <CopyButton text={command} label="명령 복사" />
        </li>
        <li>명령이 비밀값을 기다리면 아래 등록 비밀값을 붙여 넣고 Enter를 누릅니다.
          <pre className="command-block secret-block" aria-label="등록 비밀값">{registration.secret}</pre>
          <CopyButton text={registration.secret} label="비밀값 복사" />
        </li>
      </ol>
    </section>}

    {waiting && waitError === null && <p className="notice" role="status">에이전트 연결을 기다리고 있습니다… ({waiting.name}: {connectionLabels[waiting.connection]})</p>}
    {waiting && waitError !== null && <ErrorNotice error={waitError} title="에이전트 연결을 확인하지 못했습니다." onRetry={() => { setWaitError(null); setWaitVersion(v => v + 1) }} />}
    {connected && <p className="notice connected-notice" role="status">✓ {connected.name} 연결됨 · 에이전트가 이 PC에서 실행 중입니다.</p>}

    <div className="wizard-actions"><span className="status-text">{connected ? '다음 단계에서 하드웨어를 진단합니다.' : '에이전트가 연결되면 다음 단계로 진행할 수 있습니다.'}</span><button type="button" className="confirm-button" disabled={!connected} onClick={onNext}>다음 →</button></div>
  </section>
}
