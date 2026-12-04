import { expect, it } from 'vitest'
import { formatProgress, isProgressLine, parseProgress } from './format'
import type { LogEntry } from './types'

const MIB = 1024 ** 2
function entries(...messages: string[]): LogEntry[] {
  return messages.map((message, index) => ({ log_id: `log_${index + 1}`, sequence: index + 1, recorded_at: '2026-11-14T10:01:00Z', level: 'info', message }))
}
function text(message: string) {
  const progress = parseProgress(entries(message))
  return progress && formatProgress(progress)
}

it('가장 최근 Progress 줄을 한국어 상태 한 줄로 바꾼다', () => {
  expect(text(`Progress: phase=download stage=model done_bytes=${2113 * MIB} total_bytes=${4410 * MIB}`)).toBe('모델 받는 중 2,113 / 4,410 MiB (48%)')
  expect(text(`Progress: phase=download stage=runtime done_bytes=${12 * MIB}`)).toBe('런타임 받는 중 12 MiB')
  expect(text('Progress: phase=download stage=draft')).toBe('초안 모델 받는 중')
  expect(text('Progress: phase=verify stage=model')).toBe('받아 둔 모델 파일 확인 중')
  expect(text('Progress: phase=load')).toBe('모델을 메모리에 올려 실행하는 중')
  expect(text('Progress: phase=load stage=dataset')).toBe('학습 런타임과 데이터를 준비하는 중')
  expect(text('Progress: phase=ready')).toBe('모델 준비 완료 · 메시지를 기다리는 중')
  expect(text('Progress: phase=generate')).toBe('답변 생성 중')
  expect(text('Progress: phase=train iteration=120 iterations=240')).toBe('학습 120 / 240 스텝')
  expect(text('Progress: phase=train iterations=240')).toBe('학습 중 · 240 스텝 (학습 전후 평가 포함)')
  expect(text('Progress: phase=upload stage=adapter')).toBe('어댑터 올리는 중')
  const logs = entries('Progress: phase=download stage=model done_bytes=1', 'Runtime ready', 'Progress: phase=load')
  expect(parseProgress(logs)).toMatchObject({ phase: 'load' })
  expect(logs.map(isProgressLine)).toEqual([true, false, true])
})

it('Progress 줄이 없거나 모르는 값이면 아무것도 만들지 않고, 모르는 키는 무시한다', () => {
  expect(parseProgress([])).toBeNull()
  expect(parseProgress(entries('Performance: backend=mlx generation_tokens_per_second=450.20', 'In Progress: phase=load'))).toBeNull()
  expect(text('Progress: phase=warmup')).toBeNull()
  expect(text('Progress: stage=model')).toBeNull()
  // The latest line is the state: an unknown newer phase does not fall back to an older one.
  expect(parseProgress(entries('Progress: phase=load', 'Progress: phase=compile'))).toBeNull()
  expect(text('Progress: phase=download stage=cache done_bytes=abc total_bytes=0 eta=3 note')).toBe('파일 받는 중')
  expect(text(`Progress: phase=download stage=model done_bytes=${5 * MIB} total_bytes=${4 * MIB}`)).toBe('모델 받는 중 5 / 4 MiB (100%)')
})
