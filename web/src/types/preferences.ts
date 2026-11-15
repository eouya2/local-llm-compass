import type { Priority, Workload } from '../api/types'
export type Preferences = { experience: '' | 'beginner' | 'experienced' | 'unknown'; workload: '' | Workload; priority: '' | Priority }
export const experienceLabels = { beginner: '처음 사용', experienced: '사용 경험 있음', unknown: '현재 확인하기 어려움' }
export const workloadLabels = { inference: '모델 실행(Inference)', lora: 'LoRA 학습', qlora: 'QLoRA 학습' }
export const priorityLabels = { quality: '품질', speed: '속도', memory: '메모리 절약' }
// Context the recommendation must support (demo_flow.py --min-context default).
export const MIN_CONTEXT_TOKENS = 4096
/** Identity of a recommendation request; RecommendationPage reuses a stored recommendation with the same one. */
export function recommendationRequest(hostId: string, reportId: string, task: Workload, priority: Priority) {
  return `${hostId}|${reportId}|${task}|${priority}`
}
