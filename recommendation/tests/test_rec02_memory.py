"""Synthetic accounting regression; no hardware probes or model execution."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from pydantic import ValidationError
import pytest

from rec02_memory import (
    EstimateRequest,
    EstimateResult,
    TensorGroup,
    error_ppm,
    estimate,
)

ROOT = Path(__file__).resolve().parents[1]


def payload(runner="cpu-native"):
    unified = runner == "mlx-native"
    gpu = runner != "cpu-native"
    cuda = runner == "cuda-worker"
    backend = "mlx" if unified else "llama.cpp"
    os = "macos" if unified else "linux"
    arch = "aarch64" if unified else "x86_64"
    accelerator = "apple-silicon" if unified else "nvidia-dgpu" if cuda else "cpu"
    cell = dict(
        task="inference",
        runner=runner,
        os=os,
        accelerator=accelerator,
        backend=backend,
        backend_version="fixture-v1",
        precision="F16" if unified else "Q4_0",
        model="fixture-model",
        revision="a" * 40,
        license="MIT",
    )
    configuration = dict(
        runner=runner,
        backend=backend,
        backend_version="fixture-v1",
        os=os,
        architecture=arch,
        precision="F16" if unified else "Q4_0",
        context_tokens=32,
        parallel_sequences=1,
        prompt_batch_tokens=16,
        key_cache_dtype="f16",
        value_cache_dtype="f16",
    )
    pools = [
        dict(
            id="ram",
            scope="execution_environment",
            kind="shared_system" if unified else "system_ram",
            available_bytes=10000,
            reserved_bytes=1000,
            reservation_policy_revision="b" * 40,
        )
    ]
    if cuda:
        pools.append(
            dict(
                id="vram",
                scope="device",
                kind="dedicated",
                available_bytes=10000,
                reserved_bytes=1000,
                reservation_policy_revision="b" * 40,
            )
        )
    return dict(
        model=dict(
            model_id="fixture-model",
            revision="a" * 40,
            checksum="sha256:" + "c" * 64,
            artifact_bytes=100,
            license="MIT",
            parameter_count=64,
            tensors=[
                dict(
                    tensor_count=1,
                    rows_per_tensor=2,
                    elements_per_row=32,
                    encoding="f16" if unified else "q4_0",
                )
            ],
            metadata_reference="fixture://metadata",
            cache_layout="dense_gqa",
            layers=2,
            kv_heads=2,
            key_head_dim=4,
            value_head_dim=4,
            max_context_tokens=8192,
        ),
        configuration=configuration,
        profile=dict(
            model_revision="a" * 40,
            model_checksum="sha256:" + "c" * 64,
            configuration=deepcopy(configuration),
            weight_copies=1,
            extra_weight_bytes=0,
            runtime_bytes=100,
            workspace_bytes=200,
            host_weight_copies=1 if cuda else 0,
            host_runtime_bytes=100 if cuda else 0,
            safety_margin_bytes=50,
            reference="fixture://allocation",
            policy_revision="d" * 40,
            assumptions=["Synthetic bytes, not a real device/model policy."],
        ),
        hardware=dict(
            report_id="fixture-report",
            runtime_id="fixture-runtime",
            device_id="gpu" if gpu else "cpu",
            accelerator=accelerator,
            topology="unified" if unified else "discrete" if cuda else "cpu",
            os=os,
            architecture=arch,
            runtime_backend="metal" if unified else "cuda" if cuda else "cpu",
            target_pool_id="vram" if cuda else "ram",
            host_pool_id="ram",
            addressable_memory_limit_bytes=4096 if gpu else None,
            pools=pools,
        ),
        cell=cell,
        evidence=[
            dict(
                cell=deepcopy(cell),
                kind="documentation",
                claim="supported",
                reference="fixture://support",
                collected="2026-11-01",
                expires="2027-01-01",
            )
        ],
        evidence_as_of="2026-11-14",
        placeholder=True,
    )


def run(raw):
    result = estimate(EstimateRequest.model_validate_json(json.dumps(raw)))
    Draft202012Validator(EstimateResult.model_json_schema()).validate(
        result.model_dump(mode="json")
    )
    return result


@pytest.mark.parametrize("runner", ["cpu-native", "mlx-native", "cuda-worker"])
def test_runner_accounting_common_contract(runner):
    result = run(payload(runner))
    assert result.status == "fits"
    assert not result.recommendable and result.execution_validation == "NOT_TESTED"
    assert (
        result.estimated_total_bytes
        == {"cuda-worker": 2570, "mlx-native": 2526, "cpu-native": 2434}[runner]
    )
    assert len(result.pools) == (2 if runner == "cuda-worker" else 1)
    assert all(c.formula for c in result.components)
    assert result.assumptions and result.provenance["profile_policy_revision"]


@pytest.mark.parametrize(
    "encoding,expected",
    [
        ("f32", 128),
        ("f16", 64),
        ("bf16", 64),
        ("q4_0", 18),
        ("q8_0", 34),
        ("q4_k", 144),
        ("q6_k", 210),
    ],
)
def test_quantization_includes_block_metadata(encoding, expected):
    assert (
        TensorGroup(
            tensor_count=1, rows_per_tensor=1, elements_per_row=32, encoding=encoding
        ).weight_bytes()
        == expected
    )


def test_padding_per_row_and_tensor_not_flat_parameter_count():
    group = TensorGroup(
        tensor_count=2, rows_per_tensor=2, elements_per_row=33, encoding="q4_0"
    )
    assert group.parameters() == 132
    assert group.weight_bytes() == 144


def test_mixed_quantization_and_exact_parameter_binding():
    raw = payload()
    raw["model"]["tensors"].append(
        dict(tensor_count=1, rows_per_tensor=1, elements_per_row=32, encoding="q8_0")
    )
    with pytest.raises(ValidationError):
        run(raw)
    raw["model"]["parameter_count"] = 96
    assert next(c.bytes for c in run(raw).components if c.name == "weights") == 70


@pytest.mark.parametrize(
    "field,factor", [("context_tokens", 2), ("parallel_sequences", 3)]
)
def test_kv_scales_with_context_and_sequences(field, factor):
    raw = payload()
    raw["configuration"][field] *= factor
    raw["profile"]["configuration"] = deepcopy(raw["configuration"])
    result = run(raw)
    assert (
        next(c.bytes for c in result.components if c.name == "kv_cache")
        == 2048 * factor
    )


def test_prompt_batch_is_not_kv_sequence_count():
    raw = payload()
    raw["configuration"]["prompt_batch_tokens"] *= 4
    assert (
        run(raw).status == "invalid_request"
    )  # requires corresponding workspace profile
    raw["profile"]["configuration"] = deepcopy(raw["configuration"])
    assert next(c.bytes for c in run(raw).components if c.name == "kv_cache") == 2048


@pytest.mark.parametrize(
    "available,status,headroom",
    [
        (3434, "fits", 0),
        (3433, "does_not_fit", -1),
        (0, "does_not_fit", -3434),
        (None, "needs_information", None),
    ],
)
def test_budget_boundary_zero_negative_unknown(available, status, headroom):
    raw = payload()
    raw["hardware"]["pools"][0]["available_bytes"] = available
    result = run(raw)
    assert result.status == status and result.pools[0].headroom_bytes == headroom
    assert result.pools[0].available_bytes == available


@pytest.mark.parametrize("field", ["reserved_bytes", "reservation_policy_revision"])
def test_no_implicit_reservation_policy(field):
    raw = payload()
    raw["hardware"]["pools"][0][field] = None
    assert run(raw).status == "needs_information"


@pytest.mark.parametrize(
    "field",
    [
        "runtime_bytes",
        "workspace_bytes",
        "extra_weight_bytes",
        "host_runtime_bytes",
        "safety_margin_bytes",
    ],
)
def test_unknown_overhead_is_not_zero(field):
    raw = payload()
    raw["profile"][field] = None
    result = run(raw)
    assert result.status == "needs_information" and result.estimated_total_bytes is None


@pytest.mark.parametrize(
    "field",
    [
        "layers",
        "kv_heads",
        "tensors",
        "parameter_count",
        "checksum",
        "artifact_bytes",
        "metadata_reference",
        "max_context_tokens",
    ],
)
def test_unknown_model_metadata(field):
    raw = payload()
    raw["model"][field] = None
    assert run(raw).status == "needs_information"


def test_missing_license_and_wrong_model_revision_do_not_recommend():
    raw = payload()
    raw["placeholder"] = False
    assert run(raw).recommendable
    raw["model"]["license"] = raw["cell"]["license"] = None
    assert not run(raw).recommendable
    raw = payload()
    raw["profile"]["model_revision"] = "e" * 40
    assert run(raw).status == "invalid_request"


@pytest.mark.parametrize(
    "claim,status",
    [
        ("unsupported", "unsupported"),
        ("unknown", "needs_information"),
        ("conditional", "needs_information"),
    ],
)
def test_support_is_not_inferred_from_memory(claim, status):
    raw = payload()
    raw["evidence"][0]["claim"] = claim
    assert run(raw).status == status and not run(raw).recommendable


def test_support_expiry_and_workload_cell():
    raw = payload()
    raw["evidence_as_of"] = "2027-01-02"
    assert run(raw).status == "needs_information"
    raw = payload()
    raw["cell"]["task"] = "lora"
    assert run(raw).status == "invalid_request"


@pytest.mark.parametrize(
    "limit,status",
    [
        (None, "needs_information"),
        (0, "does_not_fit"),
        (2526, "fits"),
        (2525, "does_not_fit"),
    ],
)
def test_gpu_addressable_limit(limit, status):
    raw = payload("mlx-native")
    raw["hardware"]["addressable_memory_limit_bytes"] = limit
    assert run(raw).status == status


def test_cuda_cannot_borrow_free_host_ram():
    raw = payload("cuda-worker")
    raw["hardware"]["pools"][0]["available_bytes"] = 10**12
    raw["hardware"]["pools"][1]["available_bytes"] = 3433
    assert run(raw).status == "does_not_fit"
    raw = payload("cuda-worker")
    raw["hardware"]["pools"][0]["available_bytes"] = 1000
    assert run(raw).status == "does_not_fit"


def test_nvml_unknown_topology_is_not_dedicated_vram():
    raw = payload("cuda-worker")
    raw["hardware"]["pools"][1]["kind"] = "unknown"
    assert run(raw).status == "needs_information"
    raw["hardware"]["topology"] = "unknown"
    assert run(raw).status == "needs_information"


def test_unified_pool_is_counted_once_and_never_summed_with_ram_again():
    raw = payload("mlx-native")
    result = run(raw)
    assert len(result.pools) == 1 and result.pools[0].required_bytes == 2526
    raw["hardware"]["pools"].append(deepcopy(raw["hardware"]["pools"][0]))
    with pytest.raises(ValidationError):
        run(raw)


def test_runtime_scope_mismatch_and_other_cache_layout():
    raw = payload()
    raw["hardware"]["os"] = "windows"
    assert run(raw).status == "invalid_request"
    raw = payload()
    raw["model"]["cache_layout"] = "other"
    assert run(raw).status == "needs_information"


def test_result_schema_snapshot():
    schema = json.loads((ROOT / "schemas/rec02-result.json").read_text())
    assert schema == EstimateResult.model_json_schema()


@pytest.mark.parametrize("runner", ["cpu-native", "mlx-native", "cuda-worker"])
def test_frozen_examples(runner):
    fixture = json.loads((ROOT / f"fixtures/rec02/{runner}.json").read_text())
    assert run(fixture["request"]).model_dump(mode="json") == fixture["result"]
    Draft202012Validator(EstimateRequest.model_json_schema()).validate(
        fixture["request"]
    )


def test_mlx_quantization_does_not_reuse_ggml_block_layout():
    raw = payload("mlx-native")
    raw["model"]["tensors"][0]["encoding"] = "q4_0"
    assert run(raw).status == "needs_information"


def test_measured_source_bytes_and_model_context_binding():
    directory = ROOT / "fixtures/rec02"
    fixture = json.loads((directory / "m5-reference-errors.json").read_text())
    blob = (directory / "MODEL_MATRIX_M5.source.json").read_bytes()
    assert hashlib.sha256(blob).hexdigest() == fixture["source_sha256"]
    source = json.loads(blob)
    models = {m["id"]: m for m in source["models"]}
    observed = {
        (m["model"], r["context_tokens"]): r["summary"]["peak_rss_bytes_max"]
        for m in source["results"]
        for r in m["runs"]
    }
    for c in fixture["comparisons"]:
        assert (
            observed[c["model_id"], c["context_tokens"]] == c["measured_peak_rss_bytes"]
        )
        assert c["model_revision"] == models[c["model_id"]]["revision"]
        assert c["model_checksum"] == "sha256:" + models[c["model_id"]]["sha256"]


def test_measured_m5_reference_error_regression_is_not_independent_validation():
    fixture = json.loads((ROOT / "fixtures/rec02/m5-reference-errors.json").read_text())
    assert fixture["independent_validation"] is False
    assert fixture["runner"] == "cpu-native"
    assert len(fixture["comparisons"]) == 12
    for item in fixture["comparisons"]:
        ppm = error_ppm(
            item["derived_candidate_bytes"], item["measured_peak_rss_bytes"]
        )
        assert ppm == item["signed_error_ppm"]
        assert 190000 <= ppm <= 400000


@pytest.mark.parametrize(
    "predicted,measured,expected",
    [(80, 100, -200000), (120, 100, 200000), (0, 1, -1000000), (100, 100, 0)],
)
def test_error_signed_units(predicted, measured, expected):
    assert error_ppm(predicted, measured) == expected


@pytest.mark.parametrize("predicted,measured", [(1, 0), (-1, 1), (True, 1), (1, None)])
def test_error_unknown_is_not_zero(predicted, measured):
    with pytest.raises(ValueError):
        error_ppm(predicted, measured)
