import { ApiError, PollTimeout } from './client'

const byStatus: Record<number, string> = {
  0: '서버에 연결할 수 없습니다. 웹 서버(Compose)가 실행 중인지 확인해 주세요.',
  400: '요청 값이 올바르지 않습니다.',
  401: '인증되지 않은 요청입니다. 웹 서버의 소유자 설정을 확인해 주세요.',
  403: '요청이 거부되었습니다. 이 페이지를 http://127.0.0.1 또는 localhost 주소로 열었는지 확인해 주세요.',
  404: '요청한 항목을 찾을 수 없습니다.',
  409: '현재 상태와 맞지 않아 처리할 수 없습니다.',
  422: '요청 값이 올바르지 않습니다.',
  501: '서버에서 아직 지원하지 않는 기능입니다.',
  503: '서버가 아직 준비되지 않았습니다. 잠시 후 다시 시도해 주세요.',
}
// Codes whose meaning is more specific than their HTTP status.
const byCode: Record<string, string> = {
  HF_UNAVAILABLE: 'Hugging Face에 연결하지 못했습니다. 인터넷 연결을 확인한 뒤 다시 시도해 주세요. 카탈로그는 바뀌지 않았습니다.',
}

export function describeError(error: unknown) {
  if (error instanceof PollTimeout) return '응답을 기다리는 시간이 초과되었습니다.'
  if (error instanceof ApiError) return byCode[error.code] ?? byStatus[error.status] ?? `서버 오류가 발생했습니다 (HTTP ${error.status}).`
  return '알 수 없는 오류가 발생했습니다.'
}

/** Server message and detail codes, for display next to the Korean summary. */
export function errorDetail(error: unknown) {
  return error instanceof ApiError ? [error.serverMessage, ...error.details.map(d => d.code)].filter(Boolean).join(' · ') : ''
}

/** True for the 409 the backend returns when the capability report is older than its 10-minute window. */
export function needsFreshReport(error: unknown) {
  return error instanceof ApiError && error.status === 409 && /fresh capability report/i.test(error.serverMessage ?? '')
}
