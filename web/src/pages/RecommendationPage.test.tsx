import { useState } from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import RecommendationPage from './RecommendationPage'
import type { StoredRecommendation } from './RecommendationPage'
import type { Preferences } from '../types/preferences'
import { apiError, mockApi } from '../test/mockApi'
import type { Reply } from '../test/mockApi'
import { cpuCandidate, discoveredGemma, discovery, evidenceRecommendation, metalCandidate, needsInformation, noCandidates, observedMetal, readyRecommendation, report, workloadAvailability } from '../test/fixtures'
import type { HardwareReport } from '../api/types'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function Harness({ onChoose = () => {}, onTune, onRediagnose = () => {}, hardware = report }: { onChoose?: (c: unknown) => void; onTune?: (c: unknown) => void; onRediagnose?: () => void; hardware?: HardwareReport }) {
  const [recommendation, setRecommendation] = useState<StoredRecommendation | null>(null)
  const [preferences, setPreferences] = useState<Preferences>({ experience: 'beginner', workload: 'inference', priority: 'quality' })
  return <RecommendationPage hostId="host_1" reportId="report_1" report={hardware} preferences={preferences} recommendation={recommendation} onRecommendation={setRecommendation}
    onTaskChange={workload => setPreferences({ ...preferences, workload })} onChoose={onChoose} onTune={onTune} onCatalogChanged={() => setRecommendation(null)} onRediagnose={onRediagnose} onBack={() => {}} />
}
function withReply(reply: Reply | ((workload: unknown) => Reply), extra: Parameters<typeof mockApi>[0] = []) {
  return mockApi([{ method: 'GET', path: '/api/v1/hosts/host_1/workload-availability?report_id=report_1', reply: { body: workloadAvailability } }, { method: 'POST', path: '/api/v1/recommendations', reply: call => typeof reply === 'function' ? reply(call.body?.workload) : reply }, ...extra])
}

it('ready 추천은 GPU(Metal) 후보를 먼저, CPU 후보를 대안으로 보여 주고 고른 후보를 넘긴다', async () => {
  const mock = withReply({ status: 201, body: readyRecommendation })
  const onChoose = vi.fn()
  render(<Harness onChoose={onChoose} />)
  expect(screen.getByRole('status').textContent).toContain('계산하고 있습니다')
  const best = await screen.findByRole('region', { name: '가장 적합한 모델' })
  expect(within(best).getByText('GPU · Metal')).toBeTruthy()
  expect(best.textContent).toContain('qwen3-0-6b')
  expect(best.textContent).toContain('Metal · 장치 gpu-0')
  expect(best.textContent).toContain('llama-cpp-b12110-metal-macos-aarch64')
  expect(best.textContent).toContain('2.0 GiB')
  const alternatives = screen.getByRole('table')
  expect(alternatives.querySelector('.runtime-badge')?.textContent).toBe('CPU')
  expect(mock.posts('/api/v1/recommendations')[0].body).toEqual({ host_id: 'host_1', report_id: 'report_1', workload: 'inference', priority: 'quality', purpose: 'chat', live_search: true, dataset: null, min_context_tokens: 2048 })

  fireEvent.click(within(best).getByRole('button', { name: '설치 계획 보기' }))
  expect(onChoose).toHaveBeenLastCalledWith(metalCandidate)
  fireEvent.click(screen.getByRole('button', { name: '대안 1 설치 계획 보기' }))
  expect(onChoose).toHaveBeenLastCalledWith(cpuCandidate)
})

it('이 PC에서 실측한 후보에는 "이 PC 실측 N tok/s"를, 실측이 없는 후보에는 아무것도 보여 주지 않는다', async () => {
  withReply({ status: 201, body: { ...readyRecommendation, candidates: [observedMetal, { ...cpuCandidate, observed_performance: null }] } })
  render(<Harness />)
  const best = await screen.findByRole('region', { name: '가장 적합한 모델' })
  expect(best.querySelector('.observed-speed')?.textContent).toMatch(/^이 PC 실측 143\.3 tok\/s \(.+ 작업 기준\)$/)
  expect(screen.getByRole('table').querySelector('.observed-speed')).toBeNull()
  cleanup()
  vi.unstubAllGlobals()
  withReply({ status: 201, body: { ...readyRecommendation, candidates: [metalCandidate, { ...cpuCandidate, observed_performance: { ...observedMetal.observed_performance!, generation_tokens_per_second: 21.96 } }] } })
  render(<Harness />)
  const table = await screen.findByRole('table')
  expect(table.textContent).toContain('이 PC 실측 22.0 tok/s')
  expect(screen.getByRole('region', { name: '가장 적합한 모델' }).textContent).not.toContain('이 PC 실측')
})

