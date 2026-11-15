import { afterEach, expect, it, vi } from 'vitest'
import { api, ApiError, fetchLogsAfter, prepareJobCreation } from './client'
import { modelFiles, parseOffload, parseOutputPreview, parsePeakMemory, parsePerformance, pythonWheels, runtimeLabel, summarizeReport } from './format'
import { apiError, mockApi } from '../test/mockApi'
import { logs, mlxLogs, mlxPlan, plan, report } from '../test/fixtures'

afterEach(() => { vi.unstubAllGlobals() })

it('POST은 /api/v1 상대 경로, JSON 본문, 매번 새 Idempotency-Key를 보내고 Authorization은 보내지 않는다', async () => {
  const mock = mockApi([{ method: 'POST', path: '/api/v1/hosts', reply: { status: 201, body: { host_id: 'h' } } }])
  await api.createHost('내 PC')
  await api.createHost('내 PC')
  const [first, second] = mock.calls
  expect(mock.fetch.mock.calls[0][0]).toBe('/api/v1/hosts')
  expect(first.body).toEqual({ name: '내 PC' })
  expect(first.headers['Content-Type']).toBe('application/json')
  expect(first.headers['Idempotency-Key']).toMatch(/^[a-f0-9]{32}$/)
  expect(second.headers['Idempotency-Key']).not.toBe(first.headers['Idempotency-Key'])
  expect(Object.keys(first.headers).map(key => key.toLowerCase())).not.toContain('authorization')
})

it('GET에는 Idempotency-Key가 없다', async () => {
  const mock = mockApi([{ method: 'GET', path: '/api/v1/hosts', reply: { body: [] } }])
  expect(await api.listHosts()).toEqual([])
  expect(mock.calls[0].headers['Idempotency-Key']).toBeUndefined()
})

it('오류 응답을 code·message·details가 있는 ApiError로 바꾼다', async () => {
  mockApi([{ method: 'POST', path: '/api/v1/jobs', reply: apiError(409, 'CONFLICT', 'Job does not match the consented plan', [{ field: '/candidate_id', code: 'JOB_REFERENCE_MISMATCH' }]) }])
  const error = await api.createJob(prepareJobCreation({} as never)).catch(failure => failure)
  expect(error).toBeInstanceOf(ApiError)
  expect(error).toMatchObject({ status: 409, code: 'CONFLICT', serverMessage: 'Job does not match the consented plan', details: [{ code: 'JOB_REFERENCE_MISMATCH' }] })
})

it('JSON이 아닌 오류 본문과 네트워크 실패도 ApiError로 다룬다', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('<html>', { status: 502 })))
  await expect(api.listHosts()).rejects.toMatchObject({ status: 502, code: 'HTTP_ERROR', serverMessage: null })
  mockApi([{ method: 'GET', path: '/api/v1/hosts', reply: 'network-error' }])
  await expect(api.listHosts()).rejects.toMatchObject({ status: 0, code: 'NETWORK' })
})

it('로그를 100건 단위로 after_sequence를 이어 가며 모두 가져온다', async () => {
  const page = (start: number, count: number) => Array.from({ length: count }, (_, i) => ({ ...logs[0], log_id: `l${start + i}`, sequence: start + i }))
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/jobs/job_1/logs?limit=100&after_sequence=0', reply: { body: page(1, 100) } },
    { method: 'GET', path: '/api/v1/jobs/job_1/logs?limit=100&after_sequence=100', reply: { body: page(101, 3) } },
  ])
  expect((await fetchLogsAfter('job_1', 0)).map(entry => entry.sequence).at(-1)).toBe(103)
  expect(mock.calls).toHaveLength(2)
})

it('대화 메시지는 처음엔 after 없이, 이후엔 ?after=<message_id>로 가져오고 보낼 때는 content만 보낸다', async () => {
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/jobs/job_1/chat/messages', reply: { body: { messages: [] } } },
    { method: 'GET', path: '/api/v1/jobs/job_1/chat/messages?after=msg%2F1', reply: { body: { messages: [] } } },
    { method: 'POST', path: '/api/v1/jobs/job_1/chat/messages', reply: { status: 201, body: { message_id: 'msg_2' } } },
  ])
  expect(await api.getChatMessages('job_1', null)).toEqual({ messages: [] })
  await api.getChatMessages('job_1', 'msg/1')
  await api.sendChatMessage('job_1', { content: '안녕' })
  expect(mock.calls.map(call => call.path)).toEqual(['/api/v1/jobs/job_1/chat/messages', '/api/v1/jobs/job_1/chat/messages?after=msg%2F1', '/api/v1/jobs/job_1/chat/messages'])
  expect(mock.calls[2].body).toEqual({ content: '안녕' })
  expect(mock.calls[2].headers['Idempotency-Key']).toMatch(/^[a-f0-9]{32}$/)
})

it('에이전트 로그에서 성능·GPU 오프로드·출력 미리보기를 읽는다', () => {
  expect(parsePerformance(logs)).toMatchObject({ backend: 'metal', device: 'MTL0', generation_tokens_per_second: '143.27', prompt_tokens_per_second: '812.40', generated_tokens: '96' })
  expect(parseOffload(logs)).toEqual({ device: 'MTL0', offloaded: '29', total: '29' })
  expect(parseOutputPreview(logs)?.text).toContain('행렬 곱')
  expect(parsePerformance([])).toBeNull()
})

it('MLX 로그는 미보고 값을 unknown으로 두고, GPU 오프로드 줄 없이 MLX 최대 메모리를 읽는다', () => {
  expect(parsePerformance(mlxLogs)).toMatchObject({ backend: 'mlx', device: 'gpu', offloaded_layers: 'unknown', load_ms: 'unknown', generation_tokens_per_second: '450.20', speculative: 'none' })
  expect(parseOffload(mlxLogs)).toBeNull()
  expect(parsePeakMemory(mlxLogs)).toBe('0.689')
  expect(parsePeakMemory(logs)).toBeNull()
  expect(runtimeLabel({ backend: 'mlx' })).toBe('GPU · MLX')
})

it('런타임의 Python 휠 개수·용량과 모델 구성 파일 합계를 센다', () => {
  const mlxRuntime = mlxPlan.changes[0].runtime!
  expect(pythonWheels(mlxRuntime)).toEqual({ count: 3, bytes: 32 * 1024 ** 2 })
  expect(pythonWheels(plan.changes[0].runtime!)).toEqual({ count: 0, bytes: 0 })
  expect(modelFiles(mlxPlan.changes[1].model!)).toEqual({ count: 3, bytes: 630 * 1024 ** 2 + 1000 })
  expect(modelFiles(plan.changes[1].model!)).toEqual({ count: 1, bytes: 804753632 })
})

it('하드웨어 보고서를 표시용 요약으로 바꾸고 미관측 값은 확인되지 않음으로 둔다', () => {
  const summary = summarizeReport(report)
  expect(summary).toMatchObject({ system: 'macOS 27.2 aarch64', cpu: 'Apple M5 Max', ram: '128.0 GiB', ramAvailable: '96.0 GiB' })
  expect(summary.gpus[0]).toMatchObject({ name: 'Apple M5 Max (apple)', driver: '확인되지 않음' })
  expect(summary.gpus[0].memory).toContain('CPU·GPU 공유 메모리')
  expect(summary.storage[0].value).toBe('사용 가능 512.0 GiB / 2000.0 GiB · SSD')
  expect(summarizeReport({ ...report, storage: undefined }).storage).toEqual([])
})
