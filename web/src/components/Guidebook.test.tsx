import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import GuidePage from '../pages/GuidePage'
import { mockApi } from '../test/mockApi'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('opens common chapters without a candidate, diagnosis, plan or any creation request', async () => {
  const mock = mockApi([{ method: 'GET', path: '/api/v1/guidebook', reply: { body: { schema_version: 'guidebook-v1', title: '로컬 LLM 사용 안내서', chapters: [{ chapter_id: 'agent-tools', title: '런타임과 도구', markdown: '로컬 파일·셸 도구는 연결되어 있지 않습니다.\n\n계속 대화와 구동 확인은 다릅니다.' }] } } }])
  render(<GuidePage candidate={null} report={null} plan={null} onBack={() => {}} />)
  const chapter = await screen.findByText('런타임과 도구', { selector: 'summary' })
  fireEvent.click(chapter)
  expect(screen.getByText('로컬 파일·셸 도구는 연결되어 있지 않습니다.')).toBeTruthy()
  expect(mock.calls).toHaveLength(1)
  expect(mock.calls[0].method).toBe('GET')
  expect(mock.posts(/./)).toHaveLength(0)
})
