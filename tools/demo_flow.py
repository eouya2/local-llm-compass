#!/usr/bin/env python3
"""Owner-side demo client for the local stack (stdlib only; fallback for the web UI).

Talks to the web entry point (nginx), which adds the local owner credential (D1) to
requests without an Authorization header. Prints a short summary per step and never
prints credentials, secrets or local paths. Exit 0 only when every step succeeded.

1. Register a host and an agent runner. The one-time enrollment secret is written to a
   new owner-only file, never printed:
     python3 tools/demo_flow.py register --name my-mac --secret-file SECRET_FILE
   Then start the agent on that machine as the command printed (secret via stdin).
2. Diagnose, recommend, plan, consent and run one inference job on that host:
     python3 tools/demo_flow.py run --host-id HOST_ID [--priority quality] [--backend gpu]
   --backend picks the first candidate with that runtime backend (any|gpu|cpu|metal|mlx|cuda|vulkan);
   --candidate N picks the N-th listed candidate instead. Consent is asked interactively
   unless --yes is given.
   --chat keeps the model loaded and holds a conversation instead: --prompt is the first
   message, each --message is sent after the previous reply (without --message, further
   messages are read from the terminal; an empty line ends), then the session is ended.
   --model MODEL_ID runs the first candidate of that catalog model (e.g. one imported below).
   --workload lora|qlora --dataset compass-ko-sample-v1 trains the server's active pinned
   sample dataset with the chosen measured configuration and prints actual training_metrics.
   Training is not chat mode; its default minimum context is 256 (inference remains 4096).
   --download-dir DIR (new or empty) saves each server-stored adapter file there after
   checking its SHA-256 against the result and the X-Checksum header.
3. Search trusted Hugging Face publishers, compare and add models to the catalog:
     python3 tools/demo_flow.py discover --host-id HOST_ID --format gguf --query qwen2.5 [--import MODEL_ID]
   Diagnoses first so every found model shows its estimated memory/speed/quality on this PC.

The base URL defaults to http://127.0.0.1:$WEB_PORT (8080 when unset).
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid

GIB = 1024 ** 3
TERMINAL_JOB = ("succeeded", "failed", "cancelled", "timed_out")
OFFLOAD = re.compile(r"GPU offload: device (\S+), (\w+)/(\w+) layers")
# Agent log line (feature/15-gpu-runtime): "Performance: key=value ..." from the runtime's own counters
# (llama.cpp's perf print or mlx-lm's Prompt/Generation lines).
PERFORMANCE = re.compile(r"^Performance: (.+)$", re.MULTILINE)
MLX_PEAK = re.compile(r"^MLX peak memory: (\S+ GB)$", re.MULTILINE)


class DemoError(Exception):
    pass


class Api:
    def __init__(self, base_url, timeout):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        # No proxies: the stack listens on loopback only.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method, path, body=None, timeout=None):
        headers = {"Accept": "application/json"}
        data = None
        if method == "POST":
            headers["Idempotency-Key"] = uuid.uuid4().hex
            headers["Content-Type"] = "application/json"
            data = json.dumps({} if body is None else body).encode()
        request = urllib.request.Request(self.base + "/api/v1" + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=timeout or self.timeout) as response:
                return json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            raise DemoError(f"{method} {path.split('?')[0]} -> HTTP {error.code}: {safe_error(error)}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            reason = getattr(error, "reason", error)
            raise DemoError(f"{method} {path.split('?')[0]} failed: {type(reason).__name__}") from None

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None, timeout=None):
        return self.call("POST", path, body, timeout)

    def download(self, path, limit, timeout=None):
        """(X-Checksum header, body) of a raw owner download, at most `limit` bytes."""
        request = urllib.request.Request(self.base + "/api/v1" + path, method="GET")
        try:
            with self.opener.open(request, timeout=timeout or self.timeout) as response:
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise DemoError(f"GET {path} returned more than {limit} bytes")
                return response.headers.get("X-Checksum"), data
        except urllib.error.HTTPError as error:
            raise DemoError(f"GET {path} -> HTTP {error.code}: {safe_error(error)}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            raise DemoError(f"GET {path} failed: {type(getattr(error, 'reason', error)).__name__}") from None


def download_adapters(api, job_id, artifacts, directory):
    """Save stored adapters under their file names; every byte is checked against the result checksum."""
    os.makedirs(directory, mode=0o700, exist_ok=True)
    if os.listdir(directory):
        raise DemoError("--download-dir must be new or empty")
    saved = 0
    for artifact in artifacts:
        if artifact["kind"] != "adapter":
            continue
        if not artifact.get("stored") or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",
                                                          artifact.get("file_name") or ""):
            raise DemoError("adapter artifact is not stored on the server")
        header, data = api.download(f"/jobs/{job_id}/artifacts/{artifact['artifact_id']}", artifact["size_bytes"])
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        if len(data) != artifact["size_bytes"] or digest != artifact["checksum"] or header != digest:
            raise DemoError(f"downloaded {artifact['file_name']} does not match its recorded checksum")
        descriptor = os.open(os.path.join(directory, artifact["file_name"]), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        print(f"downloaded {artifact['file_name']}: {len(data)} bytes, sha256 verified")
        saved += 1
    return saved


def safe_error(error):
    try:
        value = json.loads(error.read(65536))
    except ValueError:
        return "non-JSON error body"
    message = value.get("message") or value.get("detail") or value.get("code")
    details = [d.get("code") for d in value.get("details") or [] if isinstance(d, dict) and d.get("code")]
    return " ".join(str(part) for part in (message, details or "") if part)


def step(title):
    print(f"\n== {title}", flush=True)


def observed(field):
    if isinstance(field, dict) and field.get("status") == "observed":
        return field.get("value")
    return None


def gib(value):
    return "unknown" if value is None else f"{value / GIB:.1f} GiB"


def poll(fetch, done, timeout, interval=2.0, label="waiting"):
    deadline = time.monotonic() + timeout
    while True:
        value = fetch()
        if done(value):
            return value
        if time.monotonic() >= deadline:
            raise DemoError(f"timed out {label}")
        time.sleep(interval)


def register(api, args):
    if os.path.lexists(args.secret_file):
        raise DemoError("secret file already exists; choose a new path")
    step("Register host and agent runner")
    host = api.post("/hosts", {"name": args.name})
    runner = api.post(f"/hosts/{host['host_id']}/runners", {"kind": "agent", "name": args.name + "-agent"})
    descriptor = os.open(args.secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(runner["enrollment_secret"] + "\n")
    print(f"host_id   {host['host_id']}")
    print(f"runner_id {runner['runner']['runner_id']} (state {runner['runner']['state']}, "
          f"enrollment expires {runner['expires_at']})")
    print("enrollment secret written to the secret file (owner-only); it is used once.")
    print("\nStart the agent on that machine:")
    print(f"  llm-compass-agent connect --server-url {api.base} --allow-insecure-loopback \\\n"
          f"    --host-id {host['host_id']} --runner-id {runner['runner']['runner_id']} \\\n"
          "    --heartbeat-interval 5 --enrollment-secret-stdin --job-workspace <empty private dir> \\\n"
          "    < <secret file>")
    return 0


def summarize_report(report):
    system, cpu, memory = report["system"], report["cpu"], report.get("memory") or {}
    print(f"system  {observed(system['os'])} {observed(system.get('os_version'))} "
          f"{observed(system['architecture'])}, context {observed(system['execution_context'])}")
    print(f"cpu     {observed(cpu['model'])}, {observed(cpu.get('logical_cores'))} logical cores")
    print(f"ram     total {gib(observed(memory.get('environment_total_bytes')))}, "
          f"available {gib(observed(memory.get('environment_available_bytes')))}")
    pools = {pool["id"]: pool for pool in memory.get("pools") or []}
    devices = (report.get("gpu_inventory") or {}).get("devices") or []
    if not devices:
        print("gpu     none detected")
    for device in devices:
        linked = [pools[i] for i in device.get("memory_pool_ids") or [] if i in pools]
        memory_text = ", ".join(f"{pool['kind']} pool available {gib(observed(pool['available_bytes']))}"
                                for pool in linked) or "no memory pool"
        print(f"gpu     {device['id']}: {observed(device['model'])} (vendor {observed(device['vendor'])}, "
              f"driver {observed(device.get('driver_version'))}), {memory_text}")


def choose(candidates, args):
    if args.candidate is not None:
        if not 1 <= args.candidate <= len(candidates):
            raise DemoError(f"--candidate must be 1..{len(candidates)}")
        return candidates[args.candidate - 1]
    for candidate in candidates:
        backend = candidate["runtime"]["backend"]
        if args.model and candidate["configuration"]["model_id"] != args.model:
            continue
        if (args.backend == "any" or backend == args.backend
                or (args.backend == "gpu" and backend != "cpu")):
            return candidate
    raise DemoError(f"no candidate with runtime backend {args.backend}"
                    + (f" and model {args.model}" if args.model else ""))


def evidence_text(candidate):
    """`memory 실측, speed 추정, quality 실측` from the candidate's evidence (absent on old servers)."""
    evidence = candidate.get("evidence") or {}
    parts = [f"{key} {evidence[key]}" for key in ("memory", "speed", "quality") if evidence.get(key)]
    return f", evidence: {', '.join(parts)}" if parts else ""


