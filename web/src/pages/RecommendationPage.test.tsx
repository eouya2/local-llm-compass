import { afterEach, expect, it } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import RecommendationPage, { RecommendationResult } from './RecommendationPage'
import { responseFor } from '../data/recommendations'
afterEach(cleanup)
for (const scenario of ['ready', 'lora', 'qlora', 'unknown', 'over-budget', 'invalid'] as const) {
  it(`${scenario} fixture snapshot`, () => {
    const { container } = render(<RecommendationResult response={responseFor(scenario)} />)
    expect(container.textContent).toMatchSnapshot()
    expect(screen.getByText(/테스트용 합성 예시/)).toBeTruthy()
  })
}
it('작업 유형과 응답 상태를 전환한다', () => {
  render(<RecommendationPage onBack={() => {}} />)
  fireEvent.click(screen.getByRole('button', { name: 'LoRA' }))
  expect(screen.getByText('적용 안 함')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'QLoRA' }))
  expect(screen.getByText('4bit')).toBeTruthy()
  expect(screen.getByText('실행 미검증')).toBeTruthy()
  expect((screen.getByRole('button', { name: '실행' }) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '추론' }))
  fireEvent.click(screen.getByText('시연 도구 · 추천 응답 전환'))
  for (const value of ['unknown', 'over-budget', 'invalid']) {
    fireEvent.change(screen.getByLabelText('예제 응답 상태'), { target: { value } })
    expect(screen.queryByRole('button', { name: '실행' })).toBeNull()
  }
})
for (const field of ['model_revision', 'license'] as const) {
  it(`${field} 누락을 차단하고 대안을 표시한다`, () => {
    const response = responseFor('ready')
    if (response.status !== 'ready') throw new Error('Expected ready')
    render(<RecommendationResult response={{ ...response, selected: { ...response.selected, [field]: '' }, alternatives: [response.selected] }} />)
    expect(screen.getByRole('alert').textContent).toContain('누락')
    expect(screen.getByRole('heading', { name: /대안 1/ })).toBeTruthy()
    screen.getAllByRole('button', { name: '실행' }).forEach(button => expect((button as HTMLButtonElement).disabled).toBe(true))
  })
}
