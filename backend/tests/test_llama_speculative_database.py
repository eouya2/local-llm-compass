"""llama.cpp (CPU/Metal/CUDA) speculative decoding with a paired GGUF draft — recommendation -> plan ->
consent -> job -> lease on real PostgreSQL with the real REC-08 selector.

The GGUF records are the pinned demo catalog rows (plus a synthetic unpaired target from synthetic_models);
whether a draft may speculate for a target comes from the vendored speculative-pairs table. Nothing is
installed or executed.
"""
import json
import copy

import pytest

from catalog import register
from catalog_seed import load_demo_models
from contract import ROOT, plan_digest
import gpu_reports
from gpu_reports import GIB
import model_manifests
import runtime_profiles
import host_performance
from synthetic_models import unpaired_gguf
import test_database
from test_database import sql
import test_gpu_dispatch_database
from test_gpu_dispatch_database import plan_and_claim, recommend, store_report
import test_job_control_database
from test_job_control_database import fixture
from test_job_dispatch_database import call
from test_job_dispatch_database import entry
from test_host_performance_database import line

pytestmark = pytest.mark.database
db = test_database.db
backend = test_job_control_database.backend
api = test_gpu_dispatch_database.api
fixture_figures = test_gpu_dispatch_database.fixture_figures
REC = ROOT.parent / "recommendation"
SOURCE = "https://example.com/test-only/llama-speculative-evidence"
DRAFT = {"draft_model_id": "qwen3-0-6b", "num_draft_tokens": 4}
MODELS = {record["model_id"]: record for record in load_demo_models()}
HOSTS = {  # backend -> (report, REC-06 platform)
    "cuda": (lambda: gpu_reports.nvidia_dgpu("590.48.01"), "nvidia-linux"),
    "metal": (gpu_reports.apple, "apple-metal"),
    "cpu": (gpu_reports.apple, "cpu-apple"),
}


def write_options(api, report, options):
    """options: (catalog record, platform_id, runtime backend, speculative or None)."""
    from rec06_contract import load_catalog

    catalog = load_catalog(REC / "contracts/rec06/catalog.json")
    runtimes = {entry["runtime"]["backend"]: entry["runtime"] for entry in runtime_profiles.select_runtimes(report)}
    values = []
    for record, platform_id, runtime_backend, speculative in options:
        row = next(r for r in catalog.rows if r.platform_id == platform_id and r.workload == "inference"
                   and r.backend == "llama.cpp")
        values.append({"model_id": record["model_id"], "model_revision": record["revision"],
                       "model_checksum": record["checksum"],
                       "runtime_checksum": runtimes[runtime_backend]["checksum"], "platform_id": platform_id,
                       "backend": runtime_backend, "context_tokens": 2048, "max_context_tokens": 4096,
                       "batch_size": 512, "memory_bytes": 3 * GIB, "memory_confidence": "low",
                       "memory_reference": SOURCE, "support_reference": SOURCE, "collected": "2020-01-01",
                       "expires": "2099-12-31", "platform_conditions": {c: [SOURCE] for c in row.conditions}}
                      | ({"speculative": speculative} if speculative else {}))
    api.inputs.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": GIB,
                                      "options": values}), encoding="utf-8")


def speculative_host(api, runtime_backend, target):
    """`target` is a demo model_id or a (synthetic) catalog record."""
    item = fixture(api)
    with api.engine.begin() as connection:
        target = register(connection, "models", target if isinstance(target, dict) else MODELS[target])
        draft = register(connection, "models", MODELS["qwen3-0-6b"])
    make_report, platform = HOSTS[runtime_backend]
    report = make_report()
    store_report(api, item, report)
    write_options(api, report, [(target, platform, runtime_backend, DRAFT)])
    return item, target, draft, recommend(api, item, report)


