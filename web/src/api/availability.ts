import { useEffect, useState } from 'react'
import { api } from './client'
import type { WorkloadAvailability } from './types'

/** Results belong to one exact diagnosis; old support must never enable a new report. */
export function useWorkloadAvailability(hostId: string, reportId: string) {
  const [attempt, setAttempt] = useState(0)
  const key = `${hostId}|${reportId}|${attempt}`
  const [state, setState] = useState<{ key: string; value: WorkloadAvailability | null; error: unknown }>({ key: '', value: null, error: null })
  useEffect(() => {
    const controller = new AbortController()
    api.getWorkloadAvailability(hostId, reportId, controller.signal).then(value => {
      if (!controller.signal.aborted) setState({ key, value, error: null })
    }, error => {
      if (!controller.signal.aborted) setState({ key, value: null, error })
    })
    return () => controller.abort()
  }, [hostId, reportId, key])
  return { value: state.key === key ? state.value : null, error: state.key === key ? state.error : null, retry: () => setAttempt(current => current + 1) }
}