it('needs_information은 부족한 항목과 다시 진단을 안내한다', async () => {
  withReply({ status: 201, body: needsInformation })
  const onRediagnose = vi.fn()
  render(<Harness onRediagnose={onRediagnose} />)
  expect(await screen.findByRole('heading', { name: '추가 정보 필요' })).toBeTruthy()
  expect(screen.getByText('메모리 예약 정책')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '하드웨어 다시 진단' }))
  expect(onRediagnose).toHaveBeenCalled()
})

it('후보별 순위 근거 누락은 필드 이름 하나로 모아 보여 준다', async () => {
  withReply({ status: 201, body: { ...needsInformation, missing_fields: ['candidates.rec08-a.quality_rank', 'candidates.rec08-b.quality_rank'] } })
  render(<Harness />)
  expect(await screen.findAllByText('후보별 품질 순위 근거')).toHaveLength(1)
})

it('no_candidates는 후보 없음과 조건 변경 안내를 보여 준다', async () => {
  withReply({ status: 201, body: noCandidates })
  render(<Harness />)
  expect(await screen.findByRole('heading', { name: '조건에 맞는 후보 없음' })).toBeTruthy()
  expect(screen.getByText(/모든 하드웨어가 미지원이라는 뜻은 아닙니다/)).toBeTruthy()
  expect(screen.queryByRole('button', { name: '설치 계획 보기' })).toBeNull()
})

it('작업 유형을 바꾸면 그 유형으로 다시 추천을 요청한다', async () => {
  const mock = withReply(workload => ({ status: 201, body: workload === 'lora'
    ? { ...needsInformation, recommendation_id: 'rec_2', input: { ...needsInformation.input, workload: 'lora' }, missing_fields: ['dataset'] }
    : readyRecommendation }), [{ method: 'GET', path: '/api/v1/datasets', reply: { body: [{ dataset_id: 'compass-ko-sample-v1', revision: 'a'.repeat(40), active: true, format: 'jsonl-chat-v1', checksum: `sha256:${'b'.repeat(64)}`, source: 'https://github.com/eouya2/local-llm-compass', split: 'train', license: 'CC0-1.0' }] } }])
  render(<Harness />)
  await screen.findByRole('region', { name: '가장 적합한 모델' })
  fireEvent.click(await screen.findByRole('button', { name: 'LoRA' }))
  expect(await screen.findByRole('heading', { name: '추가 정보 필요' })).toBeTruthy()
  expect(screen.getByLabelText('데이터셋')).toBeTruthy()
  expect(mock.posts('/api/v1/recommendations').map(call => call.body?.workload)).toEqual(['inference', 'lora'])
})

it('오래된 진단 결과로 409가 나면 다시 진단 버튼을, 다른 오류는 다시 시도를 보여 준다', async () => {
  const mock = withReply(apiError(409, 'CONFLICT', 'Recommendation needs the latest fresh capability report'))
  const onRediagnose = vi.fn()
  render(<Harness onRediagnose={onRediagnose} />)
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('추천을 받지 못했습니다.')
  fireEvent.click(within(alert).getByRole('button', { name: '하드웨어 다시 진단' }))
  expect(onRediagnose).toHaveBeenCalled()
  fireEvent.click(within(alert).getByRole('button', { name: '다시 시도' }))
  await waitFor(() => expect(mock.posts('/api/v1/recommendations')).toHaveLength(2))
})

it('서버 준비 전(503) 오류를 안내한다', async () => {
  withReply(apiError(503, 'UNAVAILABLE', 'Recommendation engine is not available'))
  render(<Harness />)
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('서버가 아직 준비되지 않았습니다')
  expect(within(alert).queryByRole('button', { name: '하드웨어 다시 진단' })).toBeNull()
})

