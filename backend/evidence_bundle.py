"""Build an allowlisted, reproducible manifest from a stored job and its immutable references."""
import hashlib
import json
from pathlib import Path
import sys

from capabilities import utc
import catalog as c
from host_performance import parse_performance

SCHEMA_VERSION = "evidence-bundle-v2"
# v1 bundles exported before reproduction fields keep verifying with the same checksum rule.
VERIFIABLE = frozenset({"evidence-bundle-v1", SCHEMA_VERSION})
LICENSES = frozenset({"mit", "apache-2.0", "cc0-1.0", "cc-by-4.0", "cc-by-nc-4.0",
                      "gpl-3.0-only", "gpl-3.0-or-later", "bsd-2-clause", "bsd-3-clause", "llama3", "llama3.1"})


def checksum(manifest):
    return "sha256:" + hashlib.sha256(c.canonical(manifest)).hexdigest()


def known_license(value):
    return value if isinstance(value, str) and value.lower() in LICENSES else None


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


def runtime_view(runtime):
    if not isinstance(runtime, dict):
        return None
    return {key: runtime.get(key) for key in ("profile_id", "name", "version", "backend", "checksum",
                                              "source_revision")} | {"license": known_license(runtime.get("license"))}


def performance_view(messages):
    """The job's last parseable `Performance:` line; never the read-time host aggregate."""
    for message in reversed(messages):
        parsed = parse_performance(message)
        if parsed is not None:
            backend, generation, prompt = parsed
            return {"backend": backend, "generation_tokens_per_second": generation,
                    "prompt_tokens_per_second": prompt}
    return None


def reproduce(job, configuration, priority, runtime, dataset):
    """demo_flow and API steps that re-select the same pins; user prompts and secrets stay out."""
    args = ["run", "--host-id", "<HOST_ID>", "--workload", configuration["workload"],
            "--model", configuration["model_id"], "--priority", priority,
            "--min-context", str(configuration["context_length"])]
    if runtime is not None:
        args += ["--backend", runtime["backend"]]
    placeholders = {"<HOST_ID>": "재실행할 기기에서 `demo_flow.py register`로 만든 host_id"}
    job_input = job["input"] or {}
    if dataset is not None:
        args += ["--dataset", dataset["id"]]
    else:
        args += ["--prompt", "<PROMPT>", "--max-tokens", str(job_input.get("max_tokens", 128))]
        placeholders["<PROMPT>"] = "원래 프롬프트는 증적에 포함하지 않으므로 직접 입력"
        if job_input.get("mode") == "chat":
            args.append("--chat")
    args.append("--yes")
    steps = [("POST", "/api/v1/hosts/{host_id}/diagnostics", "새 HW-01 진단으로 현재 기기 관측"),
             ("POST", "/api/v1/recommendations", "같은 workload·priority·dataset으로 추천 생성"),
             ("POST", "/api/v1/installation-plans/generate", "model·runtime pin이 같은 후보로 설치 계획 생성"),
             ("POST", "/api/v1/installation-plans/{plan_id}/consents", "계획 digest에 동의"),
             ("POST", "/api/v1/jobs", "동의한 configuration·dataset으로 작업 생성"),
             ("GET", "/api/v1/jobs/{job_id}/result", "결과·training_metrics·산출물 checksum 확인"),
             ("POST", "/api/v1/jobs/{job_id}/evidence-bundle", "새 증적을 내보내 compare 필드 대조")]
    if configuration["workload"] != "inference":
        steps.insert(6, ("GET", "/api/v1/jobs/{job_id}/artifacts/{artifact_id}", "어댑터 파일을 받아 X-Checksum 검증"))
    compare = ["model.revision", "model.checksum", "runtime.profile_id", "runtime.version", "runtime.checksum",
               "job.backend", "job.backend_version", "job.quantization", "job.context_length", "job.batch_size"]
    if dataset is not None:
        compare += ["dataset.revision", "dataset.checksum", "dataset.manifest_checksum", "training"]
    notes = ["CLI는 추천 후보 중 같은 model·runtime backend의 첫 후보를 고르므로 실행 전 계획의 pin을 compare 필드와 대조하세요.",
             "측정값(학습 시간·손실·tok/s)은 기기 상태에 따라 달라지며 동일성을 보장하지 않습니다."]
    if configuration["workload"] != "inference":
        notes.append("평가는 학습 사실 암기 평가이며 일반 성능 향상을 뜻하지 않습니다. MLX 학습은 seed가 고정되어도 비트 단위 동일한 어댑터를 보장하지 않습니다.")
    return {"cli": {"command": "python tools/demo_flow.py", "args": args, "placeholders": placeholders},
            "api_steps": [{"method": method, "path": path, "purpose": purpose} for method, path, purpose in steps],
            "compare": compare, "notes": notes}