@pytest.mark.parametrize("runtime_backend", ["cuda", "metal", "cpu"])
def test_paired_gguf_draft_is_planned_and_leased(api, runtime_backend):
    item, target, draft, recommendation = speculative_host(api, runtime_backend, "qwen3-8b")
    candidate, = recommendation["candidates"]
    assert candidate["runtime"]["backend"] == runtime_backend and candidate["speculative"] == DRAFT
    plan, lease = plan_and_claim(api, item, recommendation, candidate)
    package, model, draft_change = plan["changes"]
    assert package["kind"] == "package" and model["model"]["model_id"] == "qwen3-8b" and "speculative" not in model
    assert (draft_change["kind"], draft_change["name"], draft_change["version"], draft_change["download_bytes"]) == (
        "model", draft["model_id"], draft["revision"], draft["size_bytes"])
    expected = model_manifests.speculative_lease(target, draft, 4)
    assert draft_change["speculative"] == expected == lease["speculative"]
    assert lease["speculative"]["draft_model"] == {key: draft[key] for key in model_manifests.LEASE_FIELDS} | (
        {} if draft.get("generation_defaults") is None else {"generation_defaults": draft["generation_defaults"]})
    assert "files" not in lease["speculative"]["draft_model"] and lease["model"]["format"] == "gguf"
    assert lease["runtime"]["backend"] == runtime_backend and lease["job"]["configuration"]["backend"] == "llama.cpp"
    renewed = call(api, "POST", f"/jobs/{lease['job']['job_id']}/lease", {"lease_id": lease["lease_id"]},
                   token=item.runner)
    assert renewed.status_code == 200 and renewed.json()["speculative"] == lease["speculative"]
    # Consent covers the draft: the digest changes with it.
    digest_input = {key: value for key, value in plan.items() if key not in ("digest", "plan_id", "expires_at")}
    digest_input["changes"][2]["speculative"]["num_draft_tokens"] = 2
    assert plan_digest(digest_input) != plan["digest"]
    job_id = lease["job"]["job_id"]
    lease_ref = {"lease_id": lease["lease_id"]}
    assert call(api, "POST", f"/jobs/{job_id}/events", lease_ref | {
        "sequence": 1, "status": "running", "progress": 0, "message": None}, token=item.runner).status_code == 200
    message = line(runtime_backend).replace("speculative=none", "speculative=draft:qwen3-0-6b/4")
    assert call(api, "POST", f"/jobs/{job_id}/logs", lease_ref | {
        "entries": [entry(1, message=message)]}, token=item.runner).status_code == 202
    assert call(api, "POST", f"/jobs/{job_id}/result", lease_ref | {
        "job_id": job_id, "sequence": 2, "status": "succeeded", "execution_validation": "PASSED",
        "failure_code": None, "artifacts": []}, token=item.runner).status_code == 200
    measured = call(api, "GET", f"/recommendations/{recommendation['recommendation_id']}").json()
    assert measured["candidates"][0]["observed_performance"]["job_id"] == job_id
    if runtime_backend != "cpu":
        other = copy.deepcopy(measured)
        other["candidates"][0]["runtime"]["device_id"] = "gpu-other"
        with api.engine.connect() as connection:
            assert host_performance.annotate(connection, "alice", item.host, other)["candidates"][0][
                "observed_performance"] is None
            other["candidates"][0]["runtime"].pop("device_id")
            assert host_performance.annotate(connection, "alice", item.host, other)["candidates"][0][
                "observed_performance"] is None
        # IDs are report-local: a fresh report reusing gpu-0 is not physical device identity evidence.
        report = HOSTS[runtime_backend][0]()
        diagnostic = call(api, "POST", f"/hosts/{item.host}/diagnostics", {}).json()["diagnostic_id"]
        assert call(api, "POST", f"/hosts/{item.host}/capabilities?response=receipt", {
            "diagnostic_id": diagnostic, "report": report}, token=item.runner).status_code == 201
        fresh = recommend(api, item, report)
        assert fresh["candidates"][0]["observed_performance"] is None
        # Historical reads still use their exact original report/target.
        assert call(api, "GET", f"/recommendations/{recommendation['recommendation_id']}").json()[
            "candidates"][0]["observed_performance"]["job_id"] == job_id


def test_unpaired_gguf_draft_is_dropped_with_a_trace_reason(api):
    item, target, _, recommendation = speculative_host(api, "metal", unpaired_gguf())
    candidate, = recommendation["candidates"]
    assert candidate["configuration"]["model_id"] == target["model_id"] and "speculative" not in candidate
    with api.engine.connect() as connection:
        saved = sql(connection, "SELECT decision_snapshot FROM recommendations WHERE id=:id",
                    id=recommendation["recommendation_id"]).scalar_one()
    traced, = [t for t in saved["engine_decision"]["rec08"]["targets"] if t["backend"] == "metal"]
    assert traced["speculative"] == {}
    assert traced["speculative_dropped"] == [{"candidate_id": candidate["candidate_id"], "model_id": "unpaired-gguf",
                                              "draft_model_id": "qwen3-0-6b", "reason": "draft_not_paired"}]
    plan, lease = plan_and_claim(api, item, recommendation, candidate)
    assert len(plan["changes"]) == 2 and "speculative" not in lease


def test_pair_removed_after_recommending_stops_the_plan(api, monkeypatch):
    item, _, _, recommendation = speculative_host(api, "cpu", "qwen3-4b")
    candidate, = recommendation["candidates"]
    assert candidate["speculative"] == DRAFT
    monkeypatch.setattr(model_manifests, "PAIRS", {})
    refused = call(api, "POST", "/installation-plans/generate", {
        "host_id": item.host, "recommendation_id": recommendation["recommendation_id"],
        "candidate_id": candidate["candidate_id"]})
    assert refused.status_code == 409