it('후보마다 메모리·속도·품질의 실측/추정 배지를 보여 주고, 근거가 없는 서버 응답에는 배지를 그리지 않는다', async () => {
  withReply({ status: 201, body: evidenceRecommendation })
  render(<Harness />)
  const best = await screen.findByRole('region', { name: '가장 적합한 모델' })
  expect(within(within(best).getByRole('list', { name: '수치 근거' })).getAllByRole('listitem').map(item => item.textContent)).toEqual(['메모리 실측', '속도 실측', '품질 실측'])
  expect(best.textContent).toContain('실측 근거 기반 예상치')
  const alternative = within(screen.getByRole('table')).getByRole('list', { name: '수치 근거' })
  expect(within(alternative).getAllByRole('listitem').map(item => item.textContent)).toEqual(['메모리 추정', '속도 추정', '품질 추정'])
  expect(alternative.querySelectorAll('.is-estimated')).toHaveLength(3)
  cleanup()
  vi.unstubAllGlobals()
  withReply({ status: 201, body: { ...readyRecommendation, candidates: [{ ...metalCandidate, evidence: { memory: 'measured', speed: null, quality: 'estimated' } }, cpuCandidate] } })
  render(<Harness />)
  const partial = await screen.findByRole('region', { name: '가장 적합한 모델' })
  expect(within(within(partial).getByRole('list', { name: '수치 근거' })).getAllByRole('listitem').map(item => item.textContent)).toEqual(['메모리 실측', '품질 추정'])
  expect(screen.getByRole('table').querySelector('.evidence-badges')).toBeNull()
})

it('외삽·차용한 메모리는 실측이 아니라 어떻게 추정했는지 배지로 밝힌다', async () => {
  withReply({ status: 201, body: { ...readyRecommendation, candidates: [
    { ...metalCandidate, evidence: { memory: 'estimated', memory_basis: 'extrapolated', speed: 'measured', quality: null } },
    { ...cpuCandidate, evidence: { memory: 'estimated', memory_basis: 'borrowed', speed: null, quality: null } }] } })
  render(<Harness />)
  const best = await screen.findByRole('region', { name: '가장 적합한 모델' })
  const badges = within(within(best).getByRole('list', { name: '수치 근거' })).getAllByRole('listitem')
  expect(badges.map(item => item.textContent)).toEqual(['메모리 외삽 추정', '속도 실측'])
  expect(badges[0].className).toContain('is-estimated')
  expect(badges[0].getAttribute('title')).toContain('더 짧은 문맥 실측')
  const alternative = within(screen.getByRole('table')).getByRole('list', { name: '수치 근거' })
  expect(within(alternative).getAllByRole('listitem').map(item => item.textContent)).toEqual(['메모리 타 장비 실측 차용 추정'])
})

