"""OpenAPI operation table and authorization reference decisions, not authentication."""
import hashlib
import json
from pathlib import Path

from pydantic.json_schema import models_json_schema

import models as m

ROOT = Path(__file__).parent
# method, path, request, response, success, roles, resource ownership policy
VLLM_CARD = "/hosts/{host_id}/card-routes/vllm"
OPERATIONS = [
    ("get", "/me", None, m.User, 200, ["user"], "self"),
    ("post", "/hosts", m.HostCreate, m.Host, 201, ["user"], "server_owner"),
    ("get", "/hosts", None, list[m.Host], 200, ["user"], "owner_list"),
    ("get", "/hosts/{host_id}", None, m.Host, 200, ["user"], "owner"),
    ("post", "/hosts/{host_id}/runners", m.RunnerCreate, m.RunnerRegistration, 201, ["user"], "owner"),
    ("post", "/hosts/{host_id}/install-command", m.Empty, m.InstallCommand, 201, ["user"], "owner"),
    ("post", "/agent/install-exchange", m.InstallExchange, m.InstallEnrollment, 200, [], "one_time_secret"),
    ("post", "/runners/{runner_id}/enrollment", m.Enrollment, m.Credential, 200, [], "one_time_secret"),
    ("post", "/runners/{runner_id}/revoke", m.Empty, m.Ack, 200, ["user"], "owner"),
    ("post", "/runners/{runner_id}/heartbeat", m.Heartbeat, m.RunnerHeartbeat, 200, ["agent", "worker"], "runner_scope"),
    ("post", "/hosts/{host_id}/diagnostics", m.Empty, m.Diagnostic, 202, ["user"], "owner"),
    ("get", "/hosts/{host_id}/diagnostics/{diagnostic_id}", None, m.Diagnostic, 200, ["user", "agent"], "owner_or_host_scope"),
    ("get", "/hosts/{host_id}/diagnostics", None, list[m.Diagnostic], 200, ["agent"], "host_scope"),
    ("post", "/hosts/{host_id}/diagnostics/{diagnostic_id}/events", m.DiagnosticEvent, m.Diagnostic, 200, ["agent"], "host_scope"),
    ("post", "/hosts/{host_id}/diagnostics/{diagnostic_id}/cancel", m.Empty, m.Diagnostic, 200, ["user"], "owner"),
    ("post", "/hosts/{host_id}/capabilities", m.ReportUpload, m.Report, 201, ["agent"], "host_scope"),
    ("get", "/hosts/{host_id}/capabilities/{report_id}", None, m.Report, 200, ["user"], "owner"),
    ("get", "/hosts/{host_id}/workload-availability", None, m.WorkloadAvailability, 200, ["user"], "owner_references"),
    ("post", VLLM_CARD, m.VllmCardRequest, m.VllmCardPlan, 200, ["user"], "owner_references"),
    ("get", "/guidebook", None, m.Guidebook, 200, ["user"], "self"),
    ("post", "/hardware-snapshots", m.SnapshotCreate, m.Snapshot, 201, ["user"], "server_owner"),
    ("get", "/hardware-snapshots/{snapshot_id}", None, m.Snapshot, 200, ["user"], "owner"),
    ("get", "/models", None, list[m.ModelRecord], 200, ["user"], "catalog"),
    ("post", "/models", m.Model, m.ModelRecord, 201, ["user"], "catalog_write"),
    ("get", "/models/{model_id}/revisions/{revision}", None, m.ModelRecord, 200, ["user"], "catalog"),
    ("post", "/models/{model_id}/revisions/{revision}/deactivate", m.Empty, m.ModelRecord, 200, ["user"], "catalog_write"),
    ("get", "/datasets", None, list[m.DatasetRecord], 200, ["user"], "catalog"),
    ("post", "/datasets", m.Dataset, m.DatasetRecord, 201, ["user"], "server_owner"),
    ("post", "/datasets/upload", m.DatasetUpload, m.DatasetUploaded, 201, ["user"], "server_owner"),
    ("get", "/datasets/{dataset_id}/revisions/{revision}", None, m.DatasetRecord, 200, ["user"], "owner_or_public"),
    ("post", "/datasets/{dataset_id}/revisions/{revision}/deactivate", m.Empty, m.DatasetRecord, 200, ["user"], "owner"),
    ("post", "/recommendations", m.RecommendationCreate, m.Recommendation, 201, ["user"], "owner_references"),
    ("get", "/recommendations/{recommendation_id}", None, m.Recommendation, 200, ["user"], "owner"),
    ("post", "/installation-plans", m.PlanCreate, m.Plan, 201, ["agent"], "host_scope_references"),
    ("post", "/installation-plans/generate", m.ServerPlanCreate, m.Plan, 201, ["user"], "owner_references"),
    ("get", "/installation-plans/{plan_id}", None, m.Plan, 200, ["user"], "owner"),
    ("post", "/installation-plans/{plan_id}/consents", m.ConsentCreate, m.Consent, 201, ["user"], "owner"),
    ("get", "/consents/{consent_id}", None, m.Consent, 200, ["user"], "owner"),
    ("post", "/consents/{consent_id}/revoke", m.Empty, m.Consent, 200, ["user"], "owner"),
    ("post", "/jobs", m.JobCreate, m.Job, 202, ["user"], "owner_references"),
    ("get", "/jobs", None, list[m.Job], 200, ["user"], "owner_list"),
    ("get", "/jobs/{job_id}", None, m.Job, 200, ["user"], "owner"),
    ("post", "/jobs/{job_id}/cancel", m.Empty, m.Job, 202, ["user"], "owner"),
    ("post", "/jobs/{job_id}/retry", m.RetryCreate, m.Job, 202, ["user"], "owner"),
    ("get", "/jobs/{job_id}/logs", None, list[m.LogEntry], 200, ["user"], "owner"),
    ("post", "/jobs/{job_id}/logs", m.LogUpload, m.Ack, 202, ["agent", "worker"], "assigned_runner"),
    ("get", "/jobs/{job_id}/result", None, m.JobResult, 200, ["user"], "owner"),
    ("post", "/jobs/{job_id}/evidence-bundle", m.Empty, m.EvidenceBundle, 200, ["user"], "owner"),
    ("post", "/jobs/{job_id}/result", m.ResultUpload, m.JobResult, 200, ["agent", "worker"], "assigned_runner"),
    ("post", "/runners/{runner_id}/jobs/claim", m.Empty, m.Lease, 200, ["agent", "worker"], "runner_scope"),
    ("post", "/jobs/{job_id}/lease", m.JobRenewal, m.Lease, 200, ["agent", "worker"], "assigned_runner"),
    ("post", "/jobs/{job_id}/stop-confirmation", m.StopConfirmationCreate, m.StopConfirmation, 200,
     ["agent", "worker"], "assigned_runner"),
    ("post", "/jobs/{job_id}/events", m.JobEvent, m.Job, 200, ["agent", "worker"], "assigned_runner"),
    ("get", "/jobs/{job_id}/dataset/files/{name}", None, bytes, 200, ["agent", "worker"], "assigned_runner"),
    ("put", "/jobs/{job_id}/artifacts/{artifact_id}", bytes, m.StoredArtifact, 201, ["agent", "worker"], "assigned_runner"),
    ("get", "/jobs/{job_id}/artifacts/{artifact_id}", None, bytes, 200, ["user"], "owner"),
    ("get", "/jobs/{job_id}/adapter/files/{name}", None, bytes, 200, ["agent", "worker"], "assigned_runner"),
    ("post", "/jobs/{job_id}/chat/messages", m.ChatMessageCreate, m.ChatMessage, 201, ["user"], "owner"),
    ("get", "/jobs/{job_id}/chat/messages", None, m.ChatMessageList, 200, ["user"], "owner"),
    ("post", "/jobs/{job_id}/chat/next", m.ChatPoll, m.ChatNext, 200, ["agent", "worker"], "assigned_runner"),
    ("post", "/jobs/{job_id}/chat/messages/{message_id}/reply", m.ChatReply, m.ChatMessage, 201,
     ["agent", "worker"], "assigned_runner"),
    ("post", "/model-discovery", m.DiscoveryCreate, m.Discovery, 200, ["user"], "catalog_write"),
    ("post", "/model-discovery/{discovery_id}/import", m.DiscoveryImport, m.DiscoveryImported, 201, ["user"],
     "catalog_write"),
]

