import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { HardwareInfo } from '../types/hardware'
import HardwareConsentPage from './HardwareConsentPage'

afterEach(() => {
  cleanup()
})

const hardware: HardwareInfo = {
  cpu: 'Apple M2',
  gpu: 'Apple GPU',
  ram: '16',
  gpuStatus: 'partial',
  memoryType: 'shared',
  sharedMemoryGb: '16',
  environment: 'guest',
}

describe('HardwareConsentPage', () => {
  it('예시 계획 확인 전에는 확인 버튼이 비활성화된다', () => {
    render(<HardwareConsentPage hardware={hardware} />)

    const confirmButton = screen.getByRole('button', {
      name: '확인 완료',
    })

    expect(confirmButton.hasAttribute('disabled')).toBe(true)
  })

  it('체크박스를 선택하면 확인 버튼이 활성화된다', async () => {
    const user = userEvent.setup()

    render(<HardwareConsentPage hardware={hardware} />)

    await user.click(screen.getByRole('checkbox'))

    const confirmButton = screen.getByRole('button', {
      name: '확인 완료',
    })

    expect(confirmButton.hasAttribute('disabled')).toBe(false)
  })

  it('취소하면 체크박스가 해제되고 확인 버튼이 비활성화된다', async () => {
    const user = userEvent.setup()

    render(<HardwareConsentPage hardware={hardware} />)

    const checkbox = screen.getByRole('checkbox')

    await user.click(checkbox)
    await user.click(screen.getByRole('button', { name: '취소' }))

    expect((checkbox as HTMLInputElement).checked).toBe(false)

    expect(
      screen.getByRole('button', {
        name: '확인 완료',
      }).hasAttribute('disabled')
    ).toBe(true)
  })

  it('guest 관찰 환경을 설치 계획 대상으로 표시하지 않는다', () => {
    render(<HardwareConsentPage hardware={hardware} />)

    expect(
      screen.getByText('guest - 가상 실행 환경')
    ).toBeTruthy()

    expect(
      screen.getByText('미정 (계획 응답 대기)')
    ).toBeTruthy()
  })

  it('예시 확인 후에도 실제 설치가 진행됐다고 표시하지 않는다', async () => {
    const user = userEvent.setup()

    render(<HardwareConsentPage hardware={hardware} />)

    await user.click(screen.getByRole('checkbox'))
    await user.click(screen.getByRole('button', { name: '확인 완료' }))

    expect(
      screen.getByText(/실제 설치나 동의 API 요청은 진행되지 않았습니다/)
    ).toBeTruthy()
  })
})