it('Hugging Face 검색 결과를 비교하고 고른 모델을 카탈로그에 추가하면 추천을 다시 받아 추정 배지를 보여 준다', async () => {
  let added = false
  const mock = withReply(() => ({ status: 201, body: added ? evidenceRecommendation : readyRecommendation }), [
    { method: 'POST', path: '/api/v1/model-discovery', reply: { body: { ...discovery, status: 'partial', errors: ['artifact_read:ReadTimeout'] } } },
    { method: 'POST', path: '/api/v1/model-discovery/disc_1/import', reply: () => { added = true; return { status: 201, body: { imported: [discoveredGemma.model_id] } } } },
  ])
  render(<Harness />)
  await screen.findByRole('region', { name: '가장 적합한 모델' })
  expect(mock.posts('/api/v1/model-discovery')).toHaveLength(0)
  fireEvent.click(screen.getByText('Hugging Face에서 모델 찾기 (선택)'))
  const panel = screen.getByRole('region', { name: 'Hugging Face에서 모델 찾기' })
  const format = within(panel).getByRole('combobox', { name: '형식' }) as HTMLSelectElement
  expect([...format.options].map(option => option.value)).toEqual(['mlx', 'gguf'])
  fireEvent.change(within(panel).getByRole('searchbox', { name: '검색어 (선택)' }), { target: { value: '  gemma ' } })
  fireEvent.click(within(panel).getByRole('button', { name: '검색' }))

  const table = await within(panel).findByRole('table')
  expect(within(panel).getByRole('note').textContent).toContain('artifact_read:ReadTimeout')
  expect(mock.posts('/api/v1/model-discovery')[0].body).toEqual({ format: 'mlx', query: 'gemma', limit: 12, report_id: 'report_1' })
  expect(panel.textContent).toContain('검색한 게시자: ggml-org, Qwen')
  expect(panel.textContent).toContain('8,192 토큰 문맥 기준')
  const [, gemma, qwen, gated, moe] = within(table).getAllByRole('row')
  expect([...gemma.querySelectorAll('td, th')].map(cell => cell.textContent)).toEqual([
    '', 'ggml-org/gemma-3-1b-it-GGUFgemma-3-1b-it-Q8_0.gguf', 'apache-2.0', '1.0B', 'Q8_0 · 9.0비트', '1.0 GiB', '1.6 GiB', '180.4 tok/s', '41%', '추가 가능',
  ])
  expect(within(gemma).getByRole('link', { name: 'ggml-org/gemma-3-1b-it-GGUF' }).getAttribute('href')).toBe('https://huggingface.co/ggml-org/gemma-3-1b-it-GGUF')
  expect(qwen.textContent).toContain('4.0B')
  expect(qwen.textContent).toContain('—')
  expect(qwen.textContent).toContain('카탈로그에 있음')
  expect((within(qwen).getByRole('checkbox') as HTMLInputElement).disabled).toBe(true)
  expect(gated.textContent).toContain('접근 승인이 필요한 모델(gated)')
  expect(moe.textContent).toContain('Qwen3-30B-A3B-Q4_K_M.gguf')
  expect(within(moe).queryByRole('checkbox')).toBeNull()

  const add = within(panel).getByRole('button', { name: '카탈로그에 추가 (0)' }) as HTMLButtonElement
  expect(add.disabled).toBe(true)
  fireEvent.click(within(gemma).getByRole('checkbox', { name: 'ggml-org/gemma-3-1b-it-GGUF 선택' }))
  fireEvent.click(within(panel).getByRole('button', { name: '카탈로그에 추가 (1)' }))
  expect((await within(panel).findByRole('status')).textContent).toBe('1개 모델을 카탈로그에 추가했습니다. 추천을 다시 계산합니다.')
  expect(mock.posts('/api/v1/model-discovery/disc_1/import')[0].body).toEqual({ model_ids: [discoveredGemma.model_id] })
  expect(mock.posts('/api/v1/model-discovery/disc_1/import')[0].headers['Idempotency-Key']).toMatch(/^[0-9a-f]{32}$/)

  await waitFor(() => expect(mock.posts('/api/v1/recommendations')).toHaveLength(2))
  const alternatives = await screen.findByRole('table', { name: '추천 순서에 따른 대안 모델 비교' })
  expect(alternatives.textContent).toContain(discoveredGemma.model_id)
  expect(alternatives.textContent).toContain('속도 추정')
  expect(within(gemma).getByText('카탈로그에 있음')).toBeTruthy()
  expect((within(gemma).getByRole('checkbox') as HTMLInputElement).disabled).toBe(true)
})

it('Hugging Face 연결 실패(502 HF_UNAVAILABLE)를 안내하고 다시 시도할 수 있다', async () => {
  const mock = withReply({ status: 201, body: readyRecommendation }, [
    { method: 'POST', path: '/api/v1/model-discovery', reply: apiError(502, 'HF_UNAVAILABLE', 'Hugging Face is unavailable', [{ field: '', code: 'HF_UNAVAILABLE' }]) },
  ])
  render(<Harness />)
  await screen.findByRole('region', { name: '가장 적합한 모델' })
  const panel = screen.getByRole('region', { name: 'Hugging Face에서 모델 찾기' })
  fireEvent.click(within(panel).getByRole('button', { name: '검색' }))
  const alert = await within(panel).findByRole('alert')
  expect(alert.textContent).toContain('모델을 검색하지 못했습니다.')
  expect(alert.textContent).toContain('Hugging Face에 연결하지 못했습니다')
  expect(alert.textContent).toContain('카탈로그는 바뀌지 않았습니다')
  expect(mock.posts('/api/v1/model-discovery')[0].body).toEqual({ format: 'mlx', limit: 12, report_id: 'report_1' })
  fireEvent.click(within(alert).getByRole('button', { name: '다시 시도' }))
  await waitFor(() => expect(mock.posts('/api/v1/model-discovery')).toHaveLength(2))
  expect(within(panel).queryByRole('table')).toBeNull()
})

