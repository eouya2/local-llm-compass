import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { HardwareInfo } from '../types/hardware'
import HardwarePage from './HardwarePage'

afterEach(() => {
  cleanup()
})

const emptyHardware: HardwareInfo = {
  cpu: '',
  gpu: '',
  ram: '',
  gpuStatus: 'unknown',
  memoryType: 'unknown',
  sharedMemoryGb: '',
  environment: 'unknown',
}

function setup(hardware: HardwareInfo = emptyHardware) {
  const onChange = vi.fn()
  const onNext = vi.fn()

  const view = render(
    <HardwarePage
      hardware={hardware}
      onChange={onChange}
      onNext={onNext}
    />
  )

  return { ...view, onChange, onNext }
}

describe('HardwarePage', () => {
  it('하드웨어 정보가 빈칸이어도 다음 단계로 진행할 수 있다', async () => {
    const user = userEvent.setup()
    const { onNext } = setup()

    await user.click(screen.getByRole('button', { name: '직접 입력' }))

    const nextButton = screen.getByRole('button', { name: '다음' })

    expect(nextButton.hasAttribute('disabled')).toBe(false)

    await user.click(nextButton)

    expect(onNext).toHaveBeenCalledOnce()
  })

  it('RAM이 0이면 다음 버튼을 비활성화한다', async () => {
    const user = userEvent.setup()
    setup({ ...emptyHardware, ram: '0' })

    await user.click(screen.getByRole('button', { name: '직접 입력' }))

    expect(
      screen.getByRole('button', { name: '다음' }).hasAttribute('disabled')
    ).toBe(true)

    expect(screen.getByText(/RAM은 0보다 큰 숫자로 입력하거나/))
      .toBeTruthy()
  })

  it('RAM이 음수이면 다음 버튼을 비활성화한다', async () => {
    const user = userEvent.setup()
    setup({ ...emptyHardware, ram: '-1' })

    await user.click(screen.getByRole('button', { name: '직접 입력' }))

    expect(
      screen.getByRole('button', { name: '다음' }).hasAttribute('disabled')
    ).toBe(true)
  })

  it('RAM이 16이면 다음 단계로 진행할 수 있다', async () => {
    const user = userEvent.setup()
    const { onNext } = setup({ ...emptyHardware, ram: '16' })

    await user.click(screen.getByRole('button', { name: '직접 입력' }))
    await user.click(screen.getByRole('button', { name: '다음' }))

    expect(onNext).toHaveBeenCalledOnce()
  })

  it('공유 메모리가 0이면 다음 버튼을 비활성화한다', async () => {
    const user = userEvent.setup()

    setup({
      ...emptyHardware,
      memoryType: 'shared',
      sharedMemoryGb: '0',
    })

    await user.click(screen.getByRole('button', { name: '직접 입력' }))

    expect(
      screen.getByRole('button', { name: '다음' }).hasAttribute('disabled')
    ).toBe(true)

    expect(screen.getByText(/공유 메모리는 0보다 큰 숫자로 입력하거나/))
      .toBeTruthy()
  })

  it('공유 메모리 16은 허용한다', async () => {
    const user = userEvent.setup()
    const { onNext } = setup({
      ...emptyHardware,
      memoryType: 'shared',
      sharedMemoryGb: '16',
    })

    await user.click(screen.getByRole('button', { name: '직접 입력' }))
    await user.click(screen.getByRole('button', { name: '다음' }))

    expect(onNext).toHaveBeenCalledOnce()
  })

  it('RAM 입력 이벤트에서 badInput이 발생하면 진행을 차단한다', async () => {
    const user = userEvent.setup()
    setup()

    await user.click(screen.getByRole('button', { name: '직접 입력' }))

    const ramInput = screen.getByRole('spinbutton', { name: 'RAM (GB)' })

    Object.defineProperty(ramInput, 'validity', {
      configurable: true,
      value: { badInput: true },
    })

    fireEvent.input(ramInput)

    expect(
      screen.getByRole('button', { name: '다음' }).hasAttribute('disabled')
    ).toBe(true)
  })

  it('공유 메모리 입력 이벤트에서 badInput이 발생하면 진행을 차단한다', async () => {
    const user = userEvent.setup()
    setup({
      ...emptyHardware,
      memoryType: 'shared',
    })

    await user.click(screen.getByRole('button', { name: '직접 입력' }))

    const memoryInput = screen.getByRole('spinbutton', {
      name: '공유 메모리 pool 크기 (GB)',
    })

    Object.defineProperty(memoryInput, 'validity', {
      configurable: true,
      value: { badInput: true },
    })

    fireEvent.input(memoryInput)

    expect(
      screen.getByRole('button', { name: '다음' }).hasAttribute('disabled')
    ).toBe(true)
  })

  it('진단 실패를 선택하면 기존 데이터를 초기화한다', async () => {
    const user = userEvent.setup()
    const { onChange } = setup({
      ...emptyHardware,
      cpu: 'Apple M2',
      ram: '16',
    })

    await user.click(screen.getByRole('button', { name: '자동 진단' }))
    await user.click(screen.getByRole('button', { name: '실패' }))

    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({
        cpu: '',
        ram: '',
        gpuStatus: 'unknown',
      })
    )
  })
})
