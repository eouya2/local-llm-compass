export type Workload = 'inference' | 'lora' | 'qlora'
export type Choice = {
  candidate_id: string; model_id: string; model_revision: string; license: string
  workload: Workload; runner: string; os: string; backend: string; backend_version: string
  config_version: string; quantization: string | null; context_tokens: number; batch_size: number
  training: { dataset_revision: string; lora_rank: number } | null
  estimated_memory_bytes: number; support: 'supported'; execution_validation: 'PASSED' | 'NOT_TESTED'
  confidence: 'low' | 'medium' | 'high'; reasons: string[]
}
type Metadata = { contract_version: string; catalog_revision: string; algorithm_revision: string; report_id: string; placeholder: boolean }
export type RecommendationResponse = Metadata & (
  | { status: 'ready'; selected: Choice; alternatives: Choice[] }
  | { status: 'needs_information'; missing_fields: string[]; question: string }
  | { status: 'no_candidates'; reasons: string[] }
  | { status: 'invalid_request'; field: string; message: string }
)
