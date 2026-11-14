import { runtimeLabel } from '../api/format'
import type { RuntimeBackend } from '../api/types'

export default function RuntimeBadge({ runtime }: { runtime: { backend: RuntimeBackend } }) {
  return <span className={`runtime-badge ${runtime.backend === 'cpu' ? 'is-cpu' : 'is-gpu'}`}>{runtimeLabel(runtime)}</span>
}
