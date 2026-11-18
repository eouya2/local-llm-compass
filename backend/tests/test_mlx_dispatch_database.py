"""Apple Silicon: MLX first, then llama.cpp Metal, then CPU — recommendation -> plan -> consent -> job ->
lease on real PostgreSQL with the real REC-08 selector.

Hardware observations and evidence options are test inputs; the MLX catalog record and its file list are
the pinned demo record and vendored mlx-model-manifests entry (the tokenizer-mismatch target is a synthetic
record from synthetic_models). Nothing is installed or executed.
"""
from copy import deepcopy
import json

import pytest
from starlette.exceptions import HTTPException

from catalog import register
from catalog_seed import load_demo_models
from contract import ROOT, plan_digest
import gpu_reports
from gpu_reports import GIB
import job_control
import model_manifests
import runtime_profiles
from synthetic_models import foreign_tokenizer_mlx
import test_database
from test_database import DIGEST, REV, sql
import test_gpu_dispatch_database
from test_gpu_dispatch_database import plan_and_claim, recommend, store_report
import test_job_control_database
from test_job_control_database import fixture
from test_job_dispatch_database import call, claim, job_create

pytestmark = pytest.mark.database
# Shared pytest fixtures (disposable schema, backend client, selector inputs).
db = test_database.db
backend = test_job_control_database.backend
api = test_gpu_dispatch_database.api
fixture_figures = test_gpu_dispatch_database.fixture_figures
REC = ROOT.parent / "recommendation"
SOURCE = "https://example.com/test-only/mlx-evidence"
MLX_PROFILE = "mlx-lm-0-32-2-macos-aarch64"
METAL_PROFILE = "llama-cpp-b12110-metal-macos-aarch64"
CPU_PROFILE = "llama-cpp-b12110-cpu-macos-aarch64"
ROWS = {"mlx": "apple-metal-inference", "metal": "apple-metal-llamacpp-inference", "cpu": "cpu-apple-inference"}
PLATFORMS = {"mlx": "apple-metal", "metal": "apple-metal", "cpu": "cpu-apple"}


def mlx_record():
    return next(record for record in load_demo_models() if record["format"] == "mlx")


def register_mlx(api, record=None):
    with api.engine.begin() as connection:
        return register(connection, "models", record or mlx_record())


def write_options(api, report, options):
    """options: (model_id, revision, checksum, runtime backend[, speculative]) evidence for an Apple host."""
    from rec06_contract import load_catalog

    catalog = load_catalog(REC / "contracts/rec06/catalog.json")
    runtimes = {entry["runtime"]["backend"]: entry["runtime"] for entry in runtime_profiles.select_runtimes(report)}
    values = []
    for model_id, revision, checksum, backend, *speculative in options:
        row = next(r for r in catalog.rows if r.id == ROWS[backend])
        values.append({"model_id": model_id, "model_revision": revision, "model_checksum": checksum,
                       "runtime_checksum": runtimes[backend]["checksum"], "platform_id": PLATFORMS[backend],
                       "backend": backend, "context_tokens": 2048, "max_context_tokens": 4096, "batch_size": 512,
                       "memory_bytes": 3 * GIB, "memory_confidence": "low", "memory_reference": SOURCE,
                       "support_reference": SOURCE, "collected": "2020-01-01", "expires": "2099-12-31",
                       "platform_conditions": {c: [SOURCE] for c in row.conditions}}
                      | ({"speculative": speculative[0]} if speculative else {}))
    api.inputs.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": GIB,
                                      "options": values}), encoding="utf-8")


def apple_with_all_three(api):
    item = fixture(api)
    record = register_mlx(api)
    report = gpu_reports.apple()
    store_report(api, item, report)
    write_options(api, report, [(record["model_id"], record["revision"], record["checksum"], "mlx"),
                                (item.model, REV, DIGEST, "metal"), (item.model, REV, DIGEST, "cpu")])
    return item, record, report, recommend(api, item, report)