def confirm(plan, args):
    if args.yes:
        print("consent: given by --yes")
        return
    if not sys.stdin.isatty():
        raise DemoError("consent needs an interactive terminal or --yes")
    if input("Approve this installation plan and run the job? [y/N] ").strip().lower() not in ("y", "yes"):
        raise DemoError("consent declined")


def diagnose(api, args):
    """Wait for the agent, run a fresh HW-01 diagnostic and return its report id."""
    host_id = args.host_id
    step("Wait for the agent")
    poll(lambda: api.get(f"/hosts/{host_id}")["connection"], lambda state: state == "online",
         args.connect_timeout, label="for the agent to connect")
    print("agent online")

    step("Hardware diagnostic (HW-01 report)")
    diagnostic = api.post(f"/hosts/{host_id}/diagnostics")
    diagnostic = poll(lambda: api.get(f"/hosts/{host_id}/diagnostics/{diagnostic['diagnostic_id']}"),
                      lambda value: value["status"] not in ("queued", "running"), args.diagnostic_timeout,
                      label="for the diagnostic")
    if diagnostic["status"] != "succeeded":
        raise DemoError(f"diagnostic {diagnostic['status']} ({diagnostic.get('error_code')})")
    report_id = diagnostic["report_id"]
    report = api.get(f"/hosts/{host_id}/capabilities/{report_id}")["report"]
    print(f"report  {report_id} (schema {report['schema_version']})")
    summarize_report(report)
    return report_id


