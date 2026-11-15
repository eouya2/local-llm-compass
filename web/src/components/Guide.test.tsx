import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'
import Guide, { FailureHelp } from './Guide'
import { FAILURES, VERIFICATION, verificationFor } from '../guide/content'
import type { Candidate, Plan } from '../api/types'
import { cpuCandidate, metalCandidate, mlxCandidate, mlxPlan, plan, report } from '../test/fixtures'

afterEach(cleanup)

function section(name: string) {
  return screen.getByRole('region', { name })
}

it('MLX 후보는 Python wheel·모델 파일 수·작업 폴더 위치와 MLX 실기기 검증을 보여 주고 오프로드·수락률은 해당 없음으로 안내한다', () => {
  render(<Guide configuration={mlxCandidate.configuration} candidate={mlxCandidate} plan={mlxPlan} report={report} failureCode={null} />)
  const summary = section('이 설정 한눈에 보기')
  for (const text of ['macOS 27.2 aarch64', 'GPU · MLX', 'mlx 0.32.2', '8bit', '4,096 토큰', '사용 안 함', '2.0 GiB · 추정치 · 실측값 아님 · 추정 신뢰도 낮음', '96.0 GiB / 128.0 GiB']) {
    expect(summary.textContent).toContain(text)
  }
  const install = section('설치되는 것')
  expect(install.textContent).toContain('Python wheel 3개 32 MiB 포함')
  expect(install.textContent).toContain('파일 3개 · MLX')
  expect(install.textContent).toContain('/cache/')
  expect(section('이 설정이 무엇인지').textContent).toContain('레이어를 나눠 올리는 오프로드 개념이 없습니다')
  expect(section('결과 보는 법').textContent).toContain('수락률은 기록하지 않습니다')
  expect(section('검증 여부').textContent).toContain('macOS Apple Silicon · MLX (mlx-lm 0.32.2) — 실기기 검증됨')
  expect(section('실행 방법').textContent).toContain('tools/demo_flow.py run --host-id <host> --priority quality --yes')
})

it('후보의 C8 근거(evidence)에 따라 메모리·속도·품질을 실측/추정으로 표시하고, 근거가 없는 수치는 행을 두지 않는다', () => {
  const candidate: Candidate = { ...metalCandidate, evidence: { memory: 'measured', speed: 'estimated', quality: null } }
  render(<Guide configuration={candidate.configuration} candidate={candidate} plan={plan} report={report} failureCode={null} />)
  const summary = section('이 설정 한눈에 보기')
  expect(summary.textContent).toContain('2.0 GiB · 실측 근거 기반 예상치')
  expect(summary.textContent).toContain('속도 근거추정 · 파라미터·양자화로 계산')
  expect(summary.textContent).not.toContain('품질 근거')
  cleanup()
  const measured: Candidate = { ...metalCandidate, evidence: { memory: 'estimated', speed: 'measured', quality: 'measured' } }
  render(<Guide configuration={measured.configuration} candidate={measured} plan={plan} report={report} failureCode={null} />)
  const again = section('이 설정 한눈에 보기')
  expect(again.textContent).toContain('2.0 GiB · 추정치 · 파라미터·양자화로 계산')
  expect(again.textContent).toContain('속도 근거실측 · 우리 장비에서 이 모델 파일로 잰 생성 속도')
  expect(again.textContent).toContain('품질 근거실측 · 우리 장비에서 이 모델 파일로 푼 Global-MMLU 정답률')
})

