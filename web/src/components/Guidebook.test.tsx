import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import GuidePage from '../pages/GuidePage'
import { mockApi } from '../test/mockApi'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const chapters = [
  { chapter_id: 'agent-tools', title: '런타임과 도구', markdown: [
    '로컬 파일·셸 도구는 연결되어 있지 않습니다.', '### 계속 대화', '1. 질문을 입력하세요.\n2. 답변을 기다리세요.',
    '- 파일은 전송되지 않습니다.\n- <img src=x>도 글자로 표시합니다.', '구동 확인은 답변 하나로 끝납니다.',
  ].join('\n\n') },
  { chapter_id: 'memory', title: '메모리가 부족해요', markdown: '먼저 모델 크기를 확인하세요.\n\nVRAM은 GPU 메모리입니다.' },
]

function openGuide(entries = chapters) {
  const mock = mockApi([{ method: 'GET', path: '/api/v1/guidebook', reply: { body: { schema_version: 'guidebook-v1', title: '로컬 LLM 사용 안내서', chapters: entries } } }])
  render(<GuidePage candidate={null} report={null} plan={null} onBack={() => {}} />)
  return mock
}

it('opens one question at a time with a single chapter title and safe semantic reading order', async () => {
  const mock = openGuide()
  const chapter = await screen.findByRole('button', { name: '런타임과 도구' })
  const panel = document.getElementById(chapter.getAttribute('aria-controls')!)!
  expect(panel.hidden).toBe(true)
  fireEvent.click(chapter)
  expect(chapter.getAttribute('aria-expanded')).toBe('true')
  expect(screen.getAllByText('런타임과 도구')).toHaveLength(1)
  expect([...panel.children].map(node => node.tagName)).toEqual(['P', 'H4', 'OL', 'UL', 'P'])
  expect(within(panel).getByRole('heading', { level: 4, name: '계속 대화' })).toBeTruthy()
  expect(within(panel).getAllByRole('listitem').map(node => node.textContent)).toEqual([
    '질문을 입력하세요.', '답변을 기다리세요.', '파일은 전송되지 않습니다.', '<img src=x>도 글자로 표시합니다.',
  ])
  expect(panel.querySelector('img')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '메모리가 부족해요' }))
  expect(panel.hidden).toBe(true)
  expect(mock.calls.map(call => call.method)).toEqual(['GET'])
})

it('finds Korean titles and body-only answers, shows a preview, and clears a miss without another request', async () => {
  const mock = openGuide()
  const input = await screen.findByRole('searchbox', { name: '제목·본문 검색' })
  fireEvent.change(input, { target: { value: '  런타임  ' } })
  let results = screen.getByRole('list', { name: '장 검색 결과' })
  expect(within(results).getByRole('button', { name: '런타임과 도구' })).toBeTruthy()
  expect(within(results).queryByRole('button', { name: '메모리가 부족해요' })).toBeNull()
  fireEvent.change(input, { target: { value: '답변'.normalize('NFD') } })
  expect(within(results).getByText('답변을 기다리세요.')).toBeTruthy()
  fireEvent.change(input, { target: { value: 'vram' } })
  results = screen.getByRole('list', { name: '장 검색 결과' })
  expect(within(results).getByText('VRAM은 GPU 메모리입니다.')).toBeTruthy()
  fireEvent.click(within(results).getByRole('button', { name: '메모리가 부족해요' }))
  expect(screen.getByText('먼저 모델 크기를 확인하세요.')).toBeTruthy()
  expect(screen.getAllByText('VRAM은 GPU 메모리입니다.')).toHaveLength(1)
  fireEvent.change(input, { target: { value: '없는 단어' } })
  expect(screen.getByRole('status').textContent).toContain('일치하는 장이 없습니다')
  expect(screen.queryByRole('list', { name: '장 검색 결과' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '검색어 지우기' }))
  expect(document.activeElement).toBe(input)
  expect((input as HTMLInputElement).value).toBe('')
  expect(within(screen.getByRole('list', { name: '가이드북 목차' })).getAllByRole('button')).toHaveLength(2)
  expect(mock.calls.map(call => call.method)).toEqual(['GET'])
})

it('distinguishes an empty guide from no search matches', async () => {
  openGuide([])
  expect(await screen.findByText('아직 등록된 장이 없습니다.')).toBeTruthy()
})
