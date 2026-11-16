import type { Priority, Purpose, RecommendationCreate, Workload } from '../api/types'
export type Preferences = { experience: '' | 'beginner' | 'experienced' | 'unknown'; workload: '' | Workload; priority: '' | Priority; purpose?: Purpose; live_search?: boolean }
export const purposeLabels = { chat_ko: '한국어 대화', chat: '일반 대화', coding: '코딩', reasoning: '수학·추론', docs: '요약·문서' }
export const experienceLabels = { beginner: '처음 사용', experienced: '사용 경험 있음', unknown: '현재 확인하기 어려움' }
export const workloadLabels = { inference: '모델 실행(Inference)', lora: 'LoRA 학습', qlora: 'QLoRA 학습' }
export const priorityLabels = { quality: '품질', speed: '속도', memory: '메모리 절약' }
// The server prefers 16k, then 8k; allow an explicitly warned 2k fallback when RAM is limited.
export const MIN_CONTEXT_TOKENS = 2048

export function recommendationRequestKey(input: RecommendationCreate) {
  return `${input.host_id}|${input.report_id}|${input.workload}|${input.priority}|${input.purpose ?? 'chat_ko'}|${input.live_search ?? true}|${input.workload !== 'inference' ? JSON.stringify(input.dataset ?? null) : ''}`
}
