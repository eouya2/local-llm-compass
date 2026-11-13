"""Inspect local artifact bytes and workspace capacity, never grant execution."""

from pathlib import Path
import shutil

from .artifact_files import inspect_file_artifact
from .artifact_io import DEFAULT_INSPECTION_BYTES, ReadBudget
from .artifact_oci import inspect_oci_artifact
from .planning import _clock, _stamp, build_plan, verify_plan
from .planning_validation import PlanError, canonical_digest

_INFORMATION_CODES = {
    "artifact_missing", "artifact_metadata_missing", "inspection_budget_exceeded",
    "inspection_read_limit", "unsupported_artifact_format", "unsupported_binary_format",
}


def preflight(request, artifact_paths, workspace, *, plan=None, expected_digest=None,
              now=None, max_bytes=DEFAULT_INSPECTION_BYTES):
    """Bind inspection to the complete request and optionally its reviewed plan.

    An omitted reviewed plan permits useful partial inspection, but never a
    fully verified handoff. Disk observations belong to this local workspace,
    not an attestation that it is the report's host or the eventual executor.
    """
    now = _clock(now)
    budget = ReadBudget(max_bytes)
    planning = build_plan(request, now=now)
    request_digest = canonical_digest(request)
    issues = list(planning["issues"])
    blocked = planning["status"] == "blocked"
    incomplete = planning["status"] != "planned"
    plan_digest = None
    if (plan is None) != (expected_digest is None):
        raise PlanError("plan_digest_pair_required")
    if plan is None:
        incomplete = True
        issues.append({"code": "reviewed_plan_missing", "field": "/plan"})
    else:
        verify_plan(plan, expected_digest, now=now)
        if canonical_digest(plan["plan"]["request"]) != request_digest:
            raise PlanError("preflight_request_mismatch", "/plan/request")
        plan_digest = expected_digest

    artifacts = request["catalog"]["artifacts"]
    ids = {item["id"] for item in artifacts}
    if not isinstance(artifact_paths, dict) or set(artifact_paths) - ids:
        raise PlanError("invalid_artifact_map", "/artifacts")
    for identifier, path in artifact_paths.items():
        if (not isinstance(path, str) or not path or len(path) > 4096
                or any(ord(character) < 32 or ord(character) == 127 for character in path)):
            raise PlanError("invalid_artifact_path", "/artifacts/" + identifier)
    inspected = []
    for artifact in artifacts:
        identifier = artifact["id"]
        field = "/artifacts/" + identifier
        item = {"artifact_id": identifier, "format": artifact["format"]}
        try:
            if identifier not in artifact_paths:
                raise PlanError("artifact_missing")
            if artifact["format"] == "oci":
                facts = inspect_oci_artifact(
                    artifact, Path(artifact_paths[identifier]),
                    runtime_environment=request["catalog"]["runtime_environment"], budget=budget,
                )
            else:
                facts = inspect_file_artifact(
                    artifact, Path(artifact_paths[identifier]),
                    model_layout=request["catalog"]["model_layout"],
                    runtime_environment=request["catalog"]["runtime_environment"],
                    artifacts=artifacts, budget=budget,
                )
            item.update(status="verified", measurements=facts)
        except (PlanError, OSError) as error:
            code = error.code if isinstance(error, PlanError) else "artifact_unavailable"
            missing = code in _INFORMATION_CODES or isinstance(error, OSError)
            item.update(status="needs_information" if missing else "blocked", code=code)
            issues.append({"code": code, "field": field})
            incomplete |= missing
            blocked |= not missing
        inspected.append(item)

    estimated = sum(item["download_bytes"] + item["installed_bytes"] for item in artifacts)
    disk = {"scope": "local_inspection_workspace", "target_host_attested": False,
            "estimate_bytes": estimated, "estimate_source": "catalog_staging_plus_installed",
            "free_bytes": None, "status": "needs_information"}
    if not isinstance(workspace, (str, Path)):
        raise PlanError("invalid_workspace")
    try:
        if not Path(workspace).is_dir():
            raise OSError
        disk["free_bytes"] = shutil.disk_usage(workspace).free
        if disk["free_bytes"] < estimated:
            disk["status"] = "blocked"
            blocked = True
            issues.append({"code": "insufficient_workspace_disk", "field": "/workspace"})
        else:
            disk["status"] = "verified"
    except OSError:
        incomplete = True
        issues.append({"code": "workspace_unavailable", "field": "/workspace"})

    result = {
        "schema_version": "hw03-preflight-v1",
        "status": "blocked" if blocked else "needs_information" if incomplete else "verified",
        "scope": "local_artifact_integrity_and_workspace_capacity",
        "checked_at": _stamp(now), "request_digest": request_digest, "plan_digest": plan_digest,
        "planning_status": planning["status"], "execution_authorized": False,
        "artifacts": inspected, "workspace": disk,
        "bytes_read": budget.consumed, "max_bytes": max_bytes, "issues": issues,
        "limitations": [
            "Not server consent, executor-host attestation, or runtime/GPU/model execution evidence.",
            "Catalog installed-size estimates and system/runtime requirements remain unverified.",
            "Files, disk space and hardware can change; the executor must revalidate before use.",
        ],
    }
    result["inspection_digest"] = canonical_digest(result)
    return result
