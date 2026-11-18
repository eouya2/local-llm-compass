"""Build an allowlisted manifest from a stored job and its immutable references."""
import hashlib
import json
from pathlib import Path
import sys

from capabilities import utc
import catalog as c

LICENSES = frozenset({"mit", "apache-2.0", "cc0-1.0", "cc-by-4.0", "cc-by-nc-4.0",
                      "gpl-3.0-only", "gpl-3.0-or-later", "bsd-2-clause", "bsd-3-clause", "llama3", "llama3.1"})


def checksum(manifest):
    return "sha256:" + hashlib.sha256(c.canonical(manifest)).hexdigest()


def observation_value(container, name, expected):
    field = container.get(name)
    if not isinstance(field, dict):
        return {"status": "missing", "value": None}
    status, value = field.get("status"), field.get("value")
    if status not in ("observed", "estimated", "unknown", "not_applicable", "reported"):
        return {"status": "missing", "value": None}
    if value in expected:
        return {"status": status, "value": value}
    return {"status": status, "value": None}


def manifest_for(connection, job, service_version):
    refs = c.execute(connection, """SELECT r.workload,r.priority,r.algorithm_revision,r.catalog_revision,
        r.status AS recommendation_status,c.estimated_memory_bytes,c.confidence,
        m.revision AS model_revision,m.checksum AS model_checksum,m.license_id,
        p.version AS plan_version,p.digest AS plan_digest,s.status AS consent_status,s.expires_at,
        h.schema_version AS report_schema,h.report,
        j.status AS result_status,j.execution_validation
        FROM recommendations r JOIN candidates c ON c.recommendation_id=r.id AND c.id=:candidate
        JOIN model_revisions m ON m.model_id=c.model_id AND m.revision=c.model_revision
        JOIN installation_plans p ON p.id=:plan AND p.owner_id=r.owner_id
        JOIN consents s ON s.id=:consent AND s.owner_id=p.owner_id AND s.plan_id=p.id
        LEFT JOIN capability_reports h ON h.id=r.report_id
        LEFT JOIN job_results j ON j.job_id=:job
        WHERE r.id=:rec AND r.owner_id=:owner""",
        rec=job["recommendation_id"], candidate=job["candidate_id"], plan=job["plan_id"],
        consent=job["consent_id"], job=job["id"], owner=job["owner_id"]).mappings().one()
    artifacts = c.execute(connection, """SELECT kind,checksum,size_bytes FROM artifacts
        WHERE job_id=:id ORDER BY id""", id=job["id"]).mappings().all()
    events = c.execute(connection, """SELECT sequence,status,progress,recorded_at FROM job_events
        WHERE job_id=:id ORDER BY sequence""", id=job["id"]).mappings().all()
    evidence = c.execute(connection, """SELECT workload,verdict,checked_at FROM support_evidence
        WHERE model_id=:model AND model_revision=:rev ORDER BY checked_at,id""",
        model=job["configuration"]["model_id"], rev=refs["model_revision"]).mappings().all()
    report = refs["report"] or {}
    system = report.get("system") or {}
    configuration = job["configuration"]
    manifest = {
        "job": {"id": job["id"], "status": job["status"], "workload": refs["workload"],
                "backend": configuration["backend"], "context_length": configuration["context_length"],
                "batch_size": configuration["batch_size"]},
        "service_version": service_version,
        "verify_command": "python -m evidence_bundle bundle.json",
        "observation": {"schema_version": refs["report_schema"],
                        "os": observation_value(system, "os", ("macos", "linux", "windows")),
                        "architecture": observation_value(system, "architecture", ("x86_64", "aarch64", "arm64"))},
        "recommendation": {"status": refs["recommendation_status"], "priority": refs["priority"],
                           "algorithm_revision": refs["algorithm_revision"], "catalog_revision": refs["catalog_revision"]},
        "estimate": {"memory_bytes": refs["estimated_memory_bytes"], "confidence": refs["confidence"]},
        "support_evidence": [dict(row) | {"checked_at": utc(row["checked_at"])} for row in evidence],
        "model": {"revision": refs["model_revision"], "checksum": refs["model_checksum"],
                  "license": refs["license_id"] if refs["license_id"].lower() in LICENSES else None},
        "consent": {"status": refs["consent_status"], "expires_at": utc(refs["expires_at"]),
                    "plan_version": refs["plan_version"], "plan_digest": refs["plan_digest"]},
        "events": [dict(row) | {"recorded_at": utc(row["recorded_at"])} for row in events],
        "execution": {"status": refs["result_status"], "validation": refs["execution_validation"]},
        "artifacts": [dict(row) for row in artifacts],
        "artifacts_absent_reason": None if artifacts else (
            "none_recorded" if refs["result_status"] else "result_pending"),
    }
    return {"schema_version": "evidence-bundle-v1", "checksum": checksum(manifest), "manifest": manifest}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m evidence_bundle bundle.json")
    try:
        bundle = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
        valid = bundle["schema_version"] == "evidence-bundle-v1" and bundle["checksum"] == checksum(bundle["manifest"])
    except (OSError, KeyError, ValueError, TypeError):
        valid = False
    if not valid:
        raise SystemExit("Invalid evidence bundle checksum")
    print("Evidence bundle checksum matches")
