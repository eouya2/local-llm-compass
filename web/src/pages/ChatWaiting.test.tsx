import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import JobPage from './JobPage'
import { timing } from '../api/client'
import type { Job } from '../api/types'
import { apiError, mockApi } from '../test/mockApi'
import { assistantMessage, chatJob, consent, failedResult, metalCandidate, onlineHost, plan, readyRecommendation, userMessage } from '../test/fixtures'

beforeEach(() => { timing.pollMs = 1; timing.chatPollMs = 1 })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

async function startChat() {
  render(<JobPage hostId="host_1" recommendation={readyRecommendation} candidate={metalCandidate} plan={plan} consent={consent} onChangeCandidate={() => {}} onRediagnose={() => {}} />)
  fireEvent.click(screen.getByRole('radio', { name: /^계속 대화/ }))
  fireEvent.click(screen.getByRole('button', { name: '대화 시작' }))
  return screen.findByRole('region', { name: '대화' })
}

it('서버 확인 오프라인에서도 대기 작업·메시지를 보존하고 사용자 취소만 전송한다', async () => {
  let serverJob: Job = { ...chatJob, status: 'queued' }
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: serverJob } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: () => ({ body: serverJob }) },
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: { body: { ...onlineHost, connection: 'offline' } } },
    { method: 'GET', path: /\/logs/, reply: { body: [] } },
    { method: 'GET', path: /\/chat\/messages/, reply: { body: { messages: [userMessage(1, '안녕하세요')] } } },
    { method: 'POST', path: '/api/v1/jobs/job_1/cancel', reply: () => {
      serverJob = { ...serverJob, status: 'cancelled', cancel_requested: true }
      return { body: serverJob, status: 202 }
    } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: { ...failedResult, status: 'cancelled', failure_code: null } } },
  ])
  const chat = await startChat()
  const offline = await screen.findByRole('alert', { name: '에이전트 연결 끊김' })
  expect(offline.textContent).toContain('queued')
  expect(chat.querySelectorAll('.chat-assistant')).toHaveLength(0)
  await waitFor(() => expect(within(chat).getAllByRole('listitem')).toHaveLength(1))
  expect(mock.posts('/api/v1/jobs')).toHaveLength(1)
  expect(mock.posts('/api/v1/jobs/job_1/cancel')).toHaveLength(0)
  expect(mock.posts('/api/v1/jobs/job_1/chat/messages')).toHaveLength(0)
  const cancel = within(chat).getByRole('button', { name: '대화 종료' }) as HTMLButtonElement
  expect(cancel.disabled).toBe(false)
  fireEvent.click(cancel)
  await screen.findByRole('region', { name: '실행 결과' })
  expect(mock.posts('/api/v1/jobs/job_1/cancel')).toHaveLength(1)
  expect(mock.posts('/api/v1/jobs')).toHaveLength(1)
  expect(chat.querySelectorAll('.chat-assistant')).toHaveLength(0)
})

it('연결 재확인은 기존 작업을 유지하고 실제 답변 도착 뒤에만 새 메시지 전송을 허용한다', async () => {
  let online = false
  const pending = userMessage(1, '안녕하세요')
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: { ...chatJob, status: 'queued' } } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: () => ({ body: { ...chatJob, status: online ? 'running' : 'queued' } }) },
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: () => ({ body: { ...onlineHost, connection: online ? 'online' : 'offline' } }) },
    { method: 'GET', path: /\/logs/, reply: { body: [] } },
    { method: 'GET', path: /\/chat\/messages/, reply: () => ({ body: { messages: online ? [pending, assistantMessage(2, 1, '복구 후 실제 서버 답변')] : [pending] } }) },
    { method: 'POST', path: '/api/v1/jobs/job_1/chat/messages', reply: { status: 201, body: userMessage(3, '이어 질문') } },
  ])
  const chat = await startChat()
  await screen.findByRole('alert', { name: '에이전트 연결 끊김' })
  fireEvent.change(within(chat).getByLabelText('메시지'), { target: { value: '이어 질문' } })
  expect((within(chat).getByRole('button', { name: '보내기' }) as HTMLButtonElement).disabled).toBe(true)
  expect(chat.querySelectorAll('.chat-assistant')).toHaveLength(0)
  expect(mock.posts('/api/v1/jobs/job_1/chat/messages')).toHaveLength(0)
  const hostReads = mock.calls.filter(call => call.path === '/api/v1/hosts/host_1').length
  online = true
  fireEvent.click(screen.getByRole('button', { name: '에이전트 연결 다시 확인' }))
  await waitFor(() => expect(screen.queryByRole('alert', { name: '에이전트 연결 끊김' })).toBeNull())
  await waitFor(() => expect((within(chat).getByRole('button', { name: '보내기' }) as HTMLButtonElement).disabled).toBe(false))
  expect(mock.calls.filter(call => call.path === '/api/v1/hosts/host_1').length).toBeGreaterThan(hostReads)
  expect(chat.querySelectorAll('.chat-assistant')).toHaveLength(1)
  expect(mock.posts('/api/v1/jobs')).toHaveLength(1)
  expect(mock.posts('/api/v1/jobs/job_1/cancel')).toHaveLength(0)
  fireEvent.click(within(chat).getByRole('button', { name: '보내기' }))
  await waitFor(() => expect(mock.posts('/api/v1/jobs/job_1/chat/messages')).toHaveLength(1))
  expect(mock.posts('/api/v1/jobs/job_1/chat/messages')[0].body).toEqual({ content: '이어 질문' })
})

