import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import ConnectPage from './ConnectPage'
import { timing } from '../api/client'
import { apiError, mockApi, sequence } from '../test/mockApi'
import { host, onlineHost } from '../test/fixtures'

const SECRET = 'install_test_code_0123456789'
beforeEach(() => { timing.pollMs = 1; localStorage.clear(); sessionStorage.clear() })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('설치 동의 뒤 일반 명령·다운로드·일회용 코드를 표시하고 온라인이면 코드를 지운다 (모의 API)', async () => {
  let online = false
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [] } },
    { method: 'POST', path: '/api/v1/hosts', reply: { status: 201, body: host } },
    { method: 'POST', path: '/api/v1/hosts/host_1/install-command', reply: { status: 201, body: {
      install_code: SECRET, expires_at: new Date(Date.now() + 600_000).toISOString(),
      commands: { macos: 'curl -fsSL http://localhost:3000/agent/install.sh | sh', linux: 'curl -fsSL http://localhost:3000/agent/install.sh | sh', wsl: 'curl -fsSL http://localhost:3000/agent/install.sh | sh' },
      downloads: { macos: '/agent/install.command', linux: '/agent/install.sh', wsl: '/agent/install.sh' }, limitations: ['다운로드 후 실행 권한이 필요할 수 있습니다.'],
    } } },
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: () => ({ body: online ? onlineHost : host }) },
  ])
  const onConnected = vi.fn()
  const view = render(<ConnectPage host={null} onConnected={onConnected} onNext={() => {}} />)
  await screen.findByText(/등록된 PC가 없습니다/)
  fireEvent.change(screen.getByLabelText('PC 이름'), { target: { value: '데모 맥' } })
  fireEvent.click(screen.getByRole('button', { name: 'PC 등록' }))
  await screen.findByRole('heading', { name: '이 PC에 에이전트 설치' })
  expect(screen.queryByLabelText('설치 명령')).toBeNull()
  expect(view.container.textContent).not.toContain(SECRET)
  fireEvent.click(screen.getByRole('checkbox'))
  expect(screen.getByLabelText('일회용 설치 코드').textContent).toBe(SECRET)
  expect(screen.getByLabelText('설치 명령').textContent).not.toContain(SECRET)
  expect(['/agent/install.command', '/agent/install.sh']).toContain(screen.getByRole('link', { name: /설치 파일 내려받기/ }).getAttribute('href'))
  expect(mock.posts('/api/v1/hosts/host_1/install-command')[0].body).toEqual({})
  online = true
  await waitFor(() => expect(onConnected).toHaveBeenCalledWith(onlineHost))
  expect(screen.queryByLabelText('일회용 설치 코드')).toBeNull()
  expect(view.container.textContent).not.toContain(SECRET)
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain(SECRET)
})

it('이미 연결된 PC를 고르면 바로 연결하고 다음 단계를 연다', async () => {
  mockApi([{ method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } }])
  const onConnected = vi.fn()
  const onNext = vi.fn()
  const view = render(<ConnectPage host={null} onConnected={onConnected} onNext={onNext} />)
  fireEvent.click(await screen.findByRole('button', { name: '내 맥 사용' }))
  expect(onConnected).toHaveBeenCalledWith(onlineHost)
  view.rerender(<ConnectPage host={onlineHost} onConnected={onConnected} onNext={onNext} />)
  fireEvent.click(screen.getByRole('button', { name: '다음 →' }))
  expect(onNext).toHaveBeenCalled()
})

it('연결 전 PC를 고르면 에이전트 연결을 기다린다', async () => {
  mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [host] } },
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: { body: host } },
  ])
  render(<ConnectPage host={null} onConnected={vi.fn()} onNext={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '내 맥 사용' }))
  expect(await screen.findByText(/에이전트 연결을 기다리고 있습니다/)).toBeTruthy()
  expect((screen.getByRole('button', { name: '다음 →' }) as HTMLButtonElement).disabled).toBe(true)
})

it('목록·등록 실패를 오류로 보여 주고 다시 시도한다', async () => {
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: sequence('network-error', { body: [] }) },
    { method: 'POST', path: '/api/v1/hosts', reply: apiError(403, 'FORBIDDEN', 'Cross-site API request rejected') },
  ])
  render(<ConnectPage host={null} onConnected={vi.fn()} onNext={() => {}} />)
  expect((await screen.findByRole('alert')).textContent).toContain('서버에 연결할 수 없습니다')
  fireEvent.click(screen.getByRole('button', { name: '다시 시도' }))
  expect(await screen.findByText(/등록된 PC가 없습니다/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'PC 등록' }))
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('PC를 등록하지 못했습니다.')
  expect(alert.textContent).toContain('Cross-site API request rejected')
  expect(mock.posts('/api/v1/hosts/host_1/runners')).toHaveLength(0)
})
