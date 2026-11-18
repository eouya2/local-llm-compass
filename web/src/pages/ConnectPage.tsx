import { useEffect, useRef, useState } from 'react'
import { api, poll, PollTimeout, timing } from '../api/client'
import { formatTime } from '../api/format'
import type { Host, InstallCommand, InstallOs } from '../api/types'
import ErrorNotice from '../components/ErrorNotice'

type Props = {
  host: Host | null
  onConnected: (host: Host) => void
  onNext: () => void
  /** Agent-less manual-spec preview; never leads to diagnosis, plan, consent or execution. */
  onPreview?: () => void
}

const connectionLabels: Record<Host['connection'], string> = { online: '연결됨', offline: '연결 끊김', never_connected: '연결 전' }
const osTabs: [InstallOs, string][] = [['macos', 'macOS'], ['linux', 'Linux'], ['wsl', 'Windows (WSL)']]
const fileNames: Record<InstallOs, string> = { macos: 'llm-compass-install.command', linux: 'llm-compass-install.sh', wsl: 'llm-compass-install.sh' }
const terminalHints: Record<InstallOs, string> = {
  macos: '터미널을 엽니다 (Spotlight에서 “터미널” 검색, 또는 응용 프로그램 › 유틸리티 › 터미널).',
  linux: '터미널을 엽니다.',
  wsl: 'WSL2(Ubuntu) 터미널을 엽니다 (시작 메뉴에서 “Ubuntu”).',
}
// The agent's own log once the install script has started it (C14 install script layout).
const AGENT_LOG = '~/.local/share/llm-compass/agent/agent.log'
// The page keeps waiting this long after the one-time code expires: a slow first install may still connect.
const GRACE_MS = 5 * 60_000

/** The OS whose command to show first: macOS, Windows → WSL, anything else Linux. */
function detectInstallOs(): InstallOs {
  const navigatorData = navigator as Navigator & { userAgentData?: { platform?: string } }
  const platform = navigatorData.userAgentData?.platform || navigator.platform || ''
  if (/mac/i.test(platform)) return 'macos'
  if (/win/i.test(platform)) return 'wsl'
  return 'linux'
}


function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false)
  const [failed, setFailed] = useState(false)
  return <><button type="button" className="cancel-button" onClick={() => {
    setFailed(false)
    if (!navigator.clipboard) { setFailed(true); return }
    void navigator.clipboard.writeText(text).then(() => setCopied(true), () => { setCopied(false); setFailed(true) })
  }}>{copied ? '복사됨 ✓' : label}</button>{failed && <span role="alert">복사할 수 없습니다. 표시된 텍스트를 직접 선택해 복사하세요.</span>}</>
}

