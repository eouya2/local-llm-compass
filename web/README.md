# Local LLM Compass web

React 19 + Vite + TypeScript. The browser flow is: connect this PC (host + agent runner) →
hardware diagnosis by the agent → experience / purpose / workload / priority → recommendation (GPU
candidates first, each with its runtime: MLX / Metal / CUDA / Vulkan / CPU) → server installation plan
(an MLX plan also lists its Python wheels and model files as a breakdown; sizes are the plan
package change's own totals, which already include extra artifacts) → consent → continuous model chat
(계속 대화, the default), or an explicit one-response runtime check (구동 확인) with logs and performance.

The main menu also opens the independent Korean guidebook and owner-scoped job history. History follows
all job-list pages and can reopen an existing job directly, even if the list request is unavailable.
Only the selected job ID and view are kept in the URL (`?job=...&view=history`); prompts, credentials
and local paths are not persisted there. Refreshing a job URL restores status, logs, training results
or chat without creating another job. Finished conversations drain every 200-message cursor page.
Evidence export downloads the server's allowlisted JSON manifest, not model weights or adapter bytes.
Re-execution obtains a fresh diagnosis/recommendation and requires a new plan and consent; it never
automatically retries a job whose process stop is unconfirmed.
The rerun match includes model revision, runtime profile/device/version, context, quantization,
training recipe and speculative configuration. A missing match never silently selects another model.
Live chat history reopens the existing session; ended jobs remain read-only records.
Model chat is text-only: the runtime/diagnostic agent does not give the model local file or shell tools.
Cache inspection/deletion is a local-terminal operation, not a remote browser file-management feature.

## API

- `src/api/client.ts` calls the relative base `/api/v1` (see `backend/openapi.json`; the types in
  `src/api/types.ts` mirror its `components.schemas`). POSTs carry fresh `Idempotency-Key`s by default.
  Job creation retains the exact serialized body and key until confirmed: after an ambiguous response,
  inputs stay locked and only an explicit retry resends that same request. A confirmed job's next
  execution uses a new key. The browser sends no `Authorization` header: the web container's nginx adds
  the local owner credential, and only accepts the page from `http://127.0.0.1:$WEB_PORT` or
  `http://localhost:$WEB_PORT`.
- `GET /hosts/{id}/workload-availability?report_id=...` checks the current diagnosis without creating
  work. Workload choices and recommendation tabs expose LoRA/QLoRA only for available measured
  candidates; loading/errors fail closed for training, with concrete unavailability explanations.
  Fresh requests use canonical `purpose: "chat"` for Korean/general chat. Retired `chat_ko` is
  accepted only as historical response data and normalized only when preparing a new rerun request.
- Connect requests `POST /hosts/{id}/install-command`. After explicit installation consent it shows
  the OS-specific generic command and download, plus a ten-minute single-use code entered at the
  installer's hidden prompt (never in shell command/history or downloaded files). Nothing is stored.
  It polls `GET /hosts/{id}` until online. macOS downloaded `.command` files can need executable
  permission and Gatekeeper approval; a browser cannot install or start the service on its own.
- Job speed and offload come from the agent's job log lines `Performance: key=value ...` (a value
  the runtime does not report, e.g. MLX `load_ms`/`offloaded_layers`, is `unknown` and shown as
  not confirmed) and `GPU offload: device <id>, <n>/<m> layers` (llama.cpp GPU only; MLX has no
  layer offload); MLX jobs add `MLX peak memory: <X> GB`; the last pair `speculative=none` or
  `speculative=draft:<draft_model_id>/<num_draft_tokens>` shows as a speculative-decoding row when a
  draft model was used; the output text from `Output preview (...)`.
- A job-status request failure stops that monitor and offers **상태 다시 확인** for the existing job ID,
  without creating another job. Log failures are reported separately and do not stop status polling;
  recovered logs are deduplicated by sequence. Cancel responses update the visible job immediately,
  aborting the stale monitor before continuing to fetch its final result. Leaving the page aborts
  outstanding creation, monitoring and cancellation requests.
- A candidate's read-time `observed_performance` (this host's latest succeeded job with the same
  model, backend and context) shows as "이 PC 실측 N tok/s"; candidates without one show nothing.
- 대화 모드 creates the job with `input.mode: "chat"` and `idle_timeout_seconds` (the form asks for
  1–60 minutes; single-mode jobs send neither field). The job page polls
  `GET /jobs/{id}/chat/messages?after=<last message_id>` every second until the job is terminal (then
  once more), sends one message at a time with `POST /jobs/{id}/chat/messages` `{content}` (the job's
  `max_tokens` applies), shows each reply's `performance` tok/s, and ends the session with
  `POST /jobs/{id}/cancel` (대화 종료). The chat panel appears only when the created job's own input
  says `mode: "chat"`.