def discover(api, args):
    report_id = diagnose(api, args)
    step(f"Hugging Face discovery ({args.format}, query {args.query or '-'})")
    found = api.post("/model-discovery", {"format": args.format, "query": args.query, "limit": args.limit,
                                          "report_id": report_id}, timeout=args.discovery_timeout)
    print(f"publishers: {', '.join(found['publishers'])}")
    print(f"search: {found['status']}")
    if found["errors"]:
        print("incomplete: " + "; ".join(found["errors"]))
    for record in found["found"]:
        architecture, estimate = record.get("architecture") or {}, record.get("estimate") or {}
        parameters = architecture.get("parameters")
        speed, quality = estimate.get("generation_tokens_per_second"), estimate.get("quality_score")
        origin = record["hf"]["repo"] if record.get("hf") else record["source"]
        line = f"- {record['model_id']} ({origin}), {record['license']}"
        if parameters:
            line += f", {parameters / 1e9:.2f}B params"
        line += f", {record['quantization'] or record['format']}, {gib(record['size_bytes'])}"
        if estimate:
            line += (f", est. memory {gib(estimate['memory_bytes'])} at ctx {estimate['context_length']}"
                     f" ({estimate['backend']})")
            line += f", est. {speed:.0f} tok/s" if speed else ""
            line += f", est. quality {quality:.3f}" if quality is not None else ""
        print(line + (" [in catalog]" if record.get("in_catalog") else ""))
    reasons = {}
    for item in found["excluded"]:
        reasons[item["reason"]] = reasons.get(item["reason"], 0) + 1
    print(f"excluded: {', '.join(f'{reason} {count}' for reason, count in sorted(reasons.items())) or '-'}")
    if args.import_ids:
        imported = api.post(f"/model-discovery/{found['discovery_id']}/import", {"model_ids": args.import_ids})
        print(f"imported: {', '.join(imported['imported'])}")
    return 0


