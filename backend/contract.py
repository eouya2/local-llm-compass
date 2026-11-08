"""OpenAPI operation table and authorization reference decisions, not authentication."""
import json
from pathlib import Path

from pydantic.json_schema import models_json_schema

import models as m

ROOT = Path(__file__).parent
# method, path, request, response, success, roles, resource ownership policy
OPERATIONS = [
    ("get", "/me", None, m.User, 200, ["user"], "self"),
    ("post", "/hosts", m.HostCreate, m.Host, 201, ["user"], "server_owner"),
    ("get", "/hosts", None, list[m.Host], 200, ["user"], "owner_list"),
    ("get", "/hosts/{host_id}", None, m.Host, 200, ["user"], "owner"),
    ("post", "/hosts/{host_id}/runners", m.RunnerCreate, m.RunnerRegistration, 201, ["user"], "owner"),
    ("post", "/runners/{runner_id}/enrollment", m.Enrollment, m.Credential, 200, [], "one_time_secret"),
    ("post", "/runners/{runner_id}/revoke", m.Empty, m.Ack, 200, ["user"], "owner"),
    ("post", "/runners/{runner_id}/heartbeat", m.Heartbeat, m.Runner, 200, ["agent", "worker"], "runner_scope"),
    ("post", "/hosts/{host_id}/diagnostics", m.Empty, m.Diagnostic, 202, ["user"], "owner"),
    ("get", "/hosts/{host_id}/diagnostics/{diagnostic_id}", None, m.Diagnostic, 200, ["user", "agent"], "owner_or_host_scope"),
    ("get", "/hosts/{host_id}/diagnostics", None, list[m.Diagnostic], 200, ["agent"], "host_scope"),
    ("post", "/hosts/{host_id}/capabilities", m.ReportUpload, m.Report, 201, ["agent"], "host_scope"),
    ("get", "/hosts/{host_id}/capabilities/{report_id}", None, m.Report, 200, ["user"], "owner"),
    ("post", "/hardware-snapshots", m.SnapshotCreate, m.Snapshot, 201, ["user"], "server_owner"),
    ("get", "/hardware-snapshots/{snapshot_id}", None, m.Snapshot, 200, ["user"], "owner"),
    ("get", "/models", None, list[m.Model], 200, ["user"], "catalog"),
    ("get", "/datasets", None, list[m.Dataset], 200, ["user"], "catalog"),
    ("post", "/datasets", m.Dataset, m.Dataset, 201, ["user"], "server_owner"),
    ("post", "/recommendations", m.RecommendationCreate, m.Recommendation, 201, ["user"], "owner_references"),
    ("get", "/recommendations/{recommendation_id}", None, m.Recommendation, 200, ["user"], "owner"),
    ("post", "/installation-plans", m.PlanCreate, m.Plan, 201, ["agent"], "host_scope_references"),
    ("get", "/installation-plans/{plan_id}", None, m.Plan, 200, ["user"], "owner"),
    ("post", "/installation-plans/{plan_id}/consents", m.ConsentCreate, m.Consent, 201, ["user"], "owner"),
    ("post", "/jobs", m.JobCreate, m.Job, 202, ["user"], "owner_references"),
    ("get", "/jobs", None, list[m.Job], 200, ["user"], "owner_list"),
    ("get", "/jobs/{job_id}", None, m.Job, 200, ["user"], "owner"),
    ("post", "/jobs/{job_id}/cancel", m.Empty, m.Job, 202, ["user"], "owner"),
    ("post", "/runners/{runner_id}/jobs/claim", m.Empty, m.Lease, 200, ["agent", "worker"], "runner_scope"),
    ("post", "/jobs/{job_id}/lease", m.JobRenewal, m.Lease, 200, ["agent", "worker"], "assigned_runner"),
    ("post", "/jobs/{job_id}/events", m.JobEvent, m.Job, 200, ["agent", "worker"], "assigned_runner"),
]


def authorize(role, allowed_roles, *, authenticated=True, exists=True, owner=True, scope=True):
    """Decision oracle only; production must derive these facts from verified identity + DB."""
    if not authenticated:
        return 401
    if role not in allowed_roles:
        return 403
    if not exists or not owner:
        return 404
    if not scope:
        return 403
    return 200


def transition_allowed(current, target):
    return target in {
        "queued": {"running", "cancelled", "timed_out"},
        "running": {"succeeded", "failed", "cancelled", "timed_out"},
    }.get(current, set())