def test_apple_host_recommends_mlx_then_metal_then_cpu(api):
    _, record, _, recommendation = apple_with_all_three(api)
    candidates = recommendation["candidates"]
    assert [(c["runtime"]["profile_id"], c["runtime"]["backend"], c["runtime"]["device_id"]) for c in candidates] == [
        (MLX_PROFILE, "mlx", "gpu-0"), (METAL_PROFILE, "metal", "gpu-0"), (CPU_PROFILE, "cpu", "cpu")]
    mlx, metal, cpu = (c["configuration"] for c in candidates)
    assert (mlx["backend"], mlx["backend_version"], mlx["model_id"], mlx["quantization"]) == (
        "mlx", "0.32.2", record["model_id"], record["quantization"])
    assert metal["backend"] == cpu["backend"] == "llama.cpp" and metal["model_id"] == cpu["model_id"]
    with api.engine.connect() as connection:
        saved = sql(connection, "SELECT decision_snapshot FROM recommendations WHERE id=:id",
                    id=recommendation["recommendation_id"]).scalar_one()
    traced = saved["engine_decision"]["rec08"]["targets"]
    assert [(t["runtime_id"], t["status"]) for t in traced] == [
        (MLX_PROFILE, "selected"), (METAL_PROFILE, "selected"), (CPU_PROFILE, "selected")]
    assert traced[0]["catalog"]["target"]["runtime_backend"] == "metal"
    assert [c["runner"] for c in traced[0]["catalog"]["candidates"]] == ["mlx-native"]


def test_mlx_candidate_leases_the_wheel_runtime_and_the_manifest_files(api):
    item, record, report, recommendation = apple_with_all_three(api)
    plan, lease = plan_and_claim(api, item, recommendation, recommendation["candidates"][0])
    expected = next(entry["runtime"] for entry in runtime_profiles.select_runtimes(report)
                    if entry["runtime"]["backend"] == "mlx")
    package, model = plan["changes"]
    assert package["kind"] == "package" and package["name"] == "mlx-lm" and package["runtime"] == expected
    assert package["description"] == runtime_profiles.DESCRIPTIONS[MLX_PROFILE]
    # Plan totals cover the CPython archive and every wheel, not just the main archive.
    closure = [expected, *expected["extra_artifacts"]]
    assert package["download_bytes"] == sum(item["download_bytes"] for item in closure) > expected["download_bytes"]
    assert package["installed_bytes"] == sum(item["installed_bytes"] for item in closure)
    assert model["installed_bytes"] is None
    assert lease["runtime"] == expected and lease["runtime"]["accelerator"]["device"] == "gpu"
    wheels = lease["runtime"]["extra_artifacts"]
    assert wheels and all(w["role"] == "python_wheel" and w["format"] == "wheel" for w in wheels)
    manifest = model_manifests.MANIFESTS[(record["model_id"], record["revision"])]
    assert model["kind"] == "model" and model["model"] == lease["model"]
    assert lease["model"] == {"model_id": record["model_id"], "revision": record["revision"],
                              "source": record["source"], "checksum": record["checksum"],
                              "size_bytes": record["size_bytes"], "format": "mlx", "license": record["license"],
                              "gated": False, "files": manifest["files"],
                              **({} if record.get("generation_defaults") is None
                                 else {"generation_defaults": record["generation_defaults"]})}
    assert model_manifests.digest(manifest | {"files": lease["model"]["files"]}) == lease["model"]["checksum"]
    assert lease["job"]["configuration"]["backend"] == "mlx"
    # The plan digest covers the wheel closure and every model file.
    digest_input = deepcopy({key: value for key, value in plan.items() if key not in ("digest", "plan_id", "expires_at")})
    digest_input["changes"][1]["model"]["files"][0]["checksum"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError):
        plan_digest(digest_input)  # changing a file without its aggregate digest is invalid before consent
    digest_input = deepcopy({key: value for key, value in plan.items() if key not in ("digest", "plan_id", "expires_at")})
    digest_input["changes"][0]["runtime"]["extra_artifacts"] = []
    assert plan_digest(digest_input) != plan["digest"]