def run(api, args):
    training = args.workload != "inference"
    if training and args.chat:
        raise DemoError("--chat is only available with --workload inference")
    dataset = None
    if training:
        step(f"Resolve active pinned dataset ({args.dataset})")
        matches = [item for item in api.get("/datasets")
                   if item["dataset_id"] == args.dataset and item["active"] and item["split"] == "train"]
        if len(matches) != 1:
            raise DemoError(f"expected one active training revision of dataset {args.dataset}; found {len(matches)}")
        dataset = {key: matches[0][key] for key in
                   ("dataset_id", "revision", "format", "checksum", "license", "source", "split")}
        print(f"dataset {dataset['dataset_id']}, revision {dataset['revision']}, checksum {dataset['checksum']}")
    host_id = args.host_id
    report_id = diagnose(api, args)
    min_context = args.min_context if args.min_context is not None else (256 if training else 4096)

    step(f"Recommendation ({args.workload}, priority {args.priority})")
    request = {"host_id": host_id, "report_id": report_id, "workload": args.workload,
               "priority": args.priority, "min_context_tokens": min_context}
    if training:
        request |= {"dataset": dataset, "live_search": False}
    recommendation = api.post("/recommendations", request)
    if recommendation["status"] != "ready":
        for excluded in recommendation.get("exclusions") or []:
            print("excluded: " + json.dumps(excluded, ensure_ascii=False))
        raise DemoError(f"recommendation {recommendation['status']}: "
                        f"missing {', '.join(recommendation['missing_fields']) or '-'}")
    candidates = recommendation["candidates"]
    for index, candidate in enumerate(candidates, 1):
        configuration, runtime = candidate["configuration"], candidate["runtime"]
        draft = candidate.get("speculative")
        print(f"{index:>2}. {runtime['backend']:<6} on {runtime['device_id']:<6} {configuration['model_id']} "
              f"({configuration['quantization']}, ctx {configuration['context_length']}), "
              f"est. memory {gib(candidate['estimated_memory_bytes'])}, confidence {candidate['confidence']}, "
              f"runtime {runtime['profile_id']}"
              + (f", draft {draft['draft_model_id']}/{draft['num_draft_tokens']}" if draft else "")
              + evidence_text(candidate))
    chosen = choose(candidates, args)
    configuration = chosen["configuration"]
    print(f"chosen: #{candidates.index(chosen) + 1} {chosen['runtime']['backend']} {configuration['model_id']}")

    step("Installation plan")
    plan = api.post("/installation-plans/generate", {
        "host_id": host_id, "recommendation_id": recommendation["recommendation_id"],
        "candidate_id": chosen["candidate_id"]})
    for change in plan["changes"]:
        detail = change.get("runtime") or {}
        extra = f", backend {detail['backend']}" if detail.get("backend") else ""
        if extras := detail.get("extra_artifacts"):
            # download_bytes already includes the extras (e.g. MLX's wheels, CUDA runtime).
            extra += (f", incl. {len(extras)} extra artifacts "
                      f"{sum(item['download_bytes'] for item in extras) / 1024 ** 2:.0f} MiB")
        if speculative := change.get("speculative"):
            extra += f", speculative draft ({speculative['num_draft_tokens']} tokens)"
        print(f"- {change['kind']}: {change['name']} {change['version']}, download "
              f"{change['download_bytes'] / 1024 ** 2:.0f} MiB{extra}")
    print(f"plan {plan['plan_id']} v{plan['version']}, digest {plan['digest'][:19]}…, expires {plan['expires_at']}")
    confirm(plan, args)
    consent = api.post(f"/installation-plans/{plan['plan_id']}/consents",
                       {"plan_version": plan["version"], "plan_digest": plan["digest"]})
    print(f"consent {consent['consent_id']} {consent['status']}")

    step("Training job" if training else "Chat session" if args.chat else "Inference job")
    job_input = None if training else {"prompt": args.prompt, "max_tokens": args.max_tokens}
    if args.chat:
        job_input |= {"mode": "chat", "idle_timeout_seconds": args.idle_timeout}
    job = api.post("/jobs", {
        "host_id": host_id, "recommendation_id": recommendation["recommendation_id"],
        "candidate_id": chosen["candidate_id"], "plan_id": plan["plan_id"], "consent_id": consent["consent_id"],
        "configuration": configuration, "dataset": dataset, "input": job_input})
    job_id = job["job_id"]
    print(f"job {job_id} {job['status']}")
    seen = [job["status"]]

    def status():
        value = api.get(f"/jobs/{job_id}")["status"]
        if value != seen[-1]:
            seen.append(value)
            print(f"job {value}", flush=True)
        return value

    if args.chat:
        converse(api, job_id, status, args)
    poll(status, lambda value: value in TERMINAL_JOB, args.job_timeout, label="for the job")
    result = api.get(f"/jobs/{job_id}/result")
    logs, after = [], 0
    while True:
        page = api.get(f"/jobs/{job_id}/logs?limit=100&after_sequence={after}")
        logs.extend(page)
        if len(page) < 100:
            break
        after = page[-1]["sequence"]

    step("Result")
    for entry in logs:
        lines = entry["message"].splitlines() or [""]
        if len(lines) > args.preview_lines + 1:
            lines = lines[:args.preview_lines + 1] + ["…"]
        print(f"[{entry['level']}] " + "\n    ".join(lines))
    print(f"status {result['status']}, validation {result['execution_validation']}, "
          f"failure {result['failure_code'] or '-'}")
    text = "\n".join(entry["message"] for entry in logs)
    backend = chosen["runtime"]["backend"]
    if performance := PERFORMANCE.search(text):
        fields = dict(item.split("=", 1) for item in performance.group(1).split() if "=" in item)
        print(f"speed: generation {fields.get('generation_tokens_per_second', 'unknown')} tok/s, "
              f"prompt {fields.get('prompt_tokens_per_second', 'unknown')} tok/s "
              f"({fields.get('backend', '?')} {fields.get('device', '?')}, "
              f"{fields.get('generated_tokens', '?')} tokens, "
              f"{'mlx-lm' if backend == 'mlx' else 'llama.cpp'} counters), "
              f"speculative {fields.get('speculative', 'unknown')}")
    if peak := MLX_PEAK.search(text):
        print(f"MLX peak memory: {peak.group(1)}")
    expected = ("cancelled", "succeeded") if args.chat else ("succeeded",)
    if result["status"] not in expected:
        raise DemoError(f"job {result['status']}")
    if training:
        metrics = result.get("training_metrics")
        if metrics is None:
            raise DemoError("training job completed without reported training_metrics")
        print("training_metrics:")
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
        print("Evaluation: training-facts memorization, not general intelligence improvement.")
        for artifact in result.get("artifacts") or []:
            if artifact["kind"] == "adapter":
                print(f"adapter {artifact.get('file_name') or '-'}: {artifact['size_bytes']} bytes, "
                      f"{artifact['checksum']}, {'stored on server' if artifact.get('stored') else 'not stored'}")
        if args.download_dir:
            step("Download adapters")
            download_adapters(api, job_id, result.get("artifacts") or [], args.download_dir)
        return 0
    # mlx-lm has no layer offload report: MLX always runs on the Metal GPU.
    if backend not in ("cpu", "mlx"):
        offload = OFFLOAD.search(text)
        if offload is None or offload.group(2) != offload.group(3) or not offload.group(2).isdigit():
            raise DemoError("GPU job did not report a full layer offload")
        print(f"GPU: {offload.group(2)}/{offload.group(3)} layers offloaded to {offload.group(1)}")
    return 0


