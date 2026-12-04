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


def tuned_plan(api, item, recommendation, candidate, mode, **extra):
    return call(api, "POST", "/installation-plans/generate", {
        "host_id": item.host, "recommendation_id": recommendation["recommendation_id"],
        "candidate_id": candidate["candidate_id"], "speculative": mode} | extra)


def run_plan(api, item, recommendation, candidate, plan, message):
    """Consent, claim and finish one job of `plan` with the given Performance line; returns (lease, job_id)."""
    consent = call(api, "POST", f"/installation-plans/{plan['plan_id']}/consents",
                   {"plan_version": plan["version"], "plan_digest": plan["digest"]})
    job = call(api, "POST", "/jobs", test_gpu_dispatch_database.job_create(
        item, plan_id=plan["plan_id"], consent_id=consent.json()["consent_id"],
        recommendation_id=recommendation["recommendation_id"], candidate_id=candidate["candidate_id"],
        configuration=plan["configuration"]))
    assert job.status_code == 202, job.text
    lease = test_gpu_dispatch_database.claim(api, item.runner).json()
    job_id = lease["job"]["job_id"]
    assert job_id == job.json()["job_id"]
    reference = {"lease_id": lease["lease_id"]}
    assert call(api, "POST", f"/jobs/{job_id}/events", reference | {
        "sequence": 1, "status": "running", "progress": 0, "message": None}, token=item.runner).status_code == 200
    assert call(api, "POST", f"/jobs/{job_id}/logs", reference | {
        "entries": [entry(1, message=message)]}, token=item.runner).status_code == 202
    assert call(api, "POST", f"/jobs/{job_id}/result", reference | {
        "job_id": job_id, "sequence": 2, "status": "succeeded", "execution_validation": "PASSED",
        "failure_code": None, "artifacts": []}, token=item.runner).status_code == 200
    return lease, job_id


def test_a_granted_draft_can_be_planned_off_without_becoming_the_candidates_measurement(api):
    item, _, _, recommendation = speculative_host(api, "metal", "qwen3-8b")
    candidate, = recommendation["candidates"]
    plain = tuned_plan(api, item, recommendation, candidate, "off")
    assert plain.status_code == 201, plain.text
    plain = plain.json()
    assert [change["kind"] for change in plain["changes"]] == ["package", "model"]
    lease, job_id = run_plan(api, item, recommendation, candidate, plain, line("metal"))
    assert "speculative" not in lease
    # The candidate is the draft configuration: a draft-less run is a different measurement.
    read = call(api, "GET", f"/recommendations/{recommendation['recommendation_id']}").json()
    assert read["candidates"][0]["observed_performance"] is None
    # probe keeps an existing grant; default still plans the draft.
    for mode in ("probe", "default"):
        granted = tuned_plan(api, item, recommendation, candidate, mode).json()
        assert granted["changes"][2]["speculative"]["num_draft_tokens"] == 4 and granted["version"] > plain["version"]


def probe_host(api, target_memory, draft_memory, target="qwen3-8b"):
    """A Metal host whose evidence lists the target and qwen3-0-6b without any draft pairing."""
    item = fixture(api)
    with api.engine.begin() as connection:
        target = register(connection, "models", target if isinstance(target, dict) else MODELS[target])
        draft = register(connection, "models", MODELS["qwen3-0-6b"])
    report = gpu_reports.apple()
    store_report(api, item, report)
    write_options(api, report, [(target, "apple-metal", "metal", None), (draft, "apple-metal", "metal", None)])
    inputs = json.loads(api.inputs.read_text(encoding="utf-8"))
    inputs["options"][0]["memory_bytes"], inputs["options"][1]["memory_bytes"] = target_memory, draft_memory
    api.inputs.write_text(json.dumps(inputs), encoding="utf-8")
    recommendation = recommend(api, item, report)
    chosen, = [c for c in recommendation["candidates"] if c["configuration"]["model_id"] == target["model_id"]]
    assert all("speculative" not in c for c in recommendation["candidates"])
    return item, target, draft, recommendation, chosen