function remaining(ms: number) {
  const seconds = Math.max(0, Math.ceil(ms / 1000))
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`
}

function InstallSteps({ install, issuing, onRenew }: { install: InstallCommand; issuing: boolean; onRenew: () => void }) {
  const [os, setOs] = useState<InstallOs>(detectInstallOs)
  const [agreed, setAgreed] = useState(false)
  const [now, setNow] = useState(() => Date.now())
  const expiresAt = Date.parse(install.expires_at)
  const expired = now >= expiresAt
  useEffect(() => {
    if (expired) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [expired])
  const command = install.commands[os]
  return <section className="card agent-setup" aria-label="에이전트 설치">
    <h3>이 PC에 에이전트 설치</h3>
    <p className="field-help">명령 한 줄이 이 PC에 맞는 Python 환경과 에이전트를 내려받아 설치하고, 사용자 서비스로 실행합니다. 관리자 권한이나 pip 설치는 필요하지 않습니다.</p>
    <label><input type="checkbox" checked={agreed} onChange={event => setAgreed(event.target.checked)} /> 이 PC에 사용자 권한 서비스와 Python 환경을 설치하고 서버에 연결하는 데 동의합니다.</label>
    <div className="rec-tabs install-tabs" role="group" aria-label="운영체제">{osTabs.map(([value, label]) =>
      <button type="button" key={value} aria-pressed={os === value} onClick={() => setOs(value)}>{label}</button>)}</div>
    {os === 'wsl' && <p className="notice" role="note">Windows에서는 WSL2(Ubuntu) 터미널에서 실행하세요. WSL이 Windows의 127.0.0.1에 닿아야 하므로 <code>%UserProfile%\.wslconfig</code>의 <code>[wsl2]</code>에 <code>networkingMode=mirrored</code> 설정이 필요할 수 있습니다(설치 스크립트가 연결을 먼저 확인하고 안내합니다).</p>}
    <ol className="agent-steps">
      <li>{terminalHints[os]}</li>
      <li>아래 명령을 붙여 넣고 Enter를 누릅니다.
        {agreed ? <pre className="command-block" aria-label="설치 명령">{command}</pre> : <p className="notice">설치 범위를 확인하고 동의하면 명령과 다운로드가 표시됩니다.</p>}
        <div className="button-group install-actions">
          {agreed && <><CopyButton key={command} text={command} label="명령 복사" /><a className="cancel-button" href={install.downloads[os]} download={fileNames[os]}>설치 파일 내려받기 ({fileNames[os]})</a></>}
        </div>
        <p className="field-help">{os === 'macos'
          ? '다운로드만으로 실행 권한이 생기지 않습니다. 터미널에서 chmod +x 뒤 실행하거나 sh로 실행하세요. macOS 보안 경고는 파일 우클릭 → 열기 등 별도 승인이 필요할 수 있습니다.'
          : <>다운로드한 파일은 <code>sh {fileNames[os]}</code>로 실행합니다.</>}</p>
      </li>
      <li>설치 프로그램의 숨김 입력 요청에 아래 일회용 코드를 입력하세요. 코드가 셸 명령·기록에 들어가지 않게 합니다. {agreed && !expired && <><code aria-label="일회용 설치 코드">{install.install_code}</code> <CopyButton text={install.install_code} label="설치 코드 복사" /></>}</li>
      <li>설치가 끝나면 이 화면이 연결을 자동으로 확인합니다.</li>
    </ol>
    {install.limitations.map((item, i) => <p className="field-help" key={i}>{item}</p>)}
    <p className={expired ? 'notice error-notice' : 'field-help'} role={expired ? 'alert' : undefined}>{expired
      ? '설치 코드가 만료되었습니다. 아직 입력하지 않았다면 새 코드를 만들어 주세요.'
      : `설치 코드는 ${formatTime(install.expires_at)}까지(남은 시간 ${remaining(expiresAt - now)}) 한 번만 쓸 수 있습니다. 명령과 다운로드 파일에는 코드가 없습니다.`}</p>
    <div className="button-group"><button type="button" className="cancel-button" disabled={issuing} onClick={onRenew}>{issuing ? '만드는 중…' : '새 명령 만들기'}</button></div>
  </section>
}

export default function ConnectPage({ host, onConnected, onNext, onPreview }: Props) {
  const [hosts, setHosts] = useState<Host[] | null>(null)
  const [listError, setListError] = useState<unknown>(null)
  const [listVersion, setListVersion] = useState(0)
  const [name, setName] = useState('내 PC')
  const [registering, setRegistering] = useState(false)
  const [registerError, setRegisterError] = useState<unknown>(null)
  const [install, setInstall] = useState<(InstallCommand & { host_id: string }) | null>(null)
  const [issuing, setIssuing] = useState(false)
  const [installError, setInstallError] = useState<{ hostId: string; error: unknown } | null>(null)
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
  // Wait until the code's expiry + grace for a host that got a command, else the plain connect timeout.
  const installDeadline = install && install.host_id === waitingId ? Date.parse(install.expires_at) + GRACE_MS : null
  useEffect(() => {
    if (!waitingId) return
    const controller = new AbortController()
    const timeout = installDeadline === null ? timing.connectTimeoutMs : Math.max(0, installDeadline - Date.now())
    poll(() => api.getHost(waitingId, controller.signal), value => value.connection === 'online', timeout,
      controller.signal, value => setWaiting(value))
      .then(online => {
        setInstall(null)
        setWaiting(null)
        setHosts(current => current && [online, ...current.filter(item => item.host_id !== online.host_id)])
        connectedCallback.current(online)
      }, error => { if (!controller.signal.aborted) setWaitError(error) })
    return () => controller.abort()
  }, [waitingId, waitVersion, installDeadline])

  async function issue(hostId: string) {
    setIssuing(true)
    setInstallError(null)
    try {
      setInstall({ ...await api.createInstallCommand(hostId), host_id: hostId })
      setWaitError(null)
    } catch (error) {
      setInstallError({ hostId, error })
    } finally {
      setIssuing(false)
    }
  }

  function chooseHost(item: Host) {
    setInstall(current => current?.host_id === item.host_id ? current : null)
    setInstallError(null)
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
      setHosts(current => [created, ...(current ?? [])])
      setInstall(null)
      setWaitError(null)
      setWaiting(created)
      await issue(created.host_id)
    } catch (error) {
      setRegisterError(error)
    } finally {
      setRegistering(false)
    }
  }

  const connected = host?.connection === 'online' ? host : null
  const shown = install && install.host_id === waitingId ? install : null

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

    {shown && <InstallSteps install={shown} issuing={issuing} onRenew={() => void issue(shown.host_id)} />}
    {waiting && !shown && !issuing && <section className="card" aria-label="에이전트 설치">
      <h3>에이전트가 아직 연결되지 않았습니다</h3>
      <p className="field-help">이 PC에 에이전트를 설치했다면 실행 중인지 확인해 주세요. 설치하지 않았다면 설치 명령을 만들어 실행합니다.</p>
      <div className="button-group"><button type="button" className="confirm-button" onClick={() => void issue(waiting.host_id)}>설치 명령 만들기</button></div>
    </section>}
    {issuing && !shown && <p className="notice" role="status">설치 명령을 만들고 있습니다…</p>}
    {installError !== null && <ErrorNotice error={installError.error} title="설치 명령을 만들지 못했습니다." onRetry={() => void issue(installError.hostId)} />}

    {waiting && waitError === null && <p className="notice" role="status">에이전트 연결을 기다리고 있습니다… ({waiting.name}: {connectionLabels[waiting.connection]})</p>}
    {waiting && waitError !== null && <ErrorNotice error={waitError} title="에이전트 연결을 확인하지 못했습니다." onRetry={() => { setWaitError(null); setWaitVersion(v => v + 1) }}>
      {waitError instanceof PollTimeout && <p className="field-help">설치 명령의 출력이나 에이전트 로그(<code>{AGENT_LOG}</code>)를 확인해 주세요. 명령이 만료되었다면 새 명령을 만들어 다시 실행합니다.</p>}
    </ErrorNotice>}
    {connected && <p className="notice connected-notice" role="status">✓ {connected.name} 연결됨 · 에이전트가 이 PC에서 실행 중입니다.</p>}
    {onPreview && !connected && <section className="card" aria-label="에이전트 없이 미리보기">
      <p className="field-help">아직 에이전트를 설치하기 어렵다면 사양을 직접 입력해 추천을 미리 볼 수 있습니다. 미리보기는 설치·실행할 수 없습니다.</p>
      <div className="button-group"><button type="button" className="cancel-button" onClick={onPreview}>에이전트 없이 사양 입력으로 미리보기</button></div>
    </section>}

    <div className="wizard-actions"><span className="status-text">{connected ? '다음 단계에서 하드웨어를 진단합니다.' : '에이전트가 연결되면 다음 단계로 진행할 수 있습니다.'}</span><button type="button" className="confirm-button" disabled={!connected} onClick={onNext}>다음 →</button></div>
  </section>
}
