import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import HardwarePage from './HardwarePage'
import { timing } from '../api/client'
import { apiError, mockApi, sequence } from '../test/mockApi'
import { capability, needsInformation, readyRecommendation, report } from '../test/fixtures'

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

const snapshotBody = { snapshot_id: 'snap_1', owner_id: 'owner', executable: false }
const previewInput = { host_id: null, report_id: null, snapshot_id: 'snap_1', workload: 'inference', priority: 'quality', purpose: 'chat_ko', live_search: false, min_context_tokens: 2048 }

function openManualForm() {
  render(<HardwarePage hostId="host_1" diagnosis={null} onDiagnosed={() => {}} onBack={() => {}} onNext={() => {}} />)
  fireEvent.click(screen.getByRole('button', { name: '수동으로 사양 입력(미리보기)' }))
}

it('수동 입력 사양으로 미리보기 추천을 보여 주되 설치·실행 경로는 없다', async () => {
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/hardware-snapshots', reply: call => ({ status: 201, body: { ...snapshotBody, manual: call.body?.manual } }) },
    { method: 'POST', path: '/api/v1/recommendations', reply: { status: 201, body: { ...readyRecommendation, input: previewInput, notices: ['수동 입력(사용자 보고) 사양으로 계산한 미리보기입니다.'] } } },
  ])
  openManualForm()
  fireEvent.change(screen.getByLabelText('운영체제'), { target: { value: 'macos' } })
  fireEvent.change(screen.getByLabelText('CPU 아키텍처'), { target: { value: 'aarch64' } })
  fireEvent.change(screen.getByLabelText('총 RAM (GiB)'), { target: { value: '32' } })
  fireEvent.change(screen.getByLabelText('GPU 이름'), { target: { value: '  Apple M5 Max ' } })
  fireEvent.click(screen.getByRole('button', { name: '미리보기 추천 보기' }))
  const result = await screen.findByRole('region', { name: '미리보기 추천 결과' })
  expect(mock.posts('/api/v1/hardware-snapshots')[0].body).toEqual({ manual: { os: 'macos', architecture: 'aarch64', ram_total_bytes: 32 * 2 ** 30, gpu_name: 'Apple M5 Max', provenance: 'user_report' } })
  const request = mock.posts('/api/v1/recommendations')[0].body
  expect(request).toEqual({ snapshot_id: 'snap_1', workload: 'inference', priority: 'quality', purpose: 'chat_ko', live_search: false, min_context_tokens: 2048 })
  expect(result.textContent).toContain('사용자가 입력한 값(관측값 아님)')
  expect(result.textContent).toContain('에이전트를 연결하고 실제 하드웨어 진단을 마친 뒤에만 가능합니다')
  expect(result.textContent).toContain('미리보기 후보는 설치·실행할 수 없습니다')
  expect(result.textContent).toContain('qwen3-0-6b')
  // No plan/consent/execution affordance anywhere, and the wizard cannot advance without a diagnosis.
  expect(screen.queryByRole('button', { name: '설치 계획 보기' })).toBeNull()
  expect(screen.queryByRole('button', { name: /설치 계획 보기|선택|동의|실행/ })).toBeNull()
  expect((screen.getByRole('button', { name: '다음 →' }) as HTMLButtonElement).disabled).toBe(true)
  expect(mock.calls.filter(c => /installation-plans|consents|\/jobs/.test(c.path))).toEqual([])
})

it('빈 항목은 0이 아닌 미확인(null)으로 보내고 부족한 항목을 안내한다', async () => {
  const mock = mockApi([
    { method: 'POST', path: '/api/v1/hardware-snapshots', reply: call => ({ status: 201, body: { ...snapshotBody, manual: call.body?.manual } }) },
    { method: 'POST', path: '/api/v1/recommendations', reply: { status: 201, body: { ...needsInformation, input: previewInput, missing_fields: ['os', 'architecture', 'ram_total_bytes'] } } },
  ])
  openManualForm()
  fireEvent.change(screen.getByLabelText('GPU 이름'), { target: { value: '   ' } })
  fireEvent.click(screen.getByRole('button', { name: '미리보기 추천 보기' }))
  const result = await screen.findByRole('region', { name: '미리보기 추천 결과' })
  expect(mock.posts('/api/v1/hardware-snapshots')[0].body).toEqual({ manual: { os: null, architecture: null, ram_total_bytes: null, gpu_name: null, provenance: 'user_report' } })
  for (const text of ['운영체제', 'CPU 아키텍처', '총 RAM', '위 항목을 입력하거나 에이전트를 연결해 진단해 보세요']) expect(result.textContent).toContain(text)
  expect(screen.queryByRole('button', { name: '하드웨어 다시 진단' })).toBeNull()
})

it('0 이하나 숫자가 아닌 RAM은 보내지 않는다', () => {
  const mock = mockApi([])
  openManualForm()
  for (const value of ['0', '-4', 'abc']) {
    fireEvent.change(screen.getByLabelText('총 RAM (GiB)'), { target: { value } })
    expect((screen.getByRole('button', { name: '미리보기 추천 보기' }) as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByRole('alert').textContent).toContain('0보다 큰 숫자')
  }
  fireEvent.change(screen.getByLabelText('총 RAM (GiB)'), { target: { value: '15.5' } })
  expect((screen.getByRole('button', { name: '미리보기 추천 보기' }) as HTMLButtonElement).disabled).toBe(false)
  expect(mock.calls).toEqual([])
})

it('미리보기 요청 오류를 보여 준다', async () => {
  mockApi([{ method: 'POST', path: '/api/v1/hardware-snapshots', reply: apiError(400, 'INVALID_REQUEST', 'Invalid catalog payload') }])
  openManualForm()
  fireEvent.click(screen.getByRole('button', { name: '미리보기 추천 보기' }))
  expect((await screen.findByRole('alert')).textContent).toContain('미리보기 추천을 받지 못했습니다.')
})