def test_metal_candidate_on_the_same_host_leases_gguf_without_files(api):
    item, _, _, recommendation = apple_with_all_three(api)
    _, lease = plan_and_claim(api, item, recommendation, recommendation["candidates"][1])
    assert lease["runtime"]["profile_id"] == METAL_PROFILE and lease["runtime"]["name"] == "llama.cpp"
    assert lease["model"]["format"] == "gguf" and "files" not in lease["model"]
    assert lease["job"]["configuration"]["backend"] == "llama.cpp"


def test_model_formats_never_cross_runtimes(api):
    item = fixture(api)
    record = register_mlx(api)
    report = gpu_reports.apple()
    store_report(api, item, report)
    # GGUF evidence offered to MLX and MLX evidence offered to llama.cpp Metal/CPU are never candidates.
    write_options(api, report, [(item.model, REV, DIGEST, "mlx"),
                                (record["model_id"], record["revision"], record["checksum"], "metal"),
                                (record["model_id"], record["revision"], record["checksum"], "cpu"),
                                (item.model, REV, DIGEST, "cpu")])
    recommendation = recommend(api, item, report)
    assert [(c["runtime"]["backend"], c["configuration"]["backend"], c["configuration"]["model_id"])
            for c in recommendation["candidates"]] == [("cpu", "llama.cpp", item.model)]
    # Dispatch refuses a backend/format mismatch even if a configuration claims one.
    with api.engine.connect() as connection:
        for configuration in (item.config | {"backend": "mlx"},
                              item.config | {"model_id": record["model_id"], "model_revision": record["revision"]}):
            with pytest.raises(HTTPException) as refused:
                job_control.lease_model(connection, configuration)
            assert refused.value.detail["details"][0]["code"] == "MODEL_NOT_DISPATCHABLE"


def test_mlx_record_without_its_pinned_manifest_fails_closed(api, monkeypatch):
    item = fixture(api)
    # A registered MLX revision whose checksum is not the manifest digest is never offered.
    bogus = mlx_record() | {"model_id": item.model + "-mlx", "checksum": "sha256:" + "c" * 64}
    register_mlx(api, bogus)
    report = gpu_reports.apple()
    store_report(api, item, report)
    write_options(api, report, [(bogus["model_id"], bogus["revision"], bogus["checksum"], "mlx"),
                                (item.model, REV, DIGEST, "cpu")])
    recommendation = recommend(api, item, report)
    assert [c["runtime"]["backend"] for c in recommendation["candidates"]] == ["cpu"]

    # A manifest that disappears after recommending stops the plan and the lease.
    item, _, _, recommendation = apple_with_all_three(api)
    monkeypatch.setattr(model_manifests, "MANIFESTS", {})
    refused = api.client.post("/api/v1/installation-plans/generate", json={
        "host_id": item.host, "recommendation_id": recommendation["recommendation_id"],
        "candidate_id": recommendation["candidates"][0]["candidate_id"]},
        headers={"Authorization": "Bearer alice", "Idempotency-Key": "mlx-manifest-gone-" + item.host})
    assert refused.status_code == 409


DRAFT = {"draft_model_id": "qwen3-0-6b-mlx", "num_draft_tokens": 3}


def demo(model_id):
    return next(record for record in load_demo_models() if record["model_id"] == model_id)


def speculative_host(api, target, speculative=DRAFT):
    """`target` is a demo model_id or a (synthetic) catalog record."""
    item = fixture(api)
    target = register_mlx(api, target if isinstance(target, dict) else demo(target))
    draft = register_mlx(api, demo("qwen3-0-6b-mlx"))
    report = gpu_reports.apple()
    store_report(api, item, report)
    write_options(api, report, [(target["model_id"], target["revision"], target["checksum"], "mlx", speculative),
                                (item.model, REV, DIGEST, "cpu")])
    return item, target, draft, recommend(api, item, report)


