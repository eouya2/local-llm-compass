import { afterEach, expect, it } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import demoFlowSource from '../../../tools/demo_flow.py?raw'
import agentCliSource from '../../../agent/src/compass_agent/cli.py?raw'
import Guide from './Guide'
import { RevisionedContent } from './GuideRevision'
import { FAILURES } from '../guide/content'
import type { Revision } from '../guide/publishing'
import type { Candidate } from '../api/types'
import { cpuCandidate, metalCandidate, mlxCandidate, mlxPlan, plan, report } from '../test/fixtures'

afterEach(cleanup)

function section(name: string) {
  return screen.getByRole('region', { name })
}

function training(workload: 'lora' | 'qlora', backend: 'cpu' | 'mlx' | 'cuda'): Candidate {
  const engine = backend === 'mlx' ? 'mlx' : backend === 'cuda' ? 'pytorch' : 'llama.cpp'
  return { ...mlxCandidate, configuration: { ...mlxCandidate.configuration, workload, backend: engine },
    runtime: { profile_id: `test-${backend}`, backend, device_id: backend === 'cpu' ? 'cpu' : 'gpu-0' } }
}

it('shows verification labels and keeps revision, dates, reviews and source files in closed records', () => {
  render(<Guide configuration={mlxCandidate.configuration} candidate={mlxCandidate} plan={mlxPlan} report={report} failureCode={null} />)
  for (const [name, id] of [['이 설정 한눈에 보기', 'summary'], ['이 설정이 무엇인지', 'terms'], ['설치되는 것', 'install'], ['실행 방법', 'run'],
    ['결과 보는 법', 'results'], ['오류 해결', 'errors'], ['검증 여부', 'verification']]) {
    const summary = id === 'summary'
    const meta = within(section(name)).getByRole('group', { name: `section.${id}@r${summary ? 2 : 1} 발행 정보` })
    const details = meta.querySelector('details')!
    expect(details.open).toBe(false)
    expect(meta.querySelector('.revision-label')!.closest('details')).toBeNull()
    fireEvent.click(within(meta).getByText('적용 조건·발행 기록'))
    expect(details.open).toBe(true)
    expect(meta.textContent).toContain(summary ? '발행됨 · 발행 2026-11-16 · 커밋 db246a6' : '발행됨 · 발행 2026-11-16 · 커밋 4d3ff87')
    expect(meta.textContent).toContain('적용: macOS aarch64 · Linux aarch64 · Linux x86_64(WSL2 포함) · 모든 runner · 설정 config-v1')
    expect(meta.textContent).toContain('검수 대기(pending): 하드웨어 재현 검수 · 추천 용어·설정 검수')
  }
  expect(document.body.textContent).not.toContain('승인 ·')
  const run = within(section('실행 방법')).getByRole('group', { name: 'section.run@r1 발행 정보' })
  expect(run.textContent).toContain('자동 재현 확인 (작성자가 실행 · 사람 검수 아님)')
  expect(run.textContent).toContain('python3 tools/demo_flow.py run --help · 2026-11-16 · 통과')
  expect(within(section('오류 해결')).getByRole('group', { name: 'section.errors@r1 발행 정보' }).textContent).toContain('NOT_TESTED')
})

it('quotes only flags the terminal client and the agent really accept in the run section', () => {
  render(<Guide configuration={metalCandidate.configuration} candidate={metalCandidate} plan={plan} report={report} failureCode={null} />)
  const run = section('실행 방법')
  const flags = [...(run.querySelector('.command-block')?.textContent ?? '').matchAll(/--[a-z][a-z-]*/g)].map(match => match[0])
  expect(flags).toEqual(expect.arrayContaining(['--name', '--secret-file', '--host-id', '--priority', '--yes', '--chat', '--prompt', '--message']))
  for (const flag of flags) expect(demoFlowSource, flag).toContain(`"${flag}"`)
  for (const [flag] of (run.querySelector('ol')?.textContent ?? '').matchAll(/--[a-z][a-z-]*/g)) expect(agentCliSource, flag).toContain(`"${flag}"`)
})