ERRORS = {400: "INVALID_REQUEST", 401: "UNAUTHENTICATED", 403: "FORBIDDEN",
          404: "NOT_FOUND", 409: "CONFLICT", 501: "NOT_IMPLEMENTED"}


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
        schemas[name]["properties"]["report"] = {"$ref": "#/components/schemas/HardwareReport"}
    schemas["RecommendationCreate"]["oneOf"] = [
        {"required": ["snapshot_id"], "properties": {"snapshot_id": {"type": "string"}, "host_id": {"type": "null"}, "report_id": {"type": "null"}}},
        {"required": ["host_id", "report_id"], "properties": {"host_id": {"type": "string"}, "report_id": {"type": "string"}, "snapshot_id": {"type": "null"}}},
    ]
    training_rule = {"if": {"properties": {"configuration": {"properties": {"workload": {"enum": ["lora", "qlora"]}}}}},
                     "then": {"required": ["dataset"], "properties": {"dataset": {"$ref": "#/components/schemas/Dataset"}}},
                     "else": {"properties": {"dataset": {"type": "null"}}}}
    for name in ("JobCreate", "Job"):
        schemas[name]["allOf"] = [training_rule]
    examples = json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))
    for name, example in examples.items():
        schemas[name]["examples"] = [example]
    headers = {"X-Request-ID": {"schema": {"type": "string", "format": "uuid"}}}
    paths = {"/health": {"get": {"operationId": "health", "security": [], "responses": {
        "200": {"description": "Contract server health; not business readiness", "headers": headers}}}}}
    for method, suffix, request, response, status, roles, ownership in OPERATIONS:
        path = "/api/v1" + suffix
        response_schema = ({"type": "array", "items": {"$ref": "#/components/schemas/" + response.__args__[0].__name__}}
                           if getattr(response, "__origin__", None) is list else {"$ref": "#/components/schemas/" + response.__name__})
        responses = {str(status): {"description": "Proposed success response (stub returns 501)", "headers": headers,
                                   "content": {"application/json": {"schema": response_schema}}}}
        responses[str(status)]["content"]["application/json"]["example"] = (
            [examples[response.__args__[0].__name__]] if getattr(response, "__origin__", None) is list
            else examples[response.__name__])
        for code, name in ERRORS.items():
            responses[str(code)] = {"description": name, "headers": headers,
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"},
                    "example": {"code": name, "message": name, "request_id": "00000000-0000-4000-8000-000000000001", "details": []}}}}
        responses["401"]["headers"] = {**headers, "WWW-Authenticate": {"schema": {"type": "string"}, "example": "Bearer"}}
        operation = {"operationId": method + "_" + suffix.strip("/").replace("/", "_").replace("{", "").replace("}", ""),
                     "summary": suffix, "security": [{"HTTPBearer": []}] if roles else [],
                     "x-roles": roles, "x-ownership": ownership,
                     "description": "Draft contract. See CONTRACT.md for authorization, lifecycle and idempotency invariants.",
                     "responses": responses, "parameters": []}
        for segment in suffix.split("/"):
            if segment.startswith("{"):
                operation["parameters"].append({"name": segment[1:-1], "in": "path", "required": True,
                    "schema": {"type": "string", "pattern": "^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$"}})
        if getattr(response, "__origin__", None) is list:
            operation["parameters"] += [
                {"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50}},
                {"name": "after_id", "in": "query", "schema": {"type": "string"}}]
        if request is not None:
            operation["requestBody"] = {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/" + request.__name__}}}}
            operation["requestBody"]["content"]["application/json"]["example"] = examples[request.__name__]
            if ownership != "one_time_secret":
                operation["parameters"].append({"name": "Idempotency-Key", "in": "header", "required": True,
                    "schema": {"type": "string", "pattern": "^[A-Za-z0-9_-]{16,128}$"}})
            else:
                operation["description"] += " Single-use enrollment secret substitutes for Bearer; expired/used/invalid secret is 401."
        paths.setdefault(path, {})[method] = operation
    return {"openapi": "3.1.0", "info": {"title": "Local LLM Compass API contract draft", "version": "0.1.0"},
            "paths": paths, "components": {"schemas": schemas, "securitySchemes": {
                "HTTPBearer": {"type": "http", "scheme": "bearer", "description": "Verified user/agent/worker credential; issuer pending review"}}}}