it('초안 모델이 붙은 llama.cpp 후보는 초안 모델·다운로드 크기와 수락률 읽는 법을 보여 준다', () => {
  const draftModel = { ...plan.changes[1].model!, model_id: 'qwen3-0-6b-draft', size_bytes: 600 * 1024 ** 2 }
  const withDraft: Plan = { ...plan, changes: [...plan.changes, {
    kind: 'model', name: 'qwen3-0-6b-draft', version: draftModel.revision, download_bytes: draftModel.size_bytes, privilege: 'user',
    description: 'Pinned draft model', speculative: { draft_model: draftModel, num_draft_tokens: 4 },
  }] }
  const candidate: Candidate = { ...metalCandidate, speculative: { draft_model_id: 'qwen3-0-6b-draft', num_draft_tokens: 4 } }
  render(<Guide configuration={candidate.configuration} candidate={candidate} plan={withDraft} report={report} failureCode={null} />)
  expect(section('이 설정 한눈에 보기').textContent).toContain('초안 모델 qwen3-0-6b-draft · 한 번에 4개 토큰 제안')
  expect(section('설치되는 것').textContent).toContain('초안 모델 · qwen3-0-6b-draft600 MiB')
  expect(section('결과 보는 법').textContent).toContain('Draft acceptance: 96/120 drafted tokens accepted (80.0%)')
  expect(section('이 설정이 무엇인지').textContent).toContain('GPU_OFFLOAD_INCOMPLETE')
})

it('계획과 진단 결과가 없으면 크기·운영체제를 확인되지 않음으로 두고 CPU 오프로드는 쓰지 않는다고 안내한다', () => {
  render(<Guide configuration={cpuCandidate.configuration} candidate={cpuCandidate} plan={null} report={null} failureCode={null} />)
  expect(section('이 설정 한눈에 보기').textContent).toContain('운영체제확인되지 않음')
  expect(section('설치되는 것').textContent).toContain('다운로드 크기를 표시할 수 없습니다')
  expect(section('이 설정이 무엇인지').textContent).toContain('CPU로만 실행하므로 GPU 오프로드를 쓰지 않습니다')
  expect(section('검증 여부').textContent).toContain('llama.cpp CPU — 실기기 검증됨')
})

it('실패 코드 표는 코드마다 한 줄이고, 작업의 실패 코드 줄을 현재 항목으로 표시한다', () => {
  render(<Guide configuration={metalCandidate.configuration} candidate={metalCandidate} plan={plan} report={report} failureCode="GPU_OFFLOAD_INCOMPLETE" />)
  const codes = FAILURES.map(entry => entry.code)
  expect(new Set(codes).size).toBe(codes.length)
  const table = within(section('오류 해결')).getByRole('table')
  expect(within(table).getAllByRole('row')).toHaveLength(codes.length + 1)
  const current = document.getElementById('guide-error-GPU_OFFLOAD_INCOMPLETE')
  expect(current?.getAttribute('aria-current')).toBe('true')
  expect(current?.textContent).toContain('CPU로 자동 전환하지 않습니다')
  expect(table.querySelectorAll('[aria-current]')).toHaveLength(1)
})

it('실기기 기록이 없는 조합은 미검증, 표에 없는 프로필은 검증 기록 없음으로 표시한다', () => {
  expect(verificationFor('llama-cpp-b12110-cuda13-linux-x86-64')?.status).toBe('not_tested')
  expect(verificationFor('llama-cpp-b12110-vulkan-linux-aarch64')?.status).toBe('not_tested')
  expect(verificationFor('mlx-lm-0.32.2-macos-aarch64')?.status).toBe('verified')
  expect(VERIFICATION.find(entry => entry.platform.startsWith('Windows'))?.status).toBe('unsupported')
  const unknown: Candidate = { ...metalCandidate, runtime: { ...metalCandidate.runtime, profile_id: 'llama-cpp-b99999-metal-macos-aarch64' } }
  render(<Guide configuration={unknown.configuration} candidate={unknown} plan={null} report={report} failureCode={null} />)
  expect(section('검증 여부').textContent).toContain('검증 기록에 없는 조합 — 미검증')
})

it('실패 코드 안내는 원인·조치와 가이드 항목 링크를 보여 주고, 모르는 코드는 로그를 보라고 안내한다', () => {
  render(<><FailureHelp code="LEASE_EXPIRED" /><FailureHelp code="SOMETHING_NEW" /></>)
  const known = screen.getByRole('note', { name: '오류 LEASE_EXPIRED 해결' })
  expect(known.textContent).toContain('작업 임대 만료')
  expect(known.textContent).toContain('조치:')
  expect(within(known).getByRole('link').getAttribute('href')).toBe('#guide-error-LEASE_EXPIRED')
  expect(screen.getByRole('note', { name: '오류 SOMETHING_NEW 해결' }).textContent).toContain('가이드에 없는 실패 코드')
})