it('만료된 검색 결과로 추가하면(404) 다시 검색하라고 안내한다', async () => {
  withReply({ status: 201, body: readyRecommendation }, [
    { method: 'POST', path: '/api/v1/model-discovery', reply: { body: discovery } },
    { method: 'POST', path: '/api/v1/model-discovery/disc_1/import', reply: apiError(404, 'NOT_FOUND', 'Discovery not found') },
  ])
  render(<Harness />)
  await screen.findByRole('region', { name: '가장 적합한 모델' })
  const panel = screen.getByRole('region', { name: 'Hugging Face에서 모델 찾기' })
  fireEvent.click(within(panel).getByRole('button', { name: '검색' }))
  fireEvent.click(await within(panel).findByRole('checkbox', { name: 'ggml-org/gemma-3-1b-it-GGUF 선택' }))
  fireEvent.click(within(panel).getByRole('button', { name: '카탈로그에 추가 (1)' }))
  const alert = await within(panel).findByRole('alert')
  expect(alert.textContent).toContain('카탈로그에 추가하지 못했습니다.')
  expect(alert.textContent).toContain('24시간 동안만 유지됩니다')
})

it('Apple Silicon이 아닌 PC에서는 GGUF 형식만 검색할 수 있다', async () => {
  withReply({ status: 201, body: readyRecommendation })
  const linux: HardwareReport = { ...report, system: { ...report.system, os: { ...report.system.os, value: 'linux' }, architecture: { ...report.system.architecture, value: 'x86_64' } } }
  render(<Harness hardware={linux} />)
  await screen.findByRole('region', { name: '가장 적합한 모델' })
  const format = screen.getByRole('combobox', { name: '형식' }) as HTMLSelectElement
  expect([...format.options].map(option => option.textContent)).toEqual(['GGUF (llama.cpp)'])
})

it('does not expose unavailable training or request training recommendations while support is unknown', async () => {
  const mock = mockApi([
    { method: 'GET', path: '/api/v1/hosts/host_1/workload-availability?report_id=report_1', reply: { body: { ...workloadAvailability, training: { lora: { available: false, reason: 'training_not_measured', detail: '이 환경의 실측 지원이 확인되지 않았습니다.', candidate_count: 0 }, qlora: workloadAvailability.training.qlora } } } },
    { method: 'GET', path: '/api/v1/datasets', reply: { body: [{ ...workloadAvailability.dataset, active: true }] } },
  ])
  render(<RecommendationPage hostId="host_1" reportId="report_1" report={report} preferences={{ experience: '', workload: 'lora', priority: 'quality' }} recommendation={null} onRecommendation={() => {}} onTaskChange={() => {}} onChoose={() => {}} onCatalogChanged={() => {}} onRediagnose={() => {}} onBack={() => {}} />)
  expect(screen.queryByRole('button', { name: 'LoRA' })).toBeNull()
  await screen.findByText('이 환경의 실측 지원이 확인되지 않았습니다.', { selector: 'p.notice' })
  expect(screen.queryByRole('button', { name: 'LoRA' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'QLoRA' })).toBeNull()
  expect(mock.posts('/api/v1/recommendations')).toHaveLength(0)
})

it('모델 대화 후보에는 자동 튜닝 진입 버튼이 있고 누르면 그 후보를 넘긴다', async () => {
  const mock = withReply({ status: 201, body: readyRecommendation })
  const onTune = vi.fn()
  render(<Harness onTune={onTune} />)
  const best = await screen.findByRole('region', { name: '가장 적합한 모델' })
  fireEvent.click(within(best).getByRole('button', { name: '자동 튜닝' }))
  expect(onTune).toHaveBeenLastCalledWith(metalCandidate)
  fireEvent.click(screen.getByRole('button', { name: '대안 1 자동 튜닝' }))
  expect(onTune).toHaveBeenLastCalledWith(cpuCandidate)
  // Choosing what to tune sends nothing: plans are only previewed on the tuning page.
  expect(mock.posts('/api/v1/installation-plans/generate')).toHaveLength(0)
})
