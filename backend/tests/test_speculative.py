"""Speculative decoding grants: draft validation, adapter grants/drops and wire shapes (no database).

The catalog records and manifests are the pinned demo MLX snapshots, plus synthetic records (synthetic_models)
for refusals the shipped catalog cannot reach; evidence options are test inputs.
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
from synthetic_models import foreign_tokenizer_mlx, unpaired_gguf

REC = ROOT.parent / "recommendation"
SOURCE = "https://example.com/test-only/speculative-evidence"
MODELS = {record["model_id"]: record for record in load_demo_models()}
EXAMPLES = json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))


def lease_fields(model_id):
    value = {key: MODELS[model_id][key] for key in model_manifests.LEASE_FIELDS}
    if MODELS[model_id].get("generation_defaults") is not None:
        value["generation_defaults"] = MODELS[model_id]["generation_defaults"]
    return value


@pytest.mark.parametrize("target,draft,reason", [
    ("qwen3-8b-mlx", "qwen3-0-6b-mlx", None), ("qwen3-14b-mlx", "qwen3-0-6b-mlx", None),
    ("qwen3-1-7b-mlx", "qwen3-0-6b-mlx", None), ("qwen3-0-6b-mlx", "qwen3-0-6b-mlx", "draft_is_target"),
    ("qwen3-8b", "qwen3-0-6b-mlx", "speculative_unsupported_format"),
    ("qwen3-8b-mlx", "qwen3-0-6b", "speculative_unsupported_format"),
    # GGUF: the pinned speculative-pairs table decides, not the catalog.
    ("qwen3-8b", "qwen3-0-6b", None), ("qwen3-14b", "qwen3-0-6b", None), ("qwen3-4b", "qwen3-0-6b", None),
    ("qwen3-1-7b", "qwen3-0-6b", None), ("qwen3-0-6b", "qwen3-0-6b", "draft_is_target"),
    ("qwen3-8b", "qwen3-1-7b", "draft_not_paired"),
])
def test_draft_needs_identical_tokenizer_files(target, draft, reason):
    assert model_manifests.draft_problem(MODELS[target], MODELS[draft]) == reason


def test_draft_with_a_foreign_tokenizer_is_refused(monkeypatch):
    foreign = foreign_tokenizer_mlx(monkeypatch)
    assert model_manifests.draft_problem(foreign, MODELS["qwen3-0-6b-mlx"]) == "draft_tokenizer_mismatch"
    assert model_manifests.draft_problem(MODELS["qwen3-8b-mlx"], foreign) == "draft_tokenizer_mismatch"
    with pytest.raises(ValueError):
        model_manifests.speculative_lease(foreign, MODELS["qwen3-0-6b-mlx"], 3)


def test_gguf_target_without_a_pair_entry_is_refused():
    target = unpaired_gguf()
    assert model_manifests.draft_problem(target, MODELS["qwen3-0-6b"]) == "draft_not_paired"
    with pytest.raises(ValueError):
        model_manifests.speculative_lease(target, MODELS["qwen3-0-6b"], 4)


def test_unpinned_draft_is_unavailable():
    draft = MODELS["qwen3-0-6b-mlx"] | {"checksum": "sha256:" + "0" * 64}
    assert model_manifests.draft_problem(MODELS["qwen3-8b-mlx"], draft) == "draft_model_unavailable"


def test_speculative_lease_shape():
    value = model_manifests.speculative_lease(MODELS["qwen3-8b-mlx"], MODELS["qwen3-0-6b-mlx"], 3)
    manifest = model_manifests.MANIFESTS[("qwen3-0-6b-mlx", MODELS["qwen3-0-6b-mlx"]["revision"])]
    assert value == {"draft_model": lease_fields("qwen3-0-6b-mlx") | {"files": manifest["files"]},
                     "num_draft_tokens": 3}
    assert set(value["draft_model"]) == {"model_id", "revision", "source", "checksum", "size_bytes", "format",
                                         "license", "gated", "files", "generation_defaults"}
    for tokens in (0, 9):
        with pytest.raises(ValidationError):
            model_manifests.speculative_lease(MODELS["qwen3-8b-mlx"], MODELS["qwen3-0-6b-mlx"], tokens)


def test_wire_shapes_omit_absent_speculation():
    runtime = next(e["runtime"] for e in select_runtimes(gpu_reports.apple()) if e["runtime"]["backend"] == "mlx")
    job = EXAMPLES["Job"] | {"configuration": EXAMPLES["Job"]["configuration"] | {"workload": "inference", "training": None},
                             "dataset": None, "input": EXAMPLES["JobInput"]}
    target = model_manifests.lease_model(lease_fields("qwen3-8b-mlx"))
    speculative = model_manifests.speculative_lease(MODELS["qwen3-8b-mlx"], MODELS["qwen3-0-6b-mlx"], 3)
    lease = {"job": job, "lease_id": "lease-1", "expires_at": "2026-11-13T00:00:00Z", "runtime": runtime,
             "model": target}
    assert "speculative" not in m.Lease.model_validate(lease).model_dump()
    assert m.Lease.model_validate(lease | {"speculative": speculative}).model_dump()["speculative"] == speculative
    # The draft shares the target's format, and MLX runs only on the MLX runtime.
    with pytest.raises(ValidationError):
        m.Lease.model_validate(lease | {"runtime": EXAMPLES["LeaseRuntime"], "model": EXAMPLES["LeaseModel"],
                                        "speculative": speculative})
    with pytest.raises(ValidationError):
        m.Lease.model_validate(lease | {"runtime": EXAMPLES["LeaseRuntime"], "speculative": speculative})
    gguf = model_manifests.speculative_lease(MODELS["qwen3-8b"], MODELS["qwen3-0-6b"], 4)
    assert gguf == {"draft_model": lease_fields("qwen3-0-6b"), "num_draft_tokens": 4}
    gguf_lease = lease | {"runtime": EXAMPLES["LeaseRuntime"], "model": lease_fields("qwen3-8b"), "speculative": gguf}
    assert m.Lease.model_validate(gguf_lease).model_dump()["speculative"] == gguf
    with pytest.raises(ValidationError):
        m.Lease.model_validate(gguf_lease | {"runtime": runtime})


@pytest.fixture
def selector(monkeypatch):
    if not (REC / "rec08_selector.py").is_file():
        pytest.skip("REC-08 sources are outside the backend-only build context")
    monkeypatch.syspath_prepend(str(REC))
    import rec08_selector
    return rec08_selector


def option(model, backend, report, speculative=None):
    """`model` is a catalog model_id or a (synthetic) catalog record."""
    from rec06_contract import load_catalog

    row_id, platform = {"mlx": ("apple-metal-inference", "apple-metal"),
                        "metal": ("apple-metal-llamacpp-inference", "apple-metal")}[backend]
    row = next(r for r in load_catalog(REC / "contracts/rec06/catalog.json").rows if r.id == row_id)
    runtime = next(e["runtime"] for e in select_runtimes(report) if e["runtime"]["backend"] == backend)
    record = model if isinstance(model, dict) else MODELS[model]
    value = {"model_id": record["model_id"], "model_revision": record["revision"], "model_checksum": record["checksum"],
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


def test_adapter_grants_valid_drafts_and_drops_the_rest_with_a_reason(selector, tmp_path, monkeypatch):
    report = gpu_reports.apple()
    foreign = foreign_tokenizer_mlx(monkeypatch)
    decision = run(selector, tmp_path, report, [
        option("qwen3-8b-mlx", "mlx", report, DRAFT), option(foreign, "mlx", report, DRAFT),
        option("qwen3-4b-mlx", "mlx", report, DRAFT | {"draft_model_id": "unknown-draft"}),
        option("qwen3-0-6b-mlx", "mlx", report, DRAFT),
        option("qwen3-1-7b-mlx", "mlx", report),
        option("qwen3-8b", "metal", report, DRAFT)], models=[*MODELS.values(), foreign])
    mlx, metal, _ = decision["rec08"]["targets"]
    by_model = {c["model"]["model_id"]: c["candidate_id"] for c in mlx["catalog"]["candidates"]}
    assert mlx["speculative"] == {by_model["qwen3-8b-mlx"]: {
        "draft_model_id": "qwen3-0-6b-mlx", "draft_model_revision": MODELS["qwen3-0-6b-mlx"]["revision"],
        "num_draft_tokens": 3}}
    assert sorted((d["model_id"], d["reason"]) for d in mlx["speculative_dropped"]) == [
        ("foreign-tokenizer-mlx", "draft_tokenizer_mismatch"), ("qwen3-0-6b-mlx", "draft_is_target"),
        ("qwen3-4b-mlx", "draft_model_unavailable")]
    # A metal (GGUF) option naming an MLX draft has no GGUF draft of that id.
    assert [(d["model_id"], d["reason"]) for d in metal["speculative_dropped"]] == [
        ("qwen3-8b", "draft_model_unavailable")]
    # Dropped speculation keeps the candidate (its measured memory already covers the draft).
    assert len(mlx["catalog"]["candidates"]) == 5 and len(metal["catalog"]["candidates"]) == 1


def test_dropped_draft_cannot_keep_its_measured_speed_or_memory_label(selector, tmp_path):
    report = gpu_reports.apple()
    value = option("qwen3-8b-mlx", "mlx", report, DRAFT | {"draft_model_id": "missing-draft"})
    value["speed"] = {"tokens_per_second": 99.0, "comparison_group": "test-only-draft", "reference": SOURCE}
    value["memory_basis"] = "measured"
    decision = run(selector, tmp_path, report, [value])
    target = next(target for target in decision["rec08"]["targets"] if target["backend"] == "mlx")
    candidate, = target["catalog"]["candidates"]
    assert candidate["speed"] is None
    assert candidate["memory"]["estimated"] is True
    assert target["evidence"][candidate["candidate_id"]]["memory"] == "estimated"


GGUF_DRAFT = {"draft_model_id": "qwen3-0-6b", "num_draft_tokens": 4}


def test_llama_cpp_options_get_paired_gguf_drafts(selector, tmp_path):
    report = gpu_reports.apple()
    unpaired = unpaired_gguf()
    decision = run(selector, tmp_path, report, [
        option("qwen3-8b", "metal", report, GGUF_DRAFT), option(unpaired, "metal", report, GGUF_DRAFT)],
        models=[*MODELS.values(), unpaired])
    metal, = [target for target in decision["rec08"]["targets"] if target["backend"] == "metal"]
    by_model = {c["model"]["model_id"]: c["candidate_id"] for c in metal["catalog"]["candidates"]}
    assert metal["speculative"] == {by_model["qwen3-8b"]: {
        "draft_model_id": "qwen3-0-6b", "draft_model_revision": MODELS["qwen3-0-6b"]["revision"],
        "num_draft_tokens": 4}}
    assert metal["speculative_dropped"] == [{"candidate_id": by_model["unpaired-gguf"], "model_id": "unpaired-gguf",
                                             "draft_model_id": "qwen3-0-6b", "reason": "draft_not_paired"}]


@pytest.mark.parametrize("name", ["speculative-pairs.json", "speculative-pairs.schema.json"])
def test_vendored_pairs_match_contract_and_manifest(name):
    import hashlib

    vendor = ROOT / "vendor/speculative-pairs"
    manifest = json.loads((vendor / "manifest.json").read_text(encoding="utf-8"))
    assert hashlib.sha256((vendor / name).read_bytes()).hexdigest() == manifest["files"][name]
    source = ROOT.parent / "contracts" / name
    if not source.is_file():
        pytest.skip("contracts/ is outside the backend-only build context")
    assert (vendor / name).read_bytes() == source.read_bytes().replace(b"\r\n", b"\n")


def test_pair_table_is_validated():
    table = json.loads((ROOT / "vendor/speculative-pairs/speculative-pairs.json").read_text(encoding="utf-8"))
    assert model_manifests.load_pairs(table) == model_manifests.PAIRS
    pair = table["pairs"][0]
    for broken in ({"pairs": []}, {"pairs": [pair | {"tokenizer_evidence": "http://x"}]},
                   {"pairs": [pair | {"target_checksums": [pair["draft_checksum"]]}]}, {"pairs": [pair, pair]}):
        with pytest.raises(ValueError):
            model_manifests.load_pairs(table | broken)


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