# Runner chat poll: read-only, so it carries no Idempotency-Key and answers 204 when idle.
POLL = "/jobs/{job_id}/chat/next"
# Model discovery search: every call is a new search result, so no Idempotency-Key (one is ignored).
DISCOVERY = "/model-discovery"
KEYLESS = {POLL, DISCOVERY, VLLM_CARD}


def authorize(role, allowed_roles, *, authenticated=True, exists=True, owner=True, scope=True,
              permissions=(), required_permissions=()):
    """Decision oracle only; production must derive these facts from verified identity + DB."""
    if not authenticated:
        return 401
    if role not in allowed_roles:
        return 403
    if not set(required_permissions) <= set(permissions):
        return 403
    if not exists or not owner:
        return 404
    if not scope:
        return 403
    return 200


def plan_digest(plan):
    """Hash the validated proposed consent scope, never a client-supplied digest."""
    payload = m.PlanCreate.model_validate(plan).model_dump()
    # Legacy plans predate structured artifacts (and speculative drafts). Preserve their exact digest.
    for change in payload["changes"]:
        for field in ("runtime", "model", "speculative", "installed_bytes"):
            if change[field] is None:
                del change[field]
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"), allow_nan=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def transition_allowed(current, target):
    return target in {
        "queued": {"running", "cancelled", "timed_out"},
        "running": {"succeeded", "failed", "cancelled", "timed_out"},
    }.get(current, set())


