import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import ConnectPage from './ConnectPage'
import { timing } from '../api/client'
import { apiError, mockApi, sequence } from '../test/mockApi'
import { host, onlineHost } from '../test/fixtures'

const SECRET = 'lc_enroll_test_secret_value_0123456789'
beforeEach(() => { timing.pollMs = 1; localStorage.clear(); sessionStorage.clear() })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('PC를 등록하면 비밀값과 에이전트 명령을 한 번 보여 주고, 연결되면 비밀값을 지운다', async () => {
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [] } },
    { method: 'POST', path: '/api/v1/hosts', reply: { status: 201, body: host } },
    { method: 'POST', path: '/api/v1/hosts/host_1/runners', reply: { status: 201, body: { runner: { runner_id: 'runner_1', host_id: 'host_1', kind: 'agent', state: 'pending' }, enrollment_secret: SECRET, expires_at: '2026-11-14T10:10:00Z' } } },
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: sequence({ body: host }, { body: host }, { body: onlineHost }) },
  ])
  const onConnected = vi.fn()
  const view = render(<ConnectPage host={null} onConnected={onConnected} onNext={() => {}} />)
  expect(await screen.findByText(/등록된 PC가 없습니다/)).toBeTruthy()
  fireEvent.change(screen.getByLabelText('PC 이름'), { target: { value: '데모 맥' } })
  fireEvent.click(screen.getByRole('button', { name: 'PC 등록' }))

  const secret = await screen.findByLabelText('등록 비밀값')
  expect(secret.textContent).toBe(SECRET)
  const command = screen.getByText(/python -m compass_agent connect/).textContent
  expect(command).toContain('--server-url http://localhost:3000 --allow-insecure-loopback --host-id host_1 --runner-id runner_1')
  expect(command).toContain('--enrollment-secret-stdin --job-workspace')
  expect(command).not.toContain(SECRET)
  expect(mock.posts('/api/v1/hosts')[0].body).toEqual({ name: '데모 맥' })
  expect(mock.posts('/api/v1/hosts/host_1/runners')[0].body).toEqual({ kind: 'agent', name: '데모 맥-agent' })

  await waitFor(() => expect(onConnected).toHaveBeenCalledWith(onlineHost))
  expect(screen.queryByLabelText('등록 비밀값')).toBeNull()
  expect(view.container.textContent).not.toContain(SECRET)
  expect(JSON.stringify({ ...localStorage })).not.toContain(SECRET)
  expect(JSON.stringify({ ...sessionStorage })).not.toContain(SECRET)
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