def converse(api, job_id, status, args):
    """Exchange messages; confirmed offline/error exits preserve the existing server job."""

    def reply_to(message_id):
        def answered():
            state = status()
            try:
                messages = api.get(f"/jobs/{job_id}/chat/messages")["messages"]
            except DemoError as error:
                if state in TERMINAL_JOB:
                    raise DemoError(f"chat job {job_id} ended with server status {state}; messages unavailable: {error}") from None
                raise
            reply = next((m for m in messages if m["role"] == "assistant" and m["reply_to"] == message_id), None)
            if reply is not None:
                return reply
            if state in TERMINAL_JOB:
                detail = f"chat job {job_id} ended with server status {state} before replying"
                try:
                    result = api.get(f"/jobs/{job_id}/result")
                except DemoError as error:
                    raise DemoError(f"{detail}; result unavailable: {error}") from None
                raise DemoError(f"{detail}; failure {result.get('failure_code') or '-'}")
            host = api.get(f"/hosts/{args.host_id}")
            if host["connection"] in ("offline", "never_connected"):
                raise DemoError(
                    f"agent for host {args.host_id} is server-confirmed {host['connection']}; "
                    f"job {job_id} remains {state}. Restart/reconnect the existing agent and inspect "
                    "this job, or cancel it explicitly. This client did not cancel, resubmit or retry the job.")
            return None
        reply = poll(answered, lambda value: value is not None, args.job_timeout, interval=1.0,
                     label="for the reply")
        if reply["status"] != "answered":
            raise DemoError(f"chat job {job_id} reply {reply['status']}")
        speed = (reply.get("performance") or {}).get("generation_tokens_per_second")
        print(f"model> {reply['content'].strip()}" + (f"\n       ({speed} tok/s)" if speed else ""))

    first = next(m for m in api.get(f"/jobs/{job_id}/chat/messages")["messages"] if m["role"] == "user")
    print(f"you>   {first['content']}")
    reply_to(first["message_id"])
    pending = list(args.message or [])
    while True:
        if pending:
            text = pending.pop(0)
            print(f"you>   {text}")
        elif args.message or not sys.stdin.isatty():
            break
        else:
            text = input("you>   ").strip()
            if not text:
                break
        message = api.post(f"/jobs/{job_id}/chat/messages", {"content": text})
        reply_to(message["message_id"])
    api.post(f"/jobs/{job_id}/cancel", {})
    print("session ended")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default=f"http://127.0.0.1:{os.environ.get('WEB_PORT') or 8080}",
                        help="Web entry point (default: http://127.0.0.1:$WEB_PORT)")
    parser.add_argument("--http-timeout", type=float, default=30.0)
    commands = parser.add_subparsers(dest="command", required=True)
    reg = commands.add_parser("register", help="Create a host and an agent runner")
    reg.add_argument("--name", required=True)
    reg.add_argument("--secret-file", required=True, help="New file for the one-time enrollment secret")
    flow = commands.add_parser("run", help="Diagnose, recommend, plan, consent and run one job")
    flow.add_argument("--host-id", required=True)
    flow.add_argument("--workload", choices=("inference", "lora", "qlora"), default="inference")
    flow.add_argument("--dataset", default="compass-ko-sample-v1",
                      help="Training dataset id; its active train revision is resolved from the server")
    flow.add_argument("--priority", choices=("quality", "speed", "memory"), default="quality")
    flow.add_argument("--backend", choices=("any", "gpu", "cpu", "metal", "mlx", "cuda", "vulkan"), default="any",
                      help="Runtime backend of the candidate to run (default: the top candidate)")
    flow.add_argument("--candidate", type=int, help="Run the N-th listed candidate (overrides --backend)")
    flow.add_argument("--model", help="Run the first candidate of this catalog model id")
    flow.add_argument("--min-context", type=int,
                      help="Minimum context tokens (default: training 256, inference/chat 4096)")
    flow.add_argument("--prompt", default="Explain in two sentences why GPUs speed up language models.")
    flow.add_argument("--max-tokens", type=int, default=128)
    flow.add_argument("--yes", action="store_true", help="Consent to the generated plan without asking")
    flow.add_argument("--connect-timeout", type=float, default=120)
    flow.add_argument("--diagnostic-timeout", type=float, default=180)
    flow.add_argument("--job-timeout", type=float, default=1800)
    flow.add_argument("--chat", action="store_true", help="Hold a conversation with the model kept loaded")
    flow.add_argument("--message", action="append", help="--chat: a follow-up message (repeatable)")
    flow.add_argument("--idle-timeout", type=int, default=600, help="--chat: end after this many idle seconds")
    flow.add_argument("--preview-lines", type=int, default=8)
    flow.add_argument("--download-dir", help="Training: save the server-stored adapter files to this new/empty directory")
    find = commands.add_parser("discover", help="Search trusted Hugging Face publishers and import models")
    find.add_argument("--host-id", required=True)
    find.add_argument("--format", choices=("gguf", "mlx"), default="gguf")
    find.add_argument("--query", default="")
    find.add_argument("--limit", type=int, default=8)
    find.add_argument("--import", dest="import_ids", action="append", metavar="MODEL_ID",
                      help="Add this found model to the catalog (repeatable)")
    find.add_argument("--connect-timeout", type=float, default=120)
    find.add_argument("--diagnostic-timeout", type=float, default=180)
    find.add_argument("--discovery-timeout", type=float, default=180)
    args = parser.parse_args(argv)
    api = Api(args.base_url, args.http_timeout)
    try:
        return {"register": register, "run": run, "discover": discover}[args.command](api, args)
    except DemoError as error:
        print(f"\nFAILED: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
