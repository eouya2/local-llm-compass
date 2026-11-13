import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import App from './App'

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.unstubAllEnvs() })
function start() {
  render(<App />)
  fireEvent.click(screen.getByRole('button', { name: '직접 입력' }))
}
function next() { fireEvent.click(screen.getByRole('button', { name: '다음 →' })) }
function select(name: string) { fireEvent.click(screen.getByRole('radio', { name: new RegExp('^' + name) })) }
function toReview(workload = '모델 실행') {
  start()
  fireEvent.change(screen.getByLabelText('CPU'), { target: { value: 'My CPU' } })
  fireEvent.click(screen.getByRole('button', { name: '다음' }))
  select('처음 사용'); next()
  select(workload); next()
  select('품질'); next()
}
it('6단계 흐름, unknown 허용, 선택값 유지 및 실제 네트워크 요청 없음', () => {
  const fetch = vi.fn(); vi.stubGlobal('fetch', fetch)
  toReview()
  expect(screen.getByRole('heading', { name: '입력 정보를 확인해 주세요' })).toBeTruthy()
  expect(screen.getByText('My CPU', { selector: 'dd' })).toBeTruthy()
  expect(screen.getAllByText('확인되지 않음').length).toBeGreaterThan(0)
  fireEvent.click(screen.getByRole('button', { name: '사용 경험 수정' }))
  expect((screen.getByRole('radio', { name: /처음 사용/ }) as HTMLInputElement).checked).toBe(true)
  select('사용 경험 있음'); next(); next(); next()
  expect(screen.getByText('사용 경험 있음')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '하드웨어 수정' }))
  expect((screen.getByLabelText('CPU') as HTMLInputElement).value).toBe('My CPU')
  fireEvent.click(screen.getByRole('button', { name: '다음' }))
  next(); next(); next()
  fireEvent.click(screen.getByRole('button', { name: '추천 결과 보기 →' }))
  expect(screen.getByRole('heading', { name: '추천 준비됨' })).toBeTruthy()
  expect(screen.getByText(/요청 우선순위: 품질/)).toBeTruthy()
  expect(screen.getByText(/예시는 메모리 기준으로 고정됨/)).toBeTruthy()
  expect((screen.getByRole('button', { name: '실행' }) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '← 입력 정보 확인' }))
  expect(screen.getByText('My CPU', { selector: 'dd' })).toBeTruthy()
  expect(fetch).not.toHaveBeenCalled()
})
for (const workload of ['LoRA 학습', 'QLoRA 학습']) {
  it(`${workload} 선택이 결과의 초기 작업 유형에 반영된다`, () => {
    toReview(workload)
    fireEvent.click(screen.getByRole('button', { name: '추천 결과 보기 →' }))
    expect(screen.getByText('LoRA 학습 차원')).toBeTruthy()
    expect(screen.getByText(workload === 'LoRA 학습' ? '적용 안 함' : '4bit')).toBeTruthy()
  })
}
it('키보드로 선택하고 다음 단계의 제목으로 포커스를 이동한다', async () => {
  const user = userEvent.setup()
  start(); fireEvent.click(screen.getByRole('button', { name: '다음' }))
  const first = screen.getByRole('radio', { name: /처음 사용/ })
  first.focus()
  await user.keyboard(' {ArrowDown}')
  expect((screen.getByRole('radio', { name: /사용 경험 있음/ }) as HTMLInputElement).checked).toBe(true)
  await user.click(screen.getByRole('button', { name: '다음 →' }))
  expect(document.activeElement?.textContent).toBe('어떤 작업을 하고 싶으세요?')
})
it('선택 전 진행을 차단하고 FE-02의 잘못된 입력을 수정 후에도 유지한다', () => {
  start()
  fireEvent.change(screen.getByLabelText('RAM (GB)'), { target: { value: '0' } })
  expect((screen.getByRole('button', { name: '다음' }) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.change(screen.getByLabelText('RAM (GB)'), { target: { value: '' } })
  fireEvent.click(screen.getByRole('button', { name: '다음' }))
  expect((screen.getByRole('button', { name: '다음 →' }) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '← 이전' }))
  expect((screen.getByLabelText('RAM (GB)') as HTMLInputElement).value).toBe('')
})

it('프로덕션에서는 예제 전환 도구를 숨기고 필수 예시·미검증 안내를 유지한다', () => {
  vi.stubEnv('DEV', false)
  toReview()
  fireEvent.click(screen.getByRole('button', { name: '추천 결과 보기 →' }))
  expect(screen.queryByText('시연 도구 · 추천 응답 전환')).toBeNull()
  expect(screen.queryByText('개발 정보 · 계약 및 재현 정보')).toBeNull()
  expect(screen.getByText(/테스트용 합성 예시/)).toBeTruthy()
  expect(screen.getByText('실행 미검증')).toBeTruthy()
  expect((screen.getByRole('button', { name: '실행' }) as HTMLButtonElement).disabled).toBe(true)
})