def test_probe_grants_the_smallest_paired_draft_within_the_memory_budget(api):
    item, target, draft, recommendation, candidate = probe_host(api, 6 * GIB, 2 * GIB)
    plan = tuned_plan(api, item, recommendation, candidate, "probe")
    assert plan.status_code == 201, plan.text
    plan = plan.json()
    expected = model_manifests.speculative_lease(target, draft, 4)
    assert plan["changes"][2]["speculative"] == expected
    lease, job_id = run_plan(api, item, recommendation, candidate, plan,
                             line("metal").replace("speculative=none", "speculative=draft:qwen3-0-6b/4"))
    assert lease["speculative"] == expected
    # The candidate itself has no draft, so the probe run is not its measurement either.
    read = call(api, "GET", f"/recommendations/{recommendation['recommendation_id']}").json()
    assert all(c["observed_performance"] is None for c in read["candidates"])
    # The draft model is never offered a draft of its own.
    smallest, = [c for c in recommendation["candidates"] if c["configuration"]["model_id"] == draft["model_id"]]
    refused = tuned_plan(api, item, recommendation, smallest, "probe")
    assert refused.status_code == 409 and "No draft model pairs" in refused.text


def test_probe_refuses_a_draft_that_exceeds_the_budget_or_has_no_pair(api):
    report = gpu_reports.apple()
    pool, = [p for p in report["memory"]["pools"] if p["id"] in report["gpu_inventory"]["devices"][0]["memory_pool_ids"]]
    budget = pool["available_bytes"]["value"] - GIB
    item, _, _, recommendation, candidate = probe_host(api, budget - GIB, 2 * GIB)
    refused = tuned_plan(api, item, recommendation, candidate, "probe")
    assert refused.status_code == 409 and "memory budget" in refused.text
    assert tuned_plan(api, item, recommendation, candidate, "default").status_code == 201


def test_probe_needs_a_pair_table_entry(api):
    item, _, _, recommendation, candidate = probe_host(api, 6 * GIB, 2 * GIB, target=unpaired_gguf())
    refused = tuned_plan(api, item, recommendation, candidate, "probe")
    assert refused.status_code == 409 and "No draft model pairs" in refused.text


def test_draft_tokens_override_the_granted_count_through_job_and_claim(api):
    item, target, draft, recommendation = speculative_host(api, "metal", "qwen3-8b")
    candidate, = recommendation["candidates"]
    plan = tuned_plan(api, item, recommendation, candidate, "default", draft_tokens=2)
    assert plan.status_code == 201, plan.text
    plan = plan.json()
    draft_change = plan["changes"][2]
    assert draft_change["speculative"] == model_manifests.speculative_lease(target, draft, 2)
    assert "토큰 2개씩" in draft_change["description"]
    lease, _ = run_plan(api, item, recommendation, candidate, plan,
                        line("metal").replace("speculative=none", "speculative=draft:qwen3-0-6b/2"))
    assert lease["speculative"]["num_draft_tokens"] == 2 and lease["speculative"] == draft_change["speculative"]
    refused = tuned_plan(api, item, recommendation, candidate, "off", draft_tokens=2)
    assert refused.status_code == 409 and "Draft token count needs a draft model" in refused.text
    for count in (0, 9):
        assert tuned_plan(api, item, recommendation, candidate, "default", draft_tokens=count).status_code == 400


def test_draft_tokens_override_the_probe_default(api):
    item, target, draft, recommendation, candidate = probe_host(api, 6 * GIB, 2 * GIB)
    plan = tuned_plan(api, item, recommendation, candidate, "probe", draft_tokens=6)
    assert plan.status_code == 201, plan.text
    draft_change = plan.json()["changes"][2]
    assert draft_change["speculative"] == model_manifests.speculative_lease(target, draft, 6)
    assert "토큰 6개씩" in draft_change["description"]
    refused = tuned_plan(api, item, recommendation, candidate, "default", draft_tokens=6)
    assert refused.status_code == 409 and "Draft token count needs a draft model" in refused.text
