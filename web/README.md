# Local LLM Compass web

React 19 + Vite + TypeScript. The browser flow is: connect this PC (host + agent runner) →
hardware diagnosis by the agent → experience / workload / priority → recommendation (GPU
candidates first, each with its runtime: MLX / Metal / CUDA / Vulkan / CPU) → server installation plan
(an MLX plan also lists its Python wheels and model files as a breakdown; sizes are the plan
package change's own totals, which already include extra artifacts) → consent → inference job with logs,
output preview, tokens/sec and GPU offload.

## API

- `src/api/client.ts` calls the relative base `/api/v1` (see `backend/openapi.json`; the types in
  `src/api/types.ts` mirror its `components.schemas`). Every POST carries a fresh
  `Idempotency-Key`. The browser sends no `Authorization` header: the web container's nginx adds
  the local owner credential, and only accepts the page from `http://127.0.0.1:$WEB_PORT` or
  `http://localhost:$WEB_PORT`.
- The agent's one-time enrollment secret is shown once on the connect step and kept only in that
  component's state (never stored or logged).
- Job speed and offload come from the agent's job log lines `Performance: key=value ...` (a value
  the runtime does not report, e.g. MLX `load_ms`/`offloaded_layers`, is `unknown` and shown as
  not confirmed) and `GPU offload: device <id>, <n>/<m> layers` (llama.cpp GPU only; MLX has no
  layer offload); MLX jobs add `MLX peak memory: <X> GB`; the last pair `speculative=none` or
  `speculative=draft:<draft_model_id>/<num_draft_tokens>` shows as a speculative-decoding row when a
  draft model was used; the output text from `Output preview (...)`.

Run the full stack with Compose from the repository root and open `http://127.0.0.1:$WEB_PORT`.
`npm run dev` serves the UI alone; it has no API behind it.

## Checks

```sh
npm ci
npm test       # vitest (jsdom) with a mocked fetch
npm run lint   # oxlint
npm run build  # tsc -b && vite build
```