it('답변 대기 중 서버 작업 실패는 입력을 닫고 실제 실패 코드를 표시하며 가짜 답변·재실행을 만들지 않는다', async () => {
  let failed = false
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: { ...chatJob, status: 'queued' } } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: () => ({ body: { ...chatJob, status: failed ? 'failed' : 'queued' } }) },
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: { body: onlineHost } },
    { method: 'GET', path: /\/logs/, reply: { body: [] } },
    { method: 'GET', path: /\/chat\/messages/, reply: { body: { messages: [userMessage(1, '안녕하세요')] } } },
    { method: 'GET', path: '/api/v1/jobs/job_1/result', reply: { body: { ...failedResult, failure_code: 'RUNNER_START_FAILED' } } },
  ])
  const chat = await startChat()
  await waitFor(() => expect(within(chat).getAllByRole('listitem')).toHaveLength(1))
  failed = true
  const result = await screen.findByRole('region', { name: '실행 결과' })
  expect(result.textContent).toContain('RUNNER_START_FAILED')
  expect(chat.textContent).toContain('서버 작업이 실패해')
  expect(within(chat).queryByLabelText('메시지')).toBeNull()
  expect(chat.querySelectorAll('.chat-assistant')).toHaveLength(0)
  expect((screen.getByRole('button', { name: '새 대화 시작' }) as HTMLButtonElement).disabled).toBe(false)
  expect(mock.posts('/api/v1/jobs')).toHaveLength(1)
  expect(mock.posts('/api/v1/jobs/job_1/cancel')).toHaveLength(0)
})

it('호스트 조회 503은 오프라인으로 단정하지 않고 재확인·취소를 유지한다', async () => {
  let available = false
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/jobs', reply: { status: 201, body: { ...chatJob, status: 'queued' } } },
    { method: 'GET', path: '/api/v1/jobs/job_1', reply: { body: { ...chatJob, status: 'queued' } } },
    { method: 'GET', path: '/api/v1/hosts/host_1', reply: () => available ? { body: onlineHost } : apiError(503, 'UNAVAILABLE', 'Host read unavailable') },
    { method: 'GET', path: /\/logs/, reply: { body: [] } },
    { method: 'GET', path: /\/chat\/messages/, reply: { body: { messages: [userMessage(1, '안녕하세요')] } } },
  ])
  const chat = await startChat()
  const unavailable = await screen.findByRole('alert')
  expect(screen.queryByRole('alert', { name: '에이전트 연결 끊김' })).toBeNull()
  expect((within(chat).getByRole('button', { name: '대화 종료' }) as HTMLButtonElement).disabled).toBe(false)
  available = true
  fireEvent.click(within(unavailable).getByRole('button', { name: '다시 시도' }))
  await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
  expect(mock.posts('/api/v1/jobs')).toHaveLength(1)
  expect(mock.posts('/api/v1/jobs/job_1/cancel')).toHaveLength(0)
  expect(chat.querySelectorAll('.chat-assistant')).toHaveLength(0)
})
