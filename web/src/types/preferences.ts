import type { Workload } from './recommendation'
export type Preferences = { experience: '' | 'beginner' | 'experienced' | 'unknown'; workload: '' | Workload; priority: '' | 'quality' | 'speed' | 'memory' }
export const experienceLabels = { beginner: '처음 사용', experienced: '사용 경험 있음', unknown: '현재 확인하기 어려움' }
export const workloadLabels = { inference: '모델 실행(Inference)', lora: 'LoRA 학습', qlora: 'QLoRA 학습' }
export const priorityLabels = { quality: '품질', speed: '속도', memory: '메모리 절약' }
