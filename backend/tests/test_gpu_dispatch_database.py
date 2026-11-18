"""GPU-first recommendation -> plan -> consent -> job -> lease on real PostgreSQL with the real selector.

Hardware observations, evidence and runner calls are test inputs; nothing is installed or executed.
"""
import json

import pytest

from contract import ROOT, plan_digest
import gpu_reports
from gpu_reports import GIB
import runtime_profiles
import test_database
from test_database import DIGEST, REV, sql
from test_job_control_database import backend, fixture  # noqa: F401  (pytest fixture)
from test_job_dispatch_database import call, claim, job_create, policy
from test_recommendations_api_database import fixture_figures  # noqa: F401 (pytest fixture)

pytestmark = pytest.mark.database
db = test_database.db
REC = ROOT.parent / "recommendation"
SOURCE = "https://example.com/test-only/gpu-evidence"


@pytest.fixture
def api(backend, monkeypatch, tmp_path):  # noqa: F811
    if not (REC / "rec08_selector.py").is_file():
        pytest.skip("REC-08 sources are outside the backend-only build context")
    monkeypatch.syspath_prepend(str(REC))
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", policy())
    monkeypatch.setenv("REC08_CPU_INPUTS", str(tmp_path / "inputs.json"))
    backend.inputs = tmp_path / "inputs.json"
    return backend


def store_report(api, item, report):
    diagnostic = call(api, "POST", f"/hosts/{item.host}/diagnostics", {}).json()["diagnostic_id"]
    stored = call(api, "POST", f"/hosts/{item.host}/capabilities?response=receipt",
                  {"diagnostic_id": diagnostic, "report": report}, token=item.runner)
    assert stored.status_code == 201, stored.text
    # The fixture's queued job belongs to an older report; stop it so claims see only new work.
    assert call(api, "POST", f"/jobs/{item.job}/cancel", {}).status_code == 202


def write_options(api, item, report, platforms):
    """One evidence option per (REC-06 platform, backend) for the fixture model."""
    from rec06_contract import load_catalog

    catalog = load_catalog(REC / "contracts/rec06/catalog.json")
    runtimes = {entry["runtime"]["backend"]: entry["runtime"] for entry in runtime_profiles.select_runtimes(report)}
    options = []
    for platform_id, runtime_backend in platforms:
        row = next(r for r in catalog.rows if r.platform_id == platform_id and r.workload == "inference"
                   and r.backend == "llama.cpp")
        options.append({"model_id": item.model, "model_revision": REV, "model_checksum": DIGEST,
                        "runtime_checksum": runtimes[runtime_backend]["checksum"], "platform_id": platform_id,
                        "backend": runtime_backend, "context_tokens": 2048, "max_context_tokens": 4096, "batch_size": 512,
                        "memory_bytes": 3 * GIB, "memory_confidence": "low", "memory_reference": SOURCE,
                        "support_reference": SOURCE, "collected": "2020-01-01", "expires": "2099-12-31",
                        "platform_conditions": {c: [SOURCE] for c in row.conditions}})
    api.inputs.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": GIB,
                                      "options": options}), encoding="utf-8")


def recommend(api, item, report):
    value = {"host_id": item.host, "report_id": report["report_id"], "workload": "inference",
             "priority": "memory", "min_context_tokens": 1024, "purpose": "docs", "live_search": False}
    created = call(api, "POST", "/recommendations", value)
    assert created.status_code == 201, created.text
    recommendation = created.json()
    assert recommendation["status"] == "ready", recommendation
    assert call(api, "GET", f"/recommendations/{recommendation['recommendation_id']}").json() == recommendation
    return recommendation


def plan_and_claim(api, item, recommendation, candidate):
    selection = {"host_id": item.host, "recommendation_id": recommendation["recommendation_id"],
                 "candidate_id": candidate["candidate_id"]}
    plan = call(api, "POST", "/installation-plans/generate", selection)
    assert plan.status_code == 201, plan.text
    plan = plan.json()
    digest_input = {key: value for key, value in plan.items() if key not in ("digest", "plan_id", "expires_at")}
    assert plan_digest(digest_input) == plan["digest"]
    consent = call(api, "POST", f"/installation-plans/{plan['plan_id']}/consents",
                   {"plan_version": plan["version"], "plan_digest": plan["digest"]})
    assert consent.status_code == 201, consent.text
    job = call(api, "POST", "/jobs", job_create(item, plan_id=plan["plan_id"],
               consent_id=consent.json()["consent_id"], recommendation_id=recommendation["recommendation_id"],
               candidate_id=candidate["candidate_id"], configuration=plan["configuration"]))
    assert job.status_code == 202, job.text
    lease = claim(api, item.runner).json()
    assert lease["job"]["job_id"] == job.json()["job_id"]
    assert lease["runtime"] == plan["changes"][0]["runtime"]
    return plan, lease