ERRORS = {400: "INVALID_REQUEST", 401: "UNAUTHENTICATED", 403: "FORBIDDEN",
          404: "NOT_FOUND", 409: "CONFLICT", 501: "NOT_IMPLEMENTED", 502: "HF_UNAVAILABLE", 503: "UNAVAILABLE"}


def authorization_markdown():
    lines = ["# API 인가 매트릭스", "", "생성 명령: `python app.py`. 원본: contract.py OPERATIONS.", "",
             "| Method | 경로 | 호출자 | 소유권 규칙 | 추가 권한 |",
             "| --- | --- | --- | --- | --- |"]
    for method, path, _, _, _, roles, policy in OPERATIONS:
        lines.append(f"| {method.upper()} | /api/v1{path} | {', '.join(roles) or 'one-time secret'} | {policy} | {'catalog:write' if policy == 'catalog_write' else '-'} |")
    lines += ["", "인증 실패 401, 역할/추가 권한/scope 불허 403, 타인/미존재 404.",
              "owner_references: 본문 참조까지 소유권/연결 검사. assigned_runner: 활성 lease와 DB 배정 runner 검사.",
              "owner_or_public: 소유자 또는 명시적 공용 데이터셋. catalog_write: 인증 user와 서버 부여 catalog:write 권한 모두 필요.",
              "이 매트릭스와 정책 함수는 계약이며 실제 인증/DB 접근 제어의 구현 증거가 아니다."]
    return "\n".join(lines) + "\n"