it('maps each candidate to its configuration key and keeps verified, NOT_TESTED and unsupported apart', () => {
  const { rerender } = render(<Guide configuration={mlxCandidate.configuration} candidate={mlxCandidate} plan={null} report={report} failureCode={null} />)
  let combination = section('이 조합 안내')
  expect(combination.textContent).toContain('config.inference.mlx')
  expect(within(combination).getByRole('heading', { level: 4 }).textContent).toBe('Apple Silicon MLX 추론')
  expect(combination.textContent).toContain('적용: macOS 26 이상 · Apple Silicon · mlx-native · mlx-lm 0.32.2 · 설정 config-v1')
  expect(combination.textContent).toContain(`이 설정: ${mlxCandidate.configuration.model_revision.slice(0, 12)}`)

  const lines = () => [...section('이 조합 안내').querySelectorAll('.revision-label')].map(node => node.textContent)
  rerender(<Guide configuration={training('lora', 'mlx').configuration} candidate={training('lora', 'mlx')} plan={null} report={report} failureCode={null} />)
  expect(section('이 조합 안내').textContent).toContain('config.lora.mlx')
  expect(lines()).toEqual(['실측 검증 (verified)', '미검증 (NOT_TESTED)'])
  rerender(<Guide configuration={training('qlora', 'cuda').configuration} candidate={training('qlora', 'cuda')} plan={null} report={report} failureCode={null} />)
  combination = section('이 조합 안내')
  expect(combination.textContent).toContain('NVIDIA CUDA QLoRA 학습')
  expect(combination.textContent).toContain('DGX Spark GB10에서 서버가 임대한 제품 작업으로 실행해 실행 검증 PASSED를 받았습니다')
  expect(lines()).toEqual(['실측 검증 (verified)', '실측 검증 (verified)', '미검증 (NOT_TESTED)'])
  fireEvent.click(within(combination).getByText('적용 조건·발행 기록'))
  expect(within(combination).getByRole('combobox', { name: 'revision 기록' })).toHaveProperty('value', 'config.qlora.cuda@r3')
  expect(combination.textContent).toContain('Linux x86_64 · WSL2 외장 NVIDIA GPU — 측정 장비 없음')
  expect(section('이 설정 한눈에 보기').textContent).toContain('NVIDIA 학습 실측은 DGX Spark GB10(Linux aarch64)뿐이며 Linux x86_64·WSL2 외장 GPU는 미검증입니다')
  expect(document.body.textContent).not.toContain('아직 0건')
  rerender(<Guide configuration={training('lora', 'cpu').configuration} candidate={training('lora', 'cpu')} plan={null} report={report} failureCode={null} />)
  expect(section('이 조합 안내').textContent).toContain('llama.cpp CPU LoRA 학습은 지원하지 않음')
  expect(lines()).toEqual(['지원하지 않음 (unsupported)'])
})

it('says there is no reviewed content when the runner is unknown, and shows the selected config version next to the applicability', () => {
  const { rerender } = render(<Guide configuration={metalCandidate.configuration} candidate={null} plan={null} report={null} failureCode={null} />)
  expect(section('이 조합 안내').textContent).toContain('이 조합의 검수된 안내가 없습니다 — 미검증(NOT_TESTED)')
  expect(section('이 조합 안내').querySelector('.revision-meta')).toBeNull()
  rerender(<Guide configuration={cpuCandidate.configuration} candidate={cpuCandidate} plan={plan} report={report} failureCode={null} />)
  expect(within(section('이 조합 안내')).getByRole('group', { name: 'config.inference.cpu@r1 발행 정보' }).textContent).toContain('설정 버전: config-v1 (이 설정: config-v1)')
})

it('lists one row per failure code and marks only the job\'s code as current', () => {
  render(<Guide configuration={metalCandidate.configuration} candidate={metalCandidate} plan={plan} report={report} failureCode="GPU_OFFLOAD_INCOMPLETE" />)
  const table = within(section('오류 해결')).getByRole('table')
  expect(within(table).getAllByRole('row')).toHaveLength(FAILURES.length + 1)
  expect(table.querySelectorAll('[aria-current]')).toHaveLength(1)
  expect(document.getElementById('guide-error-GPU_OFFLOAD_INCOMPLETE')?.getAttribute('aria-current')).toBe('true')
})

