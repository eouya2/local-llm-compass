import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import HardwarePage from './HardwarePage'
import { timing } from '../api/client'
import { apiError, mockApi, sequence } from '../test/mockApi'
import { capability, report } from '../test/fixtures'

beforeEach(() => { timing.pollMs = 1 })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const diagnostic = { diagnostic_id: 'diag_1', host_id: 'host_1', report_id: null, error_code: null }

it('자동 진단을 요청하고 완료될 때까지 기다린 뒤 보고서를 넘긴다', async () => {
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/hosts/host_1/diagnostics', reply: { status: 202, body: { ...diagnostic, status: 'queued' } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/diagnostics/diag_1', reply: sequence({ body: { ...diagnostic, status: 'queued' } }, { body: { ...diagnostic, status: 'running' } }, { body: { ...diagnostic, status: 'succeeded', report_id: 'report_1' } }) },
    { method: 'GET', path: '/api/v1/hosts/host_1/capabilities/report_1', reply: { body: capability } },
  ])
  const onDiagnosed = vi.fn()
  render(<HardwarePage hostId="host_1" diagnosis={null} onDiagnosed={onDiagnosed} onBack={() => {}} onNext={() => {}} />)
  expect((screen.getByRole('button', { name: '다음 →' }) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '자동 진단 시작' }))
  expect(await screen.findByText('하드웨어 정보를 확인하고 있습니다.')).toBeTruthy()
  await waitFor(() => expect(onDiagnosed).toHaveBeenCalledWith({ reportId: 'report_1', report }))
  expect(mock.posts('/api/v1/hosts/host_1/diagnostics')[0].headers['Idempotency-Key']).toBeTruthy()
})

it('진단 결과로 CPU·GPU·RAM·저장공간을 보여 주고 다음으로 진행한다', () => {
  const onNext = vi.fn()
  render(<HardwarePage hostId="host_1" diagnosis={{ reportId: 'report_1', report }} onDiagnosed={() => {}} onBack={() => {}} onNext={onNext} />)
  const result = screen.getByRole('region', { name: '진단 결과' }).textContent
  for (const text of ['macOS 27.2 aarch64', 'Apple M5 Max', '물리 18코어', '128.0 GiB (사용 가능 96.0 GiB)', 'Apple M5 Max (apple)', 'CPU·GPU 공유 메모리', '저장공간 (사용자 데이터)', '사용 가능 512.0 GiB / 2000.0 GiB · SSD']) {
    expect(result).toContain(text)
  }
  expect(screen.getByRole('button', { name: '다시 진단' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '다음 →' }))
  expect(onNext).toHaveBeenCalled()
})

it('GPU가 없는 보고서는 감지된 GPU 없음으로 표시한다', () => {
  const cpuOnly = { ...report, gpu_inventory: { ...report.gpu_inventory, devices: [] } }
  render(<HardwarePage hostId="host_1" diagnosis={{ reportId: 'report_1', report: cpuOnly }} onDiagnosed={() => {}} onBack={() => {}} onNext={() => {}} />)
  expect(screen.getByText('감지된 GPU 없음')).toBeTruthy()
})

it('진단 실패 상태와 오류 코드를 보여 준다', async () => {
  mockApi([
    { method: 'POST', path: '/api/v1/hosts/host_1/diagnostics', reply: { status: 202, body: { ...diagnostic, status: 'queued' } } },
    { method: 'GET', path: '/api/v1/hosts/host_1/diagnostics/diag_1', reply: { body: { ...diagnostic, status: 'failed', error_code: 'DETECTION_FAILED' } } },
  ])
  const onDiagnosed = vi.fn()
  render(<HardwarePage hostId="host_1" diagnosis={null} onDiagnosed={onDiagnosed} onBack={() => {}} onNext={() => {}} />)
  fireEvent.click(screen.getByRole('button', { name: '자동 진단 시작' }))
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('하드웨어 진단에 실패했습니다.')
  expect(alert.textContent).toContain('DETECTION_FAILED')
  expect(onDiagnosed).not.toHaveBeenCalled()
})

it('진단 요청 오류를 보여 주고 다시 시도할 수 있다', async () => {
  mockApi([{ method: 'POST', path: '/api/v1/hosts/host_1/diagnostics', reply: apiError(409, 'CONFLICT', 'Host has no active agent runner') }])
  render(<HardwarePage hostId="host_1" diagnosis={null} onDiagnosed={() => {}} onBack={() => {}} onNext={() => {}} />)
  fireEvent.click(screen.getByRole('button', { name: '자동 진단 시작' }))
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('진단 요청에 실패했습니다.')
  expect(alert.textContent).toContain('Host has no active agent runner')
  expect(screen.getByRole('button', { name: '다시 시도' })).toBeTruthy()
})