def openapi_contract():
    classes = [value for value in vars(m).values()
               if isinstance(value, type) and issubclass(value, m.Contract) and value is not m.Contract]
    _, generated = models_json_schema([(cls, "validation") for cls in classes],
                                     ref_template="#/components/schemas/{model}")
    schemas = generated["$defs"]
    hw = json.loads((ROOT / "vendor/hw01/schema.json").read_text(encoding="utf-8"))
    definitions = hw.pop("$defs")
    hw = json.loads(json.dumps(hw).replace("#/$defs/", "#/components/schemas/HW_"))
    schemas.update({"HW_" + key: json.loads(json.dumps(value).replace("#/$defs/", "#/components/schemas/HW_"))
                    for key, value in definitions.items()})
    schemas["HardwareReport"] = hw
    for name in ("ReportUpload", "Report"):
        schemas[name]["properties"]["report"] = {"allOf": [
            {"$ref": "#/components/schemas/HardwareReport"},
            {"properties": {"report_id": {"maxLength": 128}}},
        ]}
    schemas["RecommendationCreate"]["oneOf"] = [
        {"required": ["snapshot_id"], "properties": {"snapshot_id": {"type": "string"}, "host_id": {"type": "null"}, "report_id": {"type": "null"}}},
        {"required": ["host_id", "report_id"], "properties": {"host_id": {"type": "string"}, "report_id": {"type": "string"}, "snapshot_id": {"type": "null"}}},
    ]
    schemas["RecommendationCreate"]["allOf"] = [{
        "if": {"properties": {"workload": {"const": "inference"}}},
        "then": {"properties": {"dataset": {"type": "null"}}},
    }]
    schemas["Recommendation"]["allOf"] = [{
        "if": {"properties": {"status": {"const": "ready"}, "input": {"properties": {"workload": {"enum": ["lora", "qlora"]}}}}},
        "then": {"properties": {"input": {"required": ["dataset"], "properties": {"dataset": {"$ref": "#/components/schemas/Dataset"}}}}},
    }]
    training_rule = {"if": {"properties": {"configuration": {"properties": {"workload": {"enum": ["lora", "qlora"]}}}}},
                     "then": {"required": ["dataset"], "properties": {"dataset": {"$ref": "#/components/schemas/Dataset"}}},
                     "else": {"properties": {"dataset": {"type": "null"}}}}
    input_rule = {"if": {"properties": {"configuration": {"properties": {"workload": {"const": "inference"}}}}},
                  "then": {"required": ["input"], "properties": {"input": {"$ref": "#/components/schemas/JobInput"}}},
                  "else": {"properties": {"input": {"type": "null"}}}}
    for name in ("JobCreate", "Job"):
        schemas[name]["allOf"] = [training_rule, input_rule]
    schemas["Configuration"]["allOf"] = [{
        "if": {"properties": {"workload": {"const": "inference"}}},
        "then": {"properties": {"training": {"type": "null"}}},
        "else": {"required": ["training"], "properties": {"training": {"$ref": "#/components/schemas/TrainingSettings"}}},
    }]
    schemas["Lease"]["allOf"] = [{
        "if": {"properties": {"job": {"type": "object", "properties": {
            "configuration": {"properties": {"workload": {"enum": ["lora", "qlora"]}}}}}}},
        "then": {"required": ["dataset_manifest"], "properties": {
            "dataset_manifest": {"$ref": "#/components/schemas/DatasetManifest"}, "speculative": {"type": "null"}}},
        "else": {"properties": {"dataset_manifest": {"type": "null"}}},
    }]
    schemas["LeaseModel"]["allOf"] = [{
        "if": {"properties": {"format": {"enum": ["mlx", "safetensors-snapshot"]}}},
        "then": {"required": ["files"], "properties": {
            "files": {"type": "array", "minItems": 1, "maxItems": m.MAX_MODEL_FILES,
                      "items": {"$ref": "#/components/schemas/LeaseModelFile"}}}},
    }]
    schemas["LeaseRuntime"]["allOf"] = [{
        "if": {"properties": {"name": {"const": "pytorch"}}},
        "then": {"properties": {
            "profile_id": {"enum": sorted(m.CUDA_TRAINING_PROFILE_CONTEXTS)},
            "version": {"const": "2.9.1+cu130"}, "backend": {"const": "cuda"},
            "entrypoint": {"const": "python/bin/python3.13"},
            "accelerator": {"allOf": [{"$ref": "#/components/schemas/LeaseAccelerator"},
                {"properties": {"backend": {"const": "cuda"}, "device": {"const": "CUDA0"},
                                "vendors": {"const": ["nvidia"]},
                                "execution_contexts": {"enum": list(m.CUDA_TRAINING_PROFILE_CONTEXTS.values())},
                                "min_driver_version": {"const": "580.65.06"}}}]},
            "extra_artifacts": {"type": "array", "minItems": 1, "maxItems": 64,
                "items": {"allOf": [{"$ref": "#/components/schemas/LeaseExtraArtifact"},
                                   {"properties": {"role": {"const": "python_wheel"}, "format": {"const": "wheel"}}}]}}
        }},
    }]
    from cuda_training import PROFILE_AARCH64, PROFILE_X86_64, allowed_model_ids

    schemas["Lease"]["allOf"].append({
        "if": {"properties": {"runtime": {"type": "object", "properties": {"name": {"const": "pytorch"}}}}},
        "then": {"properties": {
            "model": {"allOf": [{"$ref": "#/components/schemas/LeaseModel"},
                               {"properties": {"format": {"const": "safetensors-snapshot"}}}]},
            "speculative": {"type": "null"},
            "job": {"allOf": [{"$ref": "#/components/schemas/Job"}, {"properties": {
                "configuration": {"properties": {
                    "backend": {"const": "pytorch"}, "backend_version": {"const": "2.9.1+cu130"},
                    "model_id": {"enum": sorted(allowed_model_ids(PROFILE_AARCH64))},
                    "workload": {"enum": ["lora", "qlora"]}, "batch_size": {"const": 2},
                    "context_length": {"const": 512},
                    "training": {"properties": {"lora_rank": {"const": 8}, "num_layers": {"const": 8},
                                                "iters": {"const": 120}, "max_seq_length": {"const": 512}}},
                    "quantization": {"enum": ["bf16", "nf4"]}}}}}]},
        }},
    })
    schemas["Lease"]["allOf"].append({
        "if": {"properties": {"runtime": {"type": "object", "properties": {
            "profile_id": {"const": PROFILE_X86_64}}}}},
        "then": {"properties": {"job": {"properties": {"configuration": {"properties": {
            "model_id": {"enum": sorted(allowed_model_ids(PROFILE_X86_64))}}}}}}},
    })
    lease_fields = {"job": "Job", "lease_id": None, "expires_at": None, "runtime": "LeaseRuntime", "model": "LeaseModel"}
    schemas["Lease"]["oneOf"] = [
        {"properties": {key: {"type": "null"} for key in lease_fields}},
        {"properties": {key: {"$ref": "#/components/schemas/" + ref} if ref else {"type": "string"}
                        for key, ref in lease_fields.items()}},
    ]
    schemas["DiagnosticEvent"]["oneOf"] = [
        {"properties": {"status": {"const": "failed"}, "error_code": {"type": "string"}}},
        {"properties": {"status": {"const": "running"}, "error_code": {"type": "null"}}},
    ]
    examples = json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))
    for name, example in examples.items():
        schemas[name]["examples"] = [example]
    # Wire examples describe the fixed recipe/model pins, not a claim of a completed GPU run.
    schemas["Configuration"]["examples"].extend(json.loads(
        (ROOT / "examples/cuda-training-configurations.json").read_text(encoding="utf-8")))
    schemas["LeaseModel"]["examples"].append(json.loads(
        (ROOT / "examples/cuda-training-model.json").read_text(encoding="utf-8")))
    headers = {"X-Request-ID": {"schema": {"type": "string", "format": "uuid"}}}
    paths = {"/health": {"get": {"operationId": "health", "security": [], "responses": {
        "200": {"description": "Contract server health; not business readiness", "headers": headers}}}}}
    paths["/health/ready"] = {"get": {"operationId": "readiness", "security": [], "responses": {
        "200": {"description": "Database connected and migration heads match; not business feature readiness", "headers": headers},
        "503": {"description": "Database unavailable, unconfigured or migrations do not match", "headers": headers},
    }}}
    for method, suffix, request, response, status, roles, ownership in OPERATIONS:
        path = "/api/v1" + suffix
        is_catalog = suffix.startswith(("/models", "/datasets"))
        is_capability = ("/diagnostics" in suffix or "/capabilities" in suffix or
                         suffix.startswith(("/installation-plans", "/consents")))
        is_lifecycle = suffix in {"/me", "/hosts", "/hosts/{host_id}", "/hosts/{host_id}/runners",
                                  "/runners/{runner_id}/enrollment", "/runners/{runner_id}/heartbeat",
                                  "/runners/{runner_id}/revoke", "/hosts/{host_id}/install-command",
                                  "/agent/install-exchange"}
        is_job_control = suffix.startswith("/jobs") or suffix == "/runners/{runner_id}/jobs/claim"
        is_discovery = suffix.startswith(DISCOVERY)
        is_readonly_help = suffix in {"/guidebook", VLLM_CARD} or suffix.endswith("/workload-availability")
        implemented = (is_catalog or is_capability or is_lifecycle or is_job_control or is_discovery
                       or is_readonly_help or suffix.startswith("/recommendations"))
        response_schema = ({"type": "string", "format": "binary"} if response is bytes else
                           {"type": "array", "items": {"$ref": "#/components/schemas/" + response.__args__[0].__name__}}
                           if getattr(response, "__origin__", None) is list else {"$ref": "#/components/schemas/" + response.__name__})
        if is_readonly_help:
            success_description = "Read-only response; no recommendation snapshot, job, consent or download is created"
        elif is_lifecycle:
            success_description = "Runner lifecycle response; requires the configured lifecycle policy or a verified identity as applicable"
        elif implemented:
            success_description = "Persisted response after trusted identity verification"
        else:
            success_description = "Proposed success response (stub returns 501)"
        media_type = "application/octet-stream" if response is bytes else "application/json"
        responses = {str(status): {"description": success_description, "headers": headers,
                                   "content": {media_type: {"schema": response_schema}}}}
        if response is bytes:
            responses[str(status)]["headers"] = {**headers, "X-Checksum": {"schema": {"type": "string", "pattern": m.Digest.__metadata__[0].pattern}}}
        else:
            responses[str(status)]["content"][media_type]["example"] = (
                [examples[response.__args__[0].__name__]] if getattr(response, "__origin__", None) is list
                else examples[response.__name__])
        for code, name in ERRORS.items():
            if (code == 503 and not implemented) or (code == 502 and not is_discovery):
                continue
            responses[str(code)] = {"description": name, "headers": headers,
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"},
                    "example": {"code": name, "message": name, "request_id": "00000000-0000-4000-8000-000000000001", "details": []}}}}
        responses["401"]["headers"] = {**headers, "WWW-Authenticate": {"schema": {"type": "string"}, "example": "Bearer"}}
        operation = {"operationId": method + "_" + suffix.strip("/").replace("/", "_").replace("{", "").replace("}", ""),
                     "summary": suffix, "security": [{"HTTPBearer": []}] if roles else [],
                     "x-roles": roles, "x-ownership": ownership,
                     "description": "Draft contract. See CONTRACT.md for authorization, lifecycle and idempotency invariants.",
                     "responses": responses, "parameters": []}
        operation["x-required-permissions"] = ["catalog:write"] if ownership == "catalog_write" else []
        if suffix == VLLM_CARD:
            operation["description"] = ("Read-only plan for the latest owned observed report and an exact public "
                "model revision. No runner lease, execution, image or weight download. Only the installed "
                "local owner client can separately consent to staging and launching the managed container.")
            responses["422"] = {"description": "Unsupported model architecture, precision or incomplete snapshot",
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}
        if suffix.endswith("/workload-availability"):
            operation["parameters"].append({"name": "report_id", "in": "query", "required": True,
                "schema": {"type": "string", "pattern": m.ID.__metadata__[0].pattern}})
        if method == "post" and suffix.endswith("/capabilities"):
            operation["parameters"].append({"name": "response", "in": "query",
                                            "schema": {"type": "string", "const": "receipt"}})
            operation["responses"][str(status)]["content"]["application/json"]["schema"] = {"oneOf": [
                response_schema, {"$ref": "#/components/schemas/ReportReceipt"}]}
        for segment in suffix.split("/"):
            if segment.startswith("{"):
                operation["parameters"].append({"name": segment[1:-1], "in": "path", "required": True,
                    "schema": {"type": "string", "pattern": (r"^[a-f0-9]{40}([a-f0-9]{24})?$" if segment == "{revision}"
                        else r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$" if segment == "{name}"
                        else "^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$")}})
        if getattr(response, "__origin__", None) is list:
            operation["parameters"] += [
                {"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50}},
                {"name": "after_id", "in": "query", "schema": {"type": "string"}}]
            if suffix.endswith("/logs"):
                operation["parameters"][-1] = {"name": "after_sequence", "in": "query", "schema": {"type": "integer", "minimum": 0, "default": 0}}
            elif suffix.endswith("/diagnostics"):
                operation["parameters"].append({"name": "status", "in": "query", "schema": {"type": "string", "const": "queued"}})
            elif suffix in ("/models", "/datasets"):
                operation["parameters"][-1] = {"name": "cursor", "in": "query", "description": "Opaque cursor scoped to caller and catalog query", "schema": {"type": "string"}}
                operation["responses"][str(status)]["headers"] = {**headers, "X-Next-Cursor": {"description": "Omitted on last page", "schema": {"type": "string"}}}
        if suffix == "/jobs/{job_id}/chat/messages" and method == "get":
            operation["parameters"].append({"name": "after", "in": "query", "description":
                "Return messages after this message id (oldest first, at most 200)",
                "schema": {"type": "string", "pattern": "^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$"}})
        if response is bytes and suffix.startswith(("/jobs/{job_id}/dataset/", "/jobs/{job_id}/adapter/")):
            operation["parameters"].append({"name": "lease_id", "in": "query", "required": True,
                "schema": {"type": "string", "pattern": "^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$"}})
            operation["description"] = (
                "Exact pinned dataset bytes; active assigned runner lease on an owned training job required."
                if "/dataset/" in suffix else
                "One of the two adapter files Lease.adapter pins (adapter_config.json, adapters.safetensors), "
                "re-hashed before streaming; active assigned runner lease on the chat job whose input names "
                "adapter_job_id required. 409 ARTIFACT_UNAVAILABLE when the stored file is missing or changed.")
        elif response is bytes:
            operation["responses"][str(status)]["headers"]["Content-Disposition"] = {"schema": {"type": "string"}}
            operation["description"] = ("Verified adapter bytes of an owned job's terminal result (X-Checksum re-hashed "
                                         "before streaming); 404 for foreign or unreferenced artifacts.")
        if request is bytes:
            operation["parameters"] += [
                {"name": "lease_id", "in": "query", "required": True,
                 "schema": {"type": "string", "pattern": "^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$"}},
                {"name": "name", "in": "query", "required": True,
                 "schema": {"type": "string", "pattern": m.ArtifactFileName.__metadata__[0].pattern}},
                {"name": "X-Checksum", "in": "header", "required": True,
                 "schema": {"type": "string", "pattern": m.Digest.__metadata__[0].pattern}},
                {"name": "Content-Length", "in": "header", "required": True,
                 "schema": {"type": "integer", "minimum": 0, "maximum": 512 * 2**20}}]
            operation["requestBody"] = {"required": True, "content": {"application/octet-stream": {
                "schema": {"type": "string", "format": "binary"}}}}
            operation["responses"]["200"] = {**operation["responses"][str(status)],
                                             "description": "Identical bytes were already stored (idempotent re-upload)"}
            operation["description"] = ("Streams one adapter file under the live lease of a running training job. "
                                        "Hashed while received, fsynced and renamed into place; idempotent for identical "
                                        "bytes (200), 409 ARTIFACT_CONFLICT for different bytes, 400 ARTIFACT_TOO_LARGE / "
                                        "ARTIFACT_CHECKSUM_MISMATCH. No Idempotency-Key: PUT replays are naturally idempotent.")
        if suffix == POLL:
            operation["description"] += " Read-only poll: no Idempotency-Key needed; 204 when nothing is pending."
            operation["responses"]["204"] = {"description": "No pending message, or the job's cancel was requested",
                                             "headers": headers}
        if request is not None and request is not bytes:
            operation["requestBody"] = {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/" + request.__name__}}}}
            operation["requestBody"]["content"]["application/json"]["example"] = examples[request.__name__]
            if ownership == "one_time_secret":
                operation["description"] += " Single-use enrollment secret substitutes for Bearer; expired/used/invalid secret is 401."
            elif suffix not in KEYLESS:
                operation["parameters"].append({"name": "Idempotency-Key", "in": "header", "required": True,
                    "schema": {"type": "string", "pattern": "^[A-Za-z0-9_-]{16,128}$"}})
        paths.setdefault(path, {})[method] = operation
    return {"openapi": "3.1.0", "info": {"title": "Local LLM Compass API contract draft", "version": "0.1.0"},
            "paths": paths, "components": {"schemas": schemas, "securitySchemes": {
                "HTTPBearer": {"type": "http", "scheme": "bearer", "description": "Verified user or scoped runner credential; user identity provider pending review"}}}}