def manifest_for(connection, job, service_version):
    refs = c.execute(connection, """SELECT r.workload,r.priority,r.algorithm_revision,r.catalog_revision,
        r.status AS recommendation_status,c.estimated_memory_bytes,c.confidence,
        m.revision AS model_revision,m.checksum AS model_checksum,m.license_id,m.format AS model_format,
        p.version AS plan_version,p.digest AS plan_digest,s.status AS consent_status,s.expires_at,
        h.schema_version AS report_schema,h.report,
        j.status AS result_status,j.execution_validation,j.training_metrics,
        (SELECT l.runtime FROM leases l WHERE l.job_id=:job ORDER BY l.acquired_at DESC,l.id DESC LIMIT 1) AS runtime,
        (SELECT jsonb_build_object('id',d.dataset_id,'revision',d.revision,'format',d.format,
          'checksum',d.checksum,'license',d.license_id)
          FROM dataset_revisions d JOIN jobs x ON x.id=:job
          WHERE d.dataset_id=x.dataset_id AND d.revision=x.dataset_revision) AS dataset
        FROM recommendations r JOIN candidates c ON c.recommendation_id=r.id AND c.id=:candidate
        JOIN model_revisions m ON m.model_id=c.model_id AND m.revision=c.model_revision
        JOIN installation_plans p ON p.id=:plan AND p.owner_id=r.owner_id
        JOIN consents s ON s.id=:consent AND s.owner_id=p.owner_id AND s.plan_id=p.id
        LEFT JOIN capability_reports h ON h.id=r.report_id
        LEFT JOIN job_results j ON j.job_id=:job
        WHERE r.id=:rec AND r.owner_id=:owner""",
        rec=job["recommendation_id"], candidate=job["candidate_id"], plan=job["plan_id"],
        consent=job["consent_id"], job=job["id"], owner=job["owner_id"]).mappings().one()
    # Runner-chosen artifact ids never leave the server; file names are pattern-checked at upload.
    artifacts = c.execute(connection, """SELECT a.kind,u.file_name,a.checksum,a.size_bytes,u.artifact_id IS NOT NULL AS stored
        FROM artifacts a LEFT JOIN artifact_uploads u ON u.artifact_id=a.id AND u.job_id=a.job_id
        WHERE a.job_id=:id ORDER BY a.id""", id=job["id"]).mappings().all()
    events = c.execute(connection, """SELECT sequence,status,progress,recorded_at FROM job_events
        WHERE job_id=:id ORDER BY sequence""", id=job["id"]).mappings().all()
    evidence = c.execute(connection, """SELECT workload,verdict,checked_at FROM support_evidence
        WHERE model_id=:model AND model_revision=:rev ORDER BY checked_at,id""",
        model=job["configuration"]["model_id"], rev=refs["model_revision"]).mappings().all()
    performance = c.execute(connection, """SELECT redacted_message FROM job_logs
        WHERE job_id=:id AND redacted_message LIKE 'Performance: %' ORDER BY sequence""", id=job["id"]).scalars().all()
    report = refs["report"] or {}
    system = report.get("system") or {}
    configuration = job["configuration"]
    dataset = refs["dataset"]
    if dataset is not None:
        snapshot = job["dataset_manifest"] or {}
        dataset |= {"license": known_license(dataset["license"]),
                    "manifest_checksum": snapshot.get("manifest_checksum")}
    runtime = runtime_view(refs["runtime"])
    manifest = {
        "job": {"id": job["id"], "status": job["status"], "workload": refs["workload"],
                "backend": configuration["backend"], "backend_version": configuration["backend_version"],
                "quantization": configuration["quantization"],
                "context_length": configuration["context_length"], "batch_size": configuration["batch_size"]},
        "service_version": service_version,
        "verify_command": "python -m evidence_bundle bundle.json",
        "observation": {"schema_version": refs["report_schema"],
                        "os": observation_value(system, "os", ("macos", "linux", "windows")),
                        "architecture": observation_value(system, "architecture", ("x86_64", "aarch64", "arm64"))},
        "recommendation": {"status": refs["recommendation_status"], "priority": refs["priority"],
                           "algorithm_revision": refs["algorithm_revision"], "catalog_revision": refs["catalog_revision"]},
        "estimate": {"memory_bytes": refs["estimated_memory_bytes"], "confidence": refs["confidence"]},
        "support_evidence": [dict(row) | {"checked_at": utc(row["checked_at"])} for row in evidence],
        "model": {"id": configuration["model_id"], "revision": refs["model_revision"],
                  "checksum": refs["model_checksum"], "format": refs["model_format"],
                  "license": known_license(refs["license_id"])},
        "runtime": runtime,
        "training": configuration.get("training"),
        "dataset": dataset,
        # Before/after outputs answer the dataset's eval prompts (an owner upload: up to 8 of its own
        # validation questions); no training rows are stored.
        "training_metrics": refs["training_metrics"],
        "performance": performance_view(performance),
        "consent": {"status": refs["consent_status"], "expires_at": utc(refs["expires_at"]),
                    "plan_version": refs["plan_version"], "plan_digest": refs["plan_digest"]},
        "events": [dict(row) | {"recorded_at": utc(row["recorded_at"])} for row in events],
        "execution": {"status": refs["result_status"], "validation": refs["execution_validation"]},
        "artifacts": [dict(row) for row in artifacts],
        "artifacts_absent_reason": None if artifacts else (
            "none_recorded" if refs["result_status"] else "result_pending"),
        "reproduce": reproduce(job, configuration, refs["priority"], runtime, dataset),
    }
    return {"schema_version": SCHEMA_VERSION, "checksum": checksum(manifest), "manifest": manifest}


def verify(bundle):
    return bundle["schema_version"] in VERIFIABLE and bundle["checksum"] == checksum(bundle["manifest"])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m evidence_bundle bundle.json")
    try:
        valid = verify(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    except (OSError, KeyError, ValueError, TypeError):
        valid = False
    if not valid:
        raise SystemExit("Invalid evidence bundle checksum")
    print("Evidence bundle checksum matches")
