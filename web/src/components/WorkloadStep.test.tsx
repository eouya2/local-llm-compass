import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import WorkloadStep from './WorkloadStep'
import { mockApi } from '../test/mockApi'
import { workloadAvailability } from '../test/fixtures'

const path = '/api/v1/hosts/host_1/workload-availability?report_id=report_1'
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('exposes only training choices supported by this report and keeps unavailable reasons visible', async () => {
  const mock = mockApi([{ method: 'GET', path, reply: { body: workloadAvailability } }])
  const change = vi.fn()
  render(<WorkloadStep hostId="host_1" reportId="report_1" preferences={{ experience: '', workload: '', priority: '' }} onChange={change} onBack={() => {}} onNext={() => {}} />)
  expect(screen.queryByRole('radio', { name: /^LoRA/ })).toBeNull()
  const lora = await screen.findByRole('radio', { name: /^LoRA/ })
  expect(screen.queryByRole('radio', { name: /^QLoRA/ })).toBeNull()
  expect(screen.getByRole('region', { name: '이 PC의 학습 가능 여부' }).textContent).toContain('현재 가용 메모리가 부족')
  const purposes = screen.getByRole('combobox', { name: '모델 사용 목적' }) as HTMLSelectElement
  expect([...purposes.options].map(option => option.value)).toEqual(['chat', 'coding', 'reasoning', 'docs'])
  fireEvent.click(lora)
  expect(change).toHaveBeenLastCalledWith({ experience: '', workload: 'lora', priority: '' })
  expect(mock.calls.every(call => call.method === 'GET')).toBe(true)
})

it('forgets previous report eligibility immediately and cannot continue a stale training selection', async () => {
  const mock = mockApi([
    { method: 'GET', path, reply: { body: workloadAvailability } },
    { method: 'GET', path: '/api/v1/hosts/host_1/workload-availability?report_id=report_2', reply: 'network-error' },
  ])
  const next = vi.fn()
  const props = { hostId: 'host_1', preferences: { experience: '' as const, workload: 'lora' as const, priority: '' as const }, onChange: () => {}, onBack: () => {}, onNext: next }
  const view = render(<WorkloadStep {...props} reportId="report_1" />)
  await screen.findByRole('radio', { name: /^LoRA/ })
  view.rerender(<WorkloadStep {...props} reportId="report_2" />)
  expect(screen.queryByRole('radio', { name: /^LoRA/ })).toBeNull()
  const button = screen.getByRole('button', { name: '다음 →' }) as HTMLButtonElement
  expect(button.disabled).toBe(true)
  fireEvent.click(button)
  expect(next).not.toHaveBeenCalled()
  expect((await screen.findByRole('alert')).textContent).toContain('확인 전에는 학습을 선택할 수 없습니다')
  expect(mock.posts(/./)).toHaveLength(0)
})
