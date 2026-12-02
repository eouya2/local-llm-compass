"""Real selector, plan, consent and lease on local PostgreSQL; no GPU or weight downloads."""
import json

import pytest

import cuda_training_fixtures as cuda
import datasets
import gpu_reports
import models
from catalog_seed import provision_demo_models
from contract import ROOT
from test_datasets import pinned  # noqa: F401
from test_gpu_dispatch_database import api, store_report  # noqa: F401
from test_job_control_database import backend, db, fixture  # noqa: F401
from test_job_dispatch_database import call, claim, job_create

pytestmark = pytest.mark.database


@pytest.mark.parametrize(("platform", "workload", "target", "precision"), [
    ("mac", "lora", "qwen3-8b-mlx-8bit", "8bit"), ("mac", "qlora", "qwen3-14b-mlx", "4bit"),
    ("spark", "lora", "qwen3-8b-cuda-training", "bf16"), ("spark", "qlora", "qwen3-8b-cuda-training", "nf4"),
])
def test_fitted_candidate_can_be_selected_consented_and_leased(api, pinned, platform, workload, target, precision):  # noqa: F811
    item = fixture(api)
    report = gpu_reports.apple() if platform == "mac" else gpu_reports.gb10()
    store_report(api, item, report)
    with api.engine.begin() as conn:
        provision_demo_models(conn)
        dataset, = datasets.provision_datasets(conn)
    dataset.pop("active")
    if platform == "mac":
        options = json.loads((ROOT.parent / "config/rec08-cpu-inputs.demo.json").read_bytes())["options"]
        options = [o for o in options if o.get("backend") == "mlx" and (o.get("training") or {}).get("workload") == workload]
        for o in options:
            o["training"]["dataset_revision"] = dataset["revision"]
            o["collected"], o["expires"] = "2020-01-01", "2099-01-01"
    else:
        options = [cuda.option(report, dataset, workload)]
    api.inputs.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": 2**30, "options": options}))
    request = {"host_id": item.host, "report_id": report["report_id"], "workload": workload,
               "priority": "memory", "min_context_tokens": 256, "dataset": dataset}
    rec = call(api, "POST", "/recommendations", request)
    assert rec.status_code == 201, rec.text
    choices = rec.json()["candidates"]
    measured = next(c for c in choices if c["configuration"]["model_id"] == options[0]["model_id"])
    assert measured["evidence"]["memory_basis"] == "measured" and measured["estimated_memory_bytes"] == options[0]["memory_bytes"]
    fitted, = [c for c in choices if c["configuration"]["model_id"] == target]
    assert fitted["evidence"] == {"memory": "estimated", "memory_basis": "fitted", "speed": None, "quality": None}
    assert fitted["confidence"] == "low" and fitted["execution_validation"] == "NOT_TESTED"
    assert fitted["estimated_memory_bytes"] > measured["estimated_memory_bytes"]
    config = fitted["configuration"]
    assert config["quantization"] == precision and config["training"]["dataset_revision"] == dataset["revision"]
    plan = call(api, "POST", "/installation-plans/generate", {"host_id": item.host,
                "recommendation_id": rec.json()["recommendation_id"], "candidate_id": fitted["candidate_id"]})
    assert plan.status_code == 201, plan.text
    plan = plan.json()
    consent = call(api, "POST", f"/installation-plans/{plan['plan_id']}/consents",
                   {"plan_version": plan["version"], "plan_digest": plan["digest"]})
    assert consent.status_code == 201, consent.text
    job = call(api, "POST", "/jobs", job_create(item, plan_id=plan["plan_id"], consent_id=consent.json()["consent_id"],
               recommendation_id=rec.json()["recommendation_id"], candidate_id=fitted["candidate_id"], configuration=config,
               dataset=dataset, input=None))
    assert job.status_code == 202, job.text
    lease = claim(api, item.runner)
    assert lease.status_code == 200, lease.text
    granted = models.Lease.model_validate(lease.json())
    assert granted.job.job_id == job.json()["job_id"] and granted.model.model_id == target
    assert granted.model.revision == config["model_revision"] and granted.model.files
    assert granted.job.configuration.quantization == precision and granted.dataset_manifest is not None