def test_nvidia_host_leases_the_cuda_runtime_with_its_cuda_libraries(api):
    item = fixture(api)
    report = gpu_reports.nvidia_dgpu("590.48.01")
    store_report(api, item, report)
    write_options(api, item, report, [("cpu-linux", "cpu"), ("nvidia-linux", "cuda")])
    recommendation = recommend(api, item, report)
    gpu, cpu = recommendation["candidates"]
    assert gpu["runtime"] == {"profile_id": "llama-cpp-b12110-cuda13-linux-x86-64", "backend": "cuda",
                              "device_id": "gpu-0"}
    assert cpu["runtime"] == {"profile_id": "llama-cpp-b12110-cpu-linux-x86-64", "backend": "cpu",
                              "device_id": "cpu"}
    assert gpu["configuration"] == cpu["configuration"] and gpu["candidate_id"] != cpu["candidate_id"]
    with api.engine.connect() as connection:
        saved = sql(connection, "SELECT decision_snapshot FROM recommendations WHERE id=:id",
                    id=recommendation["recommendation_id"]).scalar_one()
    traced = saved["engine_decision"]["rec08"]["targets"]
    assert [(t["backend"], t["status"]) for t in traced] == [("cuda", "selected"), ("cpu", "selected")]
    assert traced[0]["trace"]["budget_bytes"] == 21 * GIB

    plan, lease = plan_and_claim(api, item, recommendation, gpu)
    expected = next(entry["runtime"] for entry in runtime_profiles.select_runtimes(report)
                    if entry["runtime"]["backend"] == "cuda")
    assert plan["changes"][0]["runtime"] == expected
    # The consented size is the whole closure: main archive plus the CUDA runtime archives.
    extras = expected["extra_artifacts"]
    assert plan["changes"][0]["download_bytes"] == expected["download_bytes"] + sum(
        extra["download_bytes"] for extra in extras) > expected["download_bytes"]
    assert plan["changes"][0]["installed_bytes"] == expected["installed_bytes"] + sum(
        extra["installed_bytes"] for extra in extras)
    assert plan["changes"][0]["description"] == runtime_profiles.DESCRIPTIONS[expected["profile_id"]]
    assert lease["runtime"]["accelerator"]["device"] == "CUDA0"
    assert lease["runtime"]["extra_artifacts"] and all(
        extra["role"] == "cuda_runtime" for extra in lease["runtime"]["extra_artifacts"])
    # The digest covers the GPU runtime binding, including its extra archives.
    digest_input = {key: value for key, value in plan.items() if key not in ("digest", "plan_id", "expires_at")}
    digest_input["changes"][0]["runtime"]["extra_artifacts"] = []
    assert plan_digest(digest_input) != plan["digest"]


def test_choosing_the_cpu_candidate_on_a_gpu_host_leases_the_cpu_runtime(api):
    item = fixture(api)
    report = gpu_reports.nvidia_dgpu("575.57.08")
    store_report(api, item, report)
    write_options(api, item, report, [("cpu-linux", "cpu"), ("nvidia-linux", "cuda")])
    recommendation = recommend(api, item, report)
    gpu, cpu = recommendation["candidates"]
    assert gpu["runtime"]["profile_id"] == "llama-cpp-b12110-cuda12-linux-x86-64"
    _, lease = plan_and_claim(api, item, recommendation, cpu)
    assert lease["runtime"]["backend"] == "cpu" and lease["runtime"]["accelerator"] is None
    assert lease["runtime"]["extra_artifacts"] == []


def test_apple_host_leases_the_metal_runtime(api):
    item = fixture(api)
    report = gpu_reports.apple()
    store_report(api, item, report)
    write_options(api, item, report, [("cpu-apple", "cpu"), ("apple-metal", "metal")])
    recommendation = recommend(api, item, report)
    assert [c["runtime"]["backend"] for c in recommendation["candidates"]] == ["metal", "cpu"]
    _, lease = plan_and_claim(api, item, recommendation, recommendation["candidates"][0])
    assert lease["runtime"]["profile_id"] == "llama-cpp-b12110-metal-macos-aarch64"
    assert lease["runtime"]["accelerator"]["device"] == "MTL0" and lease["runtime"]["extra_artifacts"] == []


def test_gb10_and_wsl_and_amd_wsl_recommendations(api):
    for report, platforms, expected in [
        (gpu_reports.gb10(), [("cpu-linux-aarch64", "cpu"), ("nvidia-spark", "cuda")],
         ["llama-cpp-b12110-cuda13-linux-aarch64", "llama-cpp-b12110-cpu-linux-aarch64"]),
        (gpu_reports.nvidia_dgpu("591.44", context="wsl"), [("cpu-wsl", "cpu"), ("nvidia-wsl", "cuda")],
         ["llama-cpp-b12110-cuda13-linux-x86-64", "llama-cpp-b12110-cpu-linux-x86-64"]),
        (gpu_reports.amd_igpu_wsl(), [("cpu-wsl", "cpu")], ["llama-cpp-b12110-cpu-linux-x86-64"]),
    ]:
        item = fixture(api)
        store_report(api, item, report)
        write_options(api, item, report, platforms)
        recommendation = recommend(api, item, report)
        assert [c["runtime"]["profile_id"] for c in recommendation["candidates"]] == expected


def test_plan_refuses_a_candidate_without_a_stored_runtime(api):
    item = fixture(api)
    with api.engine.begin() as connection:
        sql(connection, "ALTER TABLE recommendations DISABLE TRIGGER history_immutable")
        sql(connection, "UPDATE recommendations SET decision_snapshot='{}' WHERE id=:id", id=item.recommendation)
        sql(connection, "ALTER TABLE recommendations ENABLE TRIGGER history_immutable")
    refused = call(api, "POST", "/installation-plans/generate", {
        "host_id": item.host, "recommendation_id": item.recommendation, "candidate_id": "candidate1"})
    assert refused.status_code == 409
    created = call(api, "POST", "/jobs", job_create(item))
    assert created.status_code == 409
    assert [d["code"] for d in created.json()["details"]] == ["RUNTIME_PROFILE_UNAVAILABLE"]
