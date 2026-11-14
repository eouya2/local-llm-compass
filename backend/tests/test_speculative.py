"""Speculative decoding grants: draft validation, adapter grants/drops and wire shapes (no database).

The catalog records and manifests are the pinned demo MLX snapshots; evidence options are test inputs.
"""
from datetime import date
import json

from pydantic import ValidationError
import pytest

from catalog_seed import load_demo_models
from contract import ROOT
import gpu_reports
from gpu_reports import GIB
import model_manifests
import models as m
import recommendation_adapter as adapter
from runtime_profiles import select_runtimes

REC = ROOT.parent / "recommendation"
SOURCE = "https://example.com/test-only/speculative-evidence"
MODELS = {record["model_id"]: record for record in load_demo_models()}
EXAMPLES = json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))


def lease_fields(model_id):
    return {key: MODELS[model_id][key] for key in model_manifests.LEASE_FIELDS}


@pytest.mark.parametrize("target,draft,reason", [
    ("qwen3-8b-mlx", "qwen3-0-6b-mlx", None), ("qwen3-14b-mlx", "qwen3-0-6b-mlx", None),
    ("qwen3-1-7b-mlx", "qwen3-0-6b-mlx", None), ("qwen3-0-6b-mlx", "qwen3-0-6b-mlx", "draft_is_target"),
    ("smollm3-mlx", "qwen3-0-6b-mlx", "draft_tokenizer_mismatch"),
    ("qwen3-8b-mlx", "smollm3-mlx", "draft_tokenizer_mismatch"),
    ("qwen3-8b", "qwen3-0-6b-mlx", "speculative_unsupported_format"),
    ("qwen3-8b-mlx", "qwen3-0-6b", "speculative_unsupported_format"),
])
def test_draft_needs_identical_tokenizer_files(target, draft, reason):
    assert model_manifests.draft_problem(MODELS[target], MODELS[draft]) == reason


def test_unpinned_draft_is_unavailable():
    draft = MODELS["qwen3-0-6b-mlx"] | {"checksum": "sha256:" + "0" * 64}
    assert model_manifests.draft_problem(MODELS["qwen3-8b-mlx"], draft) == "draft_model_unavailable"


def test_speculative_lease_shape():
    value = model_manifests.speculative_lease(MODELS["qwen3-8b-mlx"], MODELS["qwen3-0-6b-mlx"], 3)
    manifest = model_manifests.MANIFESTS[("qwen3-0-6b-mlx", MODELS["qwen3-0-6b-mlx"]["revision"])]
    assert value == {"draft_model": lease_fields("qwen3-0-6b-mlx") | {"files": manifest["files"]},
                     "num_draft_tokens": 3}
    assert set(value["draft_model"]) == {"model_id", "revision", "source", "checksum", "size_bytes", "format",
                                         "license", "gated", "files"}
    with pytest.raises(ValueError):
        model_manifests.speculative_lease(MODELS["smollm3-mlx"], MODELS["qwen3-0-6b-mlx"], 3)
    for tokens in (0, 9):
        with pytest.raises(ValidationError):
            model_manifests.speculative_lease(MODELS["qwen3-8b-mlx"], MODELS["qwen3-0-6b-mlx"], tokens)


def test_wire_shapes_omit_absent_speculation():
    runtime = next(e["runtime"] for e in select_runtimes(gpu_reports.apple()) if e["runtime"]["backend"] == "mlx")
    job = EXAMPLES["Job"] | {"configuration": EXAMPLES["Job"]["configuration"] | {"workload": "inference"},
                             "dataset": None, "input": EXAMPLES["JobInput"]}
    target = model_manifests.lease_model(lease_fields("qwen3-8b-mlx"))
    speculative = model_manifests.speculative_lease(MODELS["qwen3-8b-mlx"], MODELS["qwen3-0-6b-mlx"], 3)
    lease = {"job": job, "lease_id": "lease-1", "expires_at": "2026-11-13T00:00:00Z", "runtime": runtime,
             "model": target}
    assert "speculative" not in m.Lease.model_validate(lease).model_dump()
    assert m.Lease.model_validate(lease | {"speculative": speculative}).model_dump()["speculative"] == speculative
    # Speculation needs an MLX target and runtime; a GGUF draft is never leased.
    with pytest.raises(ValidationError):
        m.Lease.model_validate(lease | {"runtime": EXAMPLES["LeaseRuntime"], "model": EXAMPLES["LeaseModel"],
                                        "speculative": speculative})
    with pytest.raises(ValidationError):
        m.LeaseSpeculative.model_validate({"draft_model": EXAMPLES["LeaseModel"], "num_draft_tokens": 3})
    candidate = EXAMPLES["Candidate"]
    assert "speculative" not in m.Candidate.model_validate(candidate).model_dump()
    granted = candidate | {"speculative": {"draft_model_id": "qwen3-0-6b-mlx", "num_draft_tokens": 3}}
    assert m.Candidate.model_validate(granted).model_dump() == granted


@pytest.fixture
def selector(monkeypatch):
    if not (REC / "rec08_selector.py").is_file():
        pytest.skip("REC-08 sources are outside the backend-only build context")
    monkeypatch.syspath_prepend(str(REC))
    import rec08_selector
    return rec08_selector