def test_speculative_mlx_candidate_plans_and_leases_the_draft(api):
    item, target, draft, recommendation = speculative_host(api, "qwen3-8b-mlx")
    mlx, cpu = recommendation["candidates"]
    assert mlx["speculative"] == DRAFT and mlx["configuration"]["backend"] == "mlx"
    assert "speculative" not in cpu
    plan, lease = plan_and_claim(api, item, recommendation, mlx)
    expected = model_manifests.speculative_lease(target, draft, 3)
    package, model, draft_change = plan["changes"]
    assert model["model"]["model_id"] == target["model_id"] and "speculative" not in model
    assert (draft_change["kind"], draft_change["name"], draft_change["version"], draft_change["download_bytes"]) == (
        "model", draft["model_id"], draft["revision"], draft["size_bytes"])
    assert draft_change["speculative"] == expected == lease["speculative"]
    assert set(lease["speculative"]) == {"draft_model", "num_draft_tokens"}
    assert lease["speculative"]["draft_model"]["files"] == model_manifests.MANIFESTS[
        (draft["model_id"], draft["revision"])]["files"]
    # Renewals return the identical grant.
    renewed = call(api, "POST", f"/jobs/{lease['job']['job_id']}/lease", {"lease_id": lease["lease_id"]},
                   token=item.runner)
    assert renewed.status_code == 200 and renewed.json()["speculative"] == lease["speculative"]
    # The plan digest covers the draft grant.
    digest_input = {key: value for key, value in plan.items() if key not in ("digest", "plan_id", "expires_at")}
    digest_input["changes"][2]["speculative"]["num_draft_tokens"] = 4
    assert plan_digest(digest_input) != plan["digest"]


def test_mismatched_tokenizer_drops_speculation_with_a_trace_reason(api, monkeypatch):
    item, target, _, recommendation = speculative_host(api, foreign_tokenizer_mlx(monkeypatch))
    mlx = recommendation["candidates"][0]
    assert mlx["configuration"]["model_id"] == target["model_id"] and "speculative" not in mlx
    with api.engine.connect() as connection:
        saved = sql(connection, "SELECT decision_snapshot FROM recommendations WHERE id=:id",
                    id=recommendation["recommendation_id"]).scalar_one()
    traced = saved["engine_decision"]["rec08"]["targets"][0]
    assert traced["speculative"] == {}
    assert traced["speculative_dropped"] == [{"candidate_id": mlx["candidate_id"], "model_id": target["model_id"],
                                              "draft_model_id": "qwen3-0-6b-mlx",
                                              "reason": "draft_tokenizer_mismatch"}]
    plan, lease = plan_and_claim(api, item, recommendation, mlx)
    assert len(plan["changes"]) == 2 and "speculative" not in lease


def test_draft_that_loses_its_manifest_stops_plan_and_claim(api, monkeypatch):
    item, _, draft, recommendation = speculative_host(api, "qwen3-4b-mlx")
    candidate = recommendation["candidates"][0]
    assert candidate["speculative"] == DRAFT
    pinned = dict(model_manifests.MANIFESTS)
    monkeypatch.setattr(model_manifests, "MANIFESTS", {
        key: value for key, value in pinned.items() if key != (draft["model_id"], draft["revision"])})
    refused = call(api, "POST", "/installation-plans/generate", {
        "host_id": item.host, "recommendation_id": recommendation["recommendation_id"],
        "candidate_id": candidate["candidate_id"]})
    assert refused.status_code == 409
    # Planned while pinned, then unpinned before the claim: no lease is issued.
    monkeypatch.setattr(model_manifests, "MANIFESTS", pinned)
    selection = {"host_id": item.host, "recommendation_id": recommendation["recommendation_id"],
                 "candidate_id": candidate["candidate_id"]}
    plan = call(api, "POST", "/installation-plans/generate", selection).json()
    consent = call(api, "POST", f"/installation-plans/{plan['plan_id']}/consents",
                   {"plan_version": plan["version"], "plan_digest": plan["digest"]}).json()
    job = call(api, "POST", "/jobs", job_create(item, plan_id=plan["plan_id"], consent_id=consent["consent_id"],
               recommendation_id=recommendation["recommendation_id"], candidate_id=candidate["candidate_id"],
               configuration=plan["configuration"]))
    assert job.status_code == 202, job.text
    monkeypatch.setattr(model_manifests, "MANIFESTS", {
        key: value for key, value in pinned.items() if key != (draft["model_id"], draft["revision"])})
    claimed = claim(api, item.runner)
    assert claimed.status_code == 409 and claimed.json()["details"][0]["code"] == "JOB_REFERENCE_MISMATCH"
