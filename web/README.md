# Local LLM Compass web

React 19 + Vite + TypeScript. The browser flow is: connect this PC (host + agent runner) →
hardware diagnosis by the agent → experience / workload / priority → recommendation (GPU
candidates first, each with its runtime: MLX / Metal / CUDA / Vulkan / CPU) → 맞춤 가이드 (FE-06) →
server installation plan (an MLX plan also lists its Python wheels and model files as a breakdown; sizes
are the plan package change's own totals, which already include extra artifacts) → consent → inference
job with logs, output preview, tokens/sec, GPU offload and draft acceptance, or a chat session (대화 모드)
with per-reply tokens/sec. The top bar's 작업 이력 opens the job history.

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
- A candidate's read-time `observed_performance` (this host's latest succeeded job with the same
  model, backend and context) shows as "이 PC 실측 N tok/s"; candidates without one show nothing.
- 대화 모드 creates the job with `input.mode: "chat"` and `idle_timeout_seconds` (the form asks for
  1–60 minutes; single-mode jobs send neither field). The job page polls
  `GET /jobs/{id}/chat/messages?after=<last message_id>` every second until the job is terminal (then
  once more), sends one message at a time with `POST /jobs/{id}/chat/messages` `{content}` (the job's
  `max_tokens` applies), shows each reply's `performance` tok/s, and ends the session with
  `POST /jobs/{id}/cancel` (대화 종료). The chat panel appears only when the created job's own input
  says `mode: "chat"`.
- A candidate's `evidence` (`memory`/`speed`/`quality`: `measured` | `estimated` | null) shows as
  실측/추정 badges per field; older responses without it show none.
- "Hugging Face에서 모델 찾기 (선택)" on the recommendation step: `POST /model-discovery`
  `{format, query?, limit: 12, report_id}` (format choices: GGUF everywhere, MLX on Apple Silicon
  macOS), a table of `found` records (parameters, quant/bits, size and the per-record `estimate`
  memory, tok/s and quality) plus `excluded` repos with their reason, then
  `POST /model-discovery/{discovery_id}/import` `{model_ids}`; after a 201 the stored
  recommendation is dropped and requested again so imported models are ranked. nginx gives the
  search itself (`= /api/v1/model-discovery`) a 180 s read timeout; a search can take minutes.

Run the full stack with Compose from the repository root and open `http://127.0.0.1:$WEB_PORT`.
`npm run dev` serves the UI alone; it has no API behind it.

## 맞춤 가이드 (FE-06)

`src/components/Guide.tsx` builds the Korean guide from the chosen candidate, the server plan and the
host report: what the configuration is (quantization, context, GPU offload, speculative decoding,
MLX/llama.cpp, measured vs estimated), what gets installed and where (`<--job-workspace>/cache`, `jobs/`),
how to run it (web and `tools/demo_flow.py`), how to read the results, troubleshooting and verification.
Memory, speed and quality wording follows the candidate's C8 `evidence` (실측/추정; the shared notes in
`src/guide/content.ts` are also used by the recommendation and history screens).
The reviewed content lives in `src/guide/content.ts`: every fixed job `failure_code` the agent
(`job_worker.py`) and backend (`LEASE_EXPIRED`) can return, with cause/action and the source file, and the
platform × runtime rows verified on real hardware (`docs/evidence`), unverified ones labelled NOT_TESTED.
The guide step generates the installation plan once; the plan step reuses it. A finished job shows the
guide under its result, opened at the failure code's entry (`#guide-error-<CODE>`).

## 작업 이력

`src/pages/HistoryPage.tsx` lists the owner's jobs (`GET /jobs`, pages of 100 via `after_id`, in job-id
order because jobs carry no creation time) and shows a job's configuration, status, result, its
`Performance:` line, draft acceptance and failure-code guide entry (recommendation, plan and report are
fetched by id; a missing one is shown as absent). 증적 번들 calls `POST /jobs/{id}/evidence-bundle` (BE-06)
and downloads the JSON. 같은 설정으로 다시 never replays the old job: it diagnoses the host again,
recomputes the recommendation with the original request, and continues at the guide with the candidate of
the same model revision, runtime backend and context — or at the new recommendation when there is none.

## Checks

```sh
npm ci
npm test       # vitest (jsdom) with a mocked fetch
npm run lint   # oxlint
npm run build  # tsc -b && vite build
```