def option(model_id, backend, report, speculative=None):
    from rec06_contract import load_catalog

    row_id, platform = {"mlx": ("apple-metal-inference", "apple-metal"),
                        "metal": ("apple-metal-llamacpp-inference", "apple-metal")}[backend]
    row = next(r for r in load_catalog(REC / "contracts/rec06/catalog.json").rows if r.id == row_id)
    runtime = next(e["runtime"] for e in select_runtimes(report) if e["runtime"]["backend"] == backend)
    record = MODELS[model_id]
    value = {"model_id": model_id, "model_revision": record["revision"], "model_checksum": record["checksum"],
             "runtime_checksum": runtime["checksum"], "platform_id": platform, "backend": backend,
             "context_tokens": 4096, "max_context_tokens": 8192, "batch_size": 512, "memory_bytes": 6 * GIB,
             "memory_confidence": "low", "memory_reference": SOURCE, "support_reference": SOURCE,
             "collected": "2020-01-01", "expires": "2099-12-31",
             "platform_conditions": {c: [SOURCE] for c in row.conditions}}
    return value | ({"speculative": speculative} if speculative else {})


def run(selector, tmp_path, report, options, models=None):
    inputs = tmp_path / "inputs.json"
    inputs.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": GIB,
                                  "options": options}), encoding="utf-8")
    request = {"report_id": report["report_id"], "workload": "inference", "priority": "memory",
               "min_context_tokens": 1024}
    return adapter.select(selector, request=request, report=report,
                          models=list(MODELS.values()) if models is None else models,
                          runtimes=select_runtimes(report), catalog_revision="c" * 40,
                          algorithm_revision=selector.ALGORITHM_REVISION, evidence_as_of=date(2026, 11, 15),
                          inputs_path=str(inputs))


DRAFT = {"draft_model_id": "qwen3-0-6b-mlx", "num_draft_tokens": 3}


def test_adapter_grants_valid_drafts_and_drops_the_rest_with_a_reason(selector, tmp_path):
    report = gpu_reports.apple()
    decision = run(selector, tmp_path, report, [
        option("qwen3-8b-mlx", "mlx", report, DRAFT), option("smollm3-mlx", "mlx", report, DRAFT),
        option("qwen3-4b-mlx", "mlx", report, DRAFT | {"draft_model_id": "unknown-draft"}),
        option("qwen3-0-6b-mlx", "mlx", report, DRAFT),
        option("qwen3-1-7b-mlx", "mlx", report),
        option("qwen3-8b", "metal", report, DRAFT)])
    mlx, metal, _ = decision["rec08"]["targets"]
    by_model = {c["model"]["model_id"]: c["candidate_id"] for c in mlx["catalog"]["candidates"]}
    assert mlx["speculative"] == {by_model["qwen3-8b-mlx"]: {
        "draft_model_id": "qwen3-0-6b-mlx", "draft_model_revision": MODELS["qwen3-0-6b-mlx"]["revision"],
        "num_draft_tokens": 3}}
    assert sorted((d["model_id"], d["reason"]) for d in mlx["speculative_dropped"]) == [
        ("qwen3-0-6b-mlx", "draft_is_target"), ("qwen3-4b-mlx", "draft_model_unavailable"),
        ("smollm3-mlx", "draft_tokenizer_mismatch")]
    assert [(d["model_id"], d["reason"]) for d in metal["speculative_dropped"]] == [
        ("qwen3-8b", "speculative_unsupported_runtime")]
    # Dropped speculation keeps the candidate (its measured memory already covers the draft).
    assert len(mlx["catalog"]["candidates"]) == 5 and len(metal["catalog"]["candidates"]) == 1


def test_inactive_or_ambiguous_draft_is_dropped(selector, tmp_path):
    report = gpu_reports.apple()
    without_draft = [record for key, record in MODELS.items() if key != "qwen3-0-6b-mlx"]
    decision = run(selector, tmp_path, report, [option("qwen3-8b-mlx", "mlx", report, DRAFT)], without_draft)
    mlx = decision["rec08"]["targets"][0]
    assert mlx["speculative"] == {} and mlx["speculative_dropped"][0]["reason"] == "draft_model_unavailable"
    twice = list(MODELS.values()) + [MODELS["qwen3-0-6b-mlx"] | {"revision": "f" * 40}]
    decision = run(selector, tmp_path, report, [option("qwen3-8b-mlx", "mlx", report, DRAFT)], twice)
    assert decision["rec08"]["targets"][0]["speculative_dropped"][0]["reason"] == "draft_model_unavailable"


@pytest.mark.parametrize("value", [{"draft_model_id": "qwen3-0-6b-mlx", "num_draft_tokens": 0},
                                   {"draft_model_id": "qwen3-0-6b-mlx", "num_draft_tokens": 9},
                                   {"draft_model_id": "qwen3-0-6b-mlx"}, DRAFT | {"extra": 1}])
def test_invalid_speculative_option_is_refused(value):
    base = {"model_id": "qwen3-8b-mlx", "model_revision": "a" * 40, "model_checksum": "sha256:" + "b" * 64,
            "runtime_checksum": "sha256:" + "c" * 64, "platform_id": "apple-metal", "backend": "mlx",
            "context_tokens": 4096, "max_context_tokens": 8192, "batch_size": 512, "memory_bytes": 1,
            "memory_confidence": "low", "memory_reference": SOURCE, "support_reference": SOURCE,
            "collected": "2020-01-01", "expires": "2099-12-31"}
    adapter.InputOption.model_validate_json(json.dumps(base | {"speculative": DRAFT}))
    with pytest.raises(ValidationError):
        adapter.InputOption.model_validate_json(json.dumps(base | {"speculative": value}))