- 자동 튜닝 (inference candidates, "자동 튜닝" on the recommendation step; `src/api/tuning.ts`, a port of
  the terminal app's `tuning_variants`/`tune`): the chosen model's engine plus the same model (name stem,
  weight bits, context) on every other GPU engine, each with and without a draft model, measured with the
  questions of one purpose (대화/문서 작업/코딩/추론·수학; the flow's purpose is preselected). It previews one
  plan per engine with `POST /installation-plans/generate` `speculative` (`default`/`off` for a granted
  draft, else `probe`/`default`; omitted when `default`) and shows every file and the total size; only
  after the owner agrees does it, per setting, generate the plan, record the consent and run one chat
  session: the warm-up question (not measured), the purpose's three questions with `max_tokens` 128, then
  cancel. A setting's speed is the median of the three replies' `performance.generation_tokens_per_second`;
  its draft acceptance comes from the session's `Draft acceptance:` log line. Once an engine has its draft
  acceptance and both speeds, the per-token acceptance α is inverted from the accepted/drafted ratio and
  Theorem 3.8 of Leviathan et al. 2023 (the draft cost solved from the measured speedup) picks the best
  draft-token count in 1..8; a count predicted at least 3% faster is measured once more with `draft_tokens`,
  and the two measured counts then refit a fixed cost per step plus a cost per draft token (non-negative
  least squares), shown as one more line. A refused draft (409) becomes a note; 측정 중단 cancels the running job and
  starts no further one. A stale report (409 `fresh capability report`) stops with a re-diagnosis prompt:
  unlike the terminal app the web does not re-diagnose mid-run. Each engine's fastest setting is remembered
  in `localStorage` (`llm-compass.tuning-v2|<host>|<model key>|<purpose>`) and applied when the plan page
  plans a chat for the same candidate and purpose; a draft 409 then falls back to the recommended default
  with a notice. The fastest setting can start a chat through the plan → consent → job steps with its
  `speculative` mode and `draft_tokens`.
- While a job is running, the agent's latest `Progress: phase=… [stage=…] [done_bytes=…]
  [total_bytes=…] [iteration=…] [iterations=…]` log line shows as a Korean status line on the job
  page, the history detail, the chat waiting text and the tuning list; these lines are left out of the
  raw log list. Unknown phases or keys are ignored and agents that send none show only the job status.
- A candidate's `evidence` (`memory`/`speed`/`quality`: `measured` | `estimated` | null) shows as
  실측/추정 badges per field; older responses without it show none.
- "Hugging Face에서 모델 찾기 (선택)" on the recommendation step: `POST /model-discovery`
  `{format, query?, limit: 12, report_id}` (format choices: GGUF everywhere, MLX on Apple Silicon
  macOS), a table of `found` records (parameters, quant/bits, size and the per-record `estimate`
  memory, tok/s and quality) plus `excluded` repos with their reason, then
  `POST /model-discovery/{discovery_id}/import` `{model_ids}`; after a 201 the stored
  recommendation is dropped and requested again so imported models are ranked. nginx gives the
  search itself (`= /api/v1/model-discovery`) a 180 s read timeout; a search can take minutes.
- C11 requests include `purpose` and `live_search`; the server searches trusted publishers in
  trending/download order (MLX first on Apple Silicon) and automatically catalogs eligible models.
  Candidates show `metrics` source URLs/comparison groups, `purpose_score`, and curated/live provenance.
  Search outages, notices and exclusion reasons are visible; popularity is not a performance claim.
  Read-only optional HF tokens belong in the server `.env`, not the UI:
  https://huggingface.co/docs/hub/security-tokens .
- Chat uses published `generation_defaults` with its source link, or explicitly identified Qwen3
  non-thinking fallback constants. Replies default to 1024, limited to context/4. Below 8192 context,
  a limited-context warning preserves launch and a longer-candidate action; 8192 is a visible
  fallback, 16384 preferred when resources permit. Reply defaults and numeric controls follow the cap.
  Recommendation requests allow a 2048-token minimum so resource-limited short-context fallback is
  possible; the server first attempts 16k and 8k rather than treating that minimum as the preference.
  Context headroom subtracts the reserved reply; it is not a live tokenizer-based remaining counter.
- Training selects active metadata from `GET /datasets` (including `compass-ko-sample-v1`, CC0).
  Recommendations pin measured `configuration.training` (iterations, rank, layers and sequence length);
  jobs reuse that configuration and dataset with `input:null`. Unsupported platforms/resources surface
  concrete exclusions rather than fabricated feasibility. `GET /jobs/{id}/result.training_metrics`
  displays before/after greedy outputs, keyword hits, validation loss, time, memory and adapter hash.
  This is explicitly a training-facts memorization check, not a general intelligence improvement claim.
  Sample file downloads remain runner-authenticated; this UI does not expose the runner lease.
- CLI fallback: `python3 tools/demo_flow.py run --host-id HOST_ID --workload lora --dataset
  compass-ko-sample-v1 --backend mlx --model MODEL_ID --yes` resolves active pinned dataset metadata
  from `/datasets`, uses the selected measured configuration and `input:null`, and prints only the
  returned structured `training_metrics` and adapter metadata. QLoRA uses `--workload qlora`.
  Training minimum context defaults to 256 (the candidate can use a larger measured sequence);
  `--min-context` overrides it. Existing inference/chat defaults and discovery commands are preserved.
- Tests use mocked HTTP and jsdom render/event smoke only. They do not verify real HF search,
  installation, online agents, training or visual layout in an actual browser.

Run the full stack with Compose from the repository root and open `http://127.0.0.1:$WEB_PORT`.
`npm run dev` serves the UI alone; it has no API behind it.

## Guide (FE-06)
Open **한국어 가이드북** in the main menu or visit `/?view=guide`. Search chapter titles and text, then
expand a question to read the answer and steps. The reader only calls authenticated `GET /api/v1/guidebook`;
it needs no selected model, host or diagnosis. Its canonical source is `backend/guidebook.ko.json`:
`{schema_version:"guidebook-v1", title, chapters:[{chapter_id,title,markdown}]}`.
The first paragraph answers the chapter's question. Blank-line-separated blocks support plain paragraphs,
`### ` subheadings, `1. ` steps and `- ` bullets (no inline Markdown or HTML). After editing that JSON, run
`python3 scripts/sync-guidebook.py` to update byte-identical agent and backend package resources
(`agent/src/compass_agent/guidebook.ko.json` and `backend/compass_guidebook/guidebook.ko.json`).
`compass_agent.guidebook.load_guidebook()` reads packaged chapters without networking; the owner API
loads the backend resource via `importlib.resources`, including from an installed wheel.
Existing configuration/failure revision guides below remain independent of this shared handbook.


The guide (`src/components/Guide.tsx`, `src/pages/GuidePage.tsx`) renders reviewed Korean content keyed
by section (`section.*`), configuration (`config.<inference|lora|qlora>.<cpu|metal|mlx|cuda|vulkan>`,
from the candidate runtime; REC-07 runners map `cpu-native`/`metal-native`/`mlx-native`/`cuda-worker`
to cpu/metal/mlx/cuda) and failure code (`failure.<CODE>`). `src/guide/publishing.ts` keeps each key's
revisions: id, `published`/`withdrawn`, publish date, source commit, withdrawal date/reason/replacement,
applicability (OS · runner/backend · model revision · `config-v1`), verification claims
(`verified` | `estimated` | `NOT_TESTED` | `unsupported`, each with scope, source file and evidence
date), per-role reviews (`hardware`, `recommendation`: `pending` until that role's reviewer records an
approval) and automated reproduction checks (commands the author ran, never a review). Verification
labels stay visible. Open **적용 조건·발행 기록** on a candidate or failure entry for applicability,
review records and the **revision 기록** picker. Earlier revisions are restored on this screen only;
withdrawn revisions show a warning and a link to their replacement (or the previous published revision).
All keys are indexed in `src/guide/publishing.ts`, not on the reader page. Process: `docs/GUIDE_PUBLISHING.ko.md`.

Guide tests read repository sources (`?raw`/`import.meta.glob`; `vite.config.ts` widens `server.fs.allow`
to the repository root only under vitest) so drift fails the suite: every failure code in
`agent/src/compass_agent/job_worker.py` and `backend/job_control.py`, the REC-07 runner literal and
`recommendation/fixtures/rec07|rec08` outputs, documented `tools/demo_flow.py`/agent flags and every
cited evidence path. Link/accessibility checks: links are `https://` or point at an existing element,
controls are focusable and named, ids are unique, heading levels never skip, the table of contents
follows section order.

## Checks

```sh
npm ci
npm test       # vitest (jsdom) with a mocked fetch
npm run lint   # oxlint
npm run build  # tsc -b && vite build
```
