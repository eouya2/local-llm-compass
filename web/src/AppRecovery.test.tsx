import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import App from './App'
import { timing } from './api/client'
import { apiError, mockApi } from './test/mockApi'
import { assistantMessage, capability, chatJob, logs, onlineHost, plan, readyRecommendation, userMessage } from './test/fixtures'

beforeEach(() => { timing.pollMs = 5; timing.chatPollMs = 5; window.history.replaceState(null, '', '/') })
afterEach(() => { cleanup(); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })

it('keeps the nine-step journey and opens guide and owner history independently without creating work', async () => {
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } },
    { method: 'GET', path: '/api/v1/guidebook', reply: { body: { schema_version: 'guidebook-v1', title: '사용 안내서', chapters: [] } } },
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: [] } },
  ])
  render(<App />)
  expect(within(screen.getByRole('navigation', { name: '진행 단계' })).getAllByRole('listitem')).toHaveLength(9)
  const menu = screen.getByRole('navigation', { name: '주 메뉴' })
  fireEvent.click(within(menu).getByRole('button', { name: '한국어 가이드북' }))
  await screen.findByRole('searchbox', { name: '제목·본문 검색' })
  expect(new URLSearchParams(window.location.search).get('view')).toBe('guide')
  fireEvent.click(within(menu).getByRole('button', { name: '작업 이력' }))
  await screen.findByRole('region', { name: '작업 목록' })
  expect(mock.calls.filter(call => call.method === 'POST')).toHaveLength(0)
  fireEvent.click(within(menu).getByRole('button', { name: '기본 여정' }))
  expect(screen.getByRole('heading', { name: '이 PC를 연결해 주세요' })).toBeTruthy()
})

it('restores the same running chat across remount from an ID-only URL without new consent or job', async () => {
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } },
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: { body: { ...chatJob, status: 'running' } } },
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: { body: onlineHost } },
    { method: 'GET', path: /\/jobs\/job_1\/logs\?limit=100&after_sequence=0$/, reply: { body: logs } },
    { method: 'GET', path: /\/jobs\/job_1\/logs\?limit=100&after_sequence=4$/, reply: { body: [] } },
    { method: 'GET', path: '/api/v1/recommendations/rec_1', reply: { body: readyRecommendation } },
    { method: 'GET', path: '/api/v1/installation-plans/plan_1', reply: { body: plan } },
    { method: 'GET', path: '/api/v1/hosts/host_1/capabilities/report_1', reply: { body: capability } },
    { method: 'GET', path: '/api/v1/jobs/job_1/chat/messages', reply: { body: { messages: [userMessage(1, 'private prompt'), assistantMessage(2, 1, 'restored reply')] } } },
    { method: 'GET', path: /\/chat\/messages\?after=/, reply: { body: { messages: [] } } },
  ])
  window.history.replaceState(null, '', '/?view=history')
  const mounted = render(<App />)
  fireEvent.change(await screen.findByLabelText('기존 작업 식별값'), { target: { value: 'job_1' } })
  fireEvent.click(screen.getByRole('button', { name: '기존 작업 열기' }))
  await screen.findByText('restored reply')
  await waitFor(() => expect(new URLSearchParams(window.location.search).get('job')).toBe('job_1'))
  expect(window.location.href).not.toContain('private')
  const keys: string[] = []
  new URLSearchParams(window.location.search).forEach((_value, key) => keys.push(key))
  expect(keys.sort()).toEqual(['job', 'view'])
  mounted.unmount()
  render(<App />)
  await screen.findByText('restored reply')
  expect(screen.getByRole('heading', { name: '작업 이력' })).toBeTruthy()
  expect(mock.calls.filter(call => call.method === 'POST')).toHaveLength(0)
  expect(mock.calls.filter(call => call.path === '/api/v1/jobs/job_1/chat/messages').length).toBe(2)
})

it('rejects private paths as job references and surfaces owner API refusal without creating a replacement', async () => {
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/hosts', reply: { body: [onlineHost] } },
    { method: 'GET', path: '/api/v1/jobs?limit=100', reply: { body: [] } },
    { method: 'GET', path: '/api/v1/jobs/job_other', reply: apiError(404, 'NOT_FOUND', 'Job not found') },
  ])
  window.history.replaceState(null, '', '/?view=history&job=%2FUsers%2Fprivate%2Ftoken')
  render(<App />)
  await screen.findByLabelText('기존 작업 식별값')
  expect(new URLSearchParams(window.location.search).has('job')).toBe(false)
  fireEvent.change(screen.getByLabelText('기존 작업 식별값'), { target: { value: '/Users/private/token' } })
  expect((screen.getByRole('button', { name: '기존 작업 열기' }) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.change(screen.getByLabelText('기존 작업 식별값'), { target: { value: 'job_other' } })
  fireEvent.click(screen.getByRole('button', { name: '기존 작업 열기' }))
  await screen.findByText('작업을 불러오지 못했습니다.')
  expect(mock.calls.filter(call => call.path === '/api/v1/jobs/job_other')).toHaveLength(1)
  expect(mock.calls.filter(call => call.method === 'POST')).toHaveLength(0)
})