it('restores a withdrawn earlier revision on screen with its reason, links back to the replacement and returns to the current one', () => {
  render(<Guide configuration={metalCandidate.configuration} candidate={metalCandidate} plan={plan} report={report} failureCode="LEASE_EXPIRED" />)
  const row = document.getElementById('guide-error-LEASE_EXPIRED')!
  fireEvent.click(within(row).getByText('적용 조건·발행 기록'))
  const picker = within(row).getByRole('combobox', { name: 'revision 기록' }) as HTMLSelectElement
  expect(picker.value).toBe('failure.LEASE_EXPIRED@r2')
  expect(row.textContent).toContain('중지·정리 확인 전에는 새 작업이나 같은 설정으로 재실행하지 마세요')
  expect(within(row).queryByRole('note')).toBeNull()

  fireEvent.change(picker, { target: { value: 'failure.LEASE_EXPIRED@r1' } })
  expect(row.textContent).toContain('에이전트 연결을 복구한 뒤 같은 설정으로 다시 실행하세요')
  const withdrawn = within(row).getByRole('note', { name: 'failure.LEASE_EXPIRED@r1 철회' })
  expect(withdrawn.textContent).toContain('(2026-11-16) 사유: 프로세스 중지가 확인되지 않은 작업을')
  expect(within(row).getByRole('group', { name: 'failure.LEASE_EXPIRED@r1 발행 정보' }).textContent).toContain('철회됨 · 발행 2026-11-15 · 커밋 a39c739')
  expect(within(row).getByRole('status').textContent).toContain('failure.LEASE_EXPIRED@r1을(를) 이 화면에서만 복구해 표시하고 있습니다')
  // Other rows are untouched by this row's selection.
  expect(document.getElementById('guide-error-JOB_WORKLOAD_UNSUPPORTED')?.textContent).not.toContain('추론(inference) 작업만 실행합니다')

  const link = within(withdrawn).getByRole('link', { name: '대체 revision failure.LEASE_EXPIRED@r2 보기' })
  expect(document.getElementById(link.getAttribute('href')!.slice(1))).not.toBeNull()
  fireEvent.click(link)
  expect(picker.value).toBe('failure.LEASE_EXPIRED@r2')
  expect(row.textContent).not.toContain('같은 설정으로 다시 실행하세요(다시 진단')

  fireEvent.change(picker, { target: { value: 'failure.LEASE_EXPIRED@r1' } })
  fireEvent.click(within(row).getByRole('button', { name: '현재 revision failure.LEASE_EXPIRED@r2로 돌아가기' }))
  expect(picker.value).toBe('failure.LEASE_EXPIRED@r2')
  expect(within(row).queryByRole('status')).toBeNull()
})

// Test-only histories for states the published guide does not contain today.
function revision(number: number, status: Revision['status'], text: string, withdrawn: Revision['withdrawn'] = null): Revision {
  return { id: `test.key@r${number}`, key: 'test.key', number, status, publishedAt: `2026-11-1${number}`, commit: null, withdrawn,
    applicability: { os: 'macOS', runner: 'cpu-native', modelRevision: 'any', configVersion: 'config-v1' },
    verification: [{ label: 'estimated', scope: 'test', source: 'test', evidenceDate: null }],
    reviews: [{ role: 'hardware', status: 'pending', reviewer: null, reviewedAt: null, record: null }],
    reproduction: [], body: { title: `제목 ${number}`, text, action: '조치' } }
}

it('when the newest revision is withdrawn without replacement, shows it with its reason and restores the previous published one', () => {
  const revisions = [
    revision(3, 'withdrawn', '잘못된 r3', { at: '2026-11-16', reason: '명령이 틀림', replacedBy: null }),
    revision(2, 'withdrawn', '잘못된 r2', { at: '2026-11-15', reason: '경로가 틀림', replacedBy: 'test.key@r3' }),
    revision(1, 'published', '올바른 r1'),
  ]
  render(<RevisionedContent itemKey="test.key" revisions={revisions}>{shown => <p>{shown.body?.text}</p>}</RevisionedContent>)
  // r1 is the newest published revision, so it is the default.
  expect(screen.getByText('올바른 r1')).toBeTruthy()
  fireEvent.click(screen.getByText('적용 조건·발행 기록'))
  fireEvent.change(screen.getByRole('combobox', { name: 'revision 기록' }), { target: { value: 'test.key@r3' } })
  const note = screen.getByRole('note', { name: 'test.key@r3 철회' })
  expect(note.textContent).toContain('사유: 명령이 틀림')
  fireEvent.click(within(note).getByRole('link', { name: '이전 revision test.key@r1 보기' }))
  expect(screen.getByText('올바른 r1')).toBeTruthy()
  expect(screen.queryByRole('note')).toBeNull()
})

it('warns not to follow a withdrawn revision that has nothing to fall back to', () => {
  render(<RevisionedContent itemKey="test.key" revisions={[revision(1, 'withdrawn', '잘못된 r1', { at: '2026-11-12', reason: '근거 없음', replacedBy: null })]}>
    {shown => <p>{shown.body?.text}</p>}</RevisionedContent>)
  const note = screen.getByRole('note', { name: 'test.key@r1 철회' })
  expect(note.textContent).toContain('대체하거나 되돌릴 발행 revision이 없습니다. 이 안내를 따르지 마세요.')
  expect(within(note).queryByRole('link')).toBeNull()
  expect(screen.queryByRole('combobox')).toBeNull()
})
