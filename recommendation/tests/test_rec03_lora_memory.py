"""Synthetic arithmetic/contract regressions; none claims real training success."""
from copy import deepcopy
from datetime import date
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from pydantic import ValidationError
import pytest

from rec03_lora_memory import Request, Result, configuration_checksum, estimate

ROOT = Path(__file__).resolve().parents[1]


def payload(name="mlx"):
    return json.loads((ROOT / f"fixtures/rec03/{name}.json").read_text(encoding="utf-8"))


def request(data):
    return Request.model_validate_json(json.dumps(data))


def bind(data):
    """Tests deliberately provide NEW synthetic profile/evidence after a configuration change."""
    fingerprint = configuration_checksum(request(data))
    if data["profile"] is not None:
        data["profile"]["configuration_checksum"] = fingerprint
    for claim in data["evidence"]:
        claim["configuration_checksum"] = fingerprint
    return request(data)


@pytest.mark.parametrize("name", ["mlx", "cuda"])
def test_component_arithmetic_and_pool_separation(name):
    result = estimate(request(payload(name)))
    assert result.status == "fits"
    # Two explicit linear modules, rank 8 * (64 + 32) each.
    assert result.components["adapter_parameters"] == 1536
    assert result.components["base_weights_bytes"] == 200000
    assert result.components["adapter_bytes"] == 3072
    assert result.components["gradients_bytes"] == 6144
    assert result.components["optimizer_bytes"] == 12288
    assert result.components["master_weights_bytes"] == 6144
    assert result.components["activations_bytes"] == 39440
    # MLX host allocation shares target exactly once, CUDA remains independent.
    target = 200000 + 3072 + 6144 + 12288 + 6144 + 100 + 1000 + 39440
    assert result.pools[0].required_bytes == ((target + (2000 if name == "mlx" else 0)) * 12 + 9) // 10
    assert len(result.pools) == (1 if name == "mlx" else 2)
    if name == "cuda":
        assert result.pools[1].required_bytes == 2400
    assert result.execution_validation == "NOT_TESTED"
    assert not result.recommendable  # fixture is explicitly a placeholder
    assert result.recommended_micro_batch == 2


@pytest.mark.parametrize("name", ["mlx", "cuda"])
@pytest.mark.parametrize("delta,expected", [(-1, "does_not_fit"), (0, "fits"), (1, "fits")])
def test_budget_byte_boundary(name, delta, expected):
    data = payload(name)
    need = estimate(request(data)).pools[0].required_bytes
    data["hardware"]["addressable_limit_bytes"] = need + delta
    assert estimate(request(data)).status == expected


@pytest.mark.parametrize("limit", [None, 0])
def test_unknown_limit_is_not_zero_or_unlimited(limit):
    data = payload()
    data["hardware"]["addressable_limit_bytes"] = limit
    got = estimate(request(data))
    assert got.status == ("needs_information" if limit is None else "does_not_fit")
    assert got.pools[0].budget_bytes == limit


def test_reservation_exceeding_available_is_not_clamped():
    data = payload()
    data["hardware"]["target_pool"].update(available_bytes=100, reserved_bytes=101)
    got = estimate(request(data))
    assert got.status == "does_not_fit" and got.pools[0].budget_bytes == -1


@pytest.mark.parametrize("field", ["available_bytes", "reserved_bytes"])
def test_unknown_pool_budget(field):
    data = payload()
    data["hardware"]["target_pool"][field] = None
    got = estimate(request(data))
    assert got.status == "needs_information" and got.pools[0].budget_bytes is None


@pytest.mark.parametrize("scope", ["physical_host", "unknown"])
def test_unscoped_memory_is_information_needed(scope):
    data = payload()
    data["hardware"]["target_pool"]["scope"] = scope
    assert estimate(request(data)).status == "needs_information"


def test_cuda_host_oom_cannot_borrow_vram():
    data = payload("cuda")
    data["hardware"]["host_pool"]["available_bytes"] = 2399
    data["hardware"]["host_pool"]["reserved_bytes"] = 0
    got = estimate(request(data))
    assert got.pools[0].headroom_bytes > 0
    assert got.pools[1].headroom_bytes == -1
    assert got.status == "does_not_fit"


def test_cuda_requires_host_pool_and_rejects_duplicate_pool():
    data = payload("cuda")
    data["hardware"]["host_pool"] = None
    assert estimate(request(data)).status == "needs_information"
    data = payload("cuda")
    data["hardware"]["host_pool"]["id"] = data["hardware"]["target_pool"]["id"]
    assert estimate(request(data)).status == "invalid_request"


def test_mlx_rejects_double_counting_shared_pool():
    data = payload()
    data["hardware"]["host_pool"] = deepcopy(data["hardware"]["target_pool"])
    assert estimate(request(data)).status == "invalid_request"


@pytest.mark.parametrize("field,value", [
    ("micro_batch", 4), ("sequence_length", 256), ("checkpointing", True),
    ("optimizer", "sgd"), ("gradient_accumulation", 8), ("dataset_revision", "b" * 40)])
def test_configuration_change_invalidates_old_profile_and_support(field, value):
    data = payload()
    data["training"][field] = value
    got = estimate(request(data))
    assert got.status == "needs_information"
    assert "profile.configuration_checksum" in got.missing
    assert got.components["optimizer_bytes"] is None
    assert got.support == "unknown"


def test_rebound_rank_and_batch_scale_but_accumulation_does_not():
    data = payload()
    original = estimate(request(data))
    data["training"]["modules"][0]["rank"] *= 2
    data["training"]["modules"][1]["rank"] *= 2
    data["training"]["micro_batch"] *= 2
    result = estimate(bind(data))
    assert result.components["adapter_bytes"] == original.components["adapter_bytes"] * 2
    assert result.components["activations_bytes"] == (original.components["activations_bytes"] - 16) * 2 + 16
    data["training"]["gradient_accumulation"] = 16
    accumulated = estimate(bind(data))
    assert accumulated.components == result.components


def test_checkpoint_profile_is_explicit_not_an_automatic_discount():
    data = payload()
    old = estimate(request(data))
    data["training"]["checkpointing"] = True
    assert estimate(request(data)).components["activations_bytes"] is None
    same_coefficients = estimate(bind(data))
    assert same_coefficients.components["activations_bytes"] == old.components["activations_bytes"]
    data["profile"]["activation_bytes_per_token"] = 13
    assert estimate(bind(data)).components["activations_bytes"] < old.components["activations_bytes"]


@pytest.mark.parametrize("field", ["revision", "license", "checksum", "parameters", "metadata_reference"])
def test_missing_model_metadata_never_recommends(field):
    data = payload()
    data["model"][field] = None
    got = estimate(bind(data))
    assert got.status == "needs_information" and not got.recommendable
    assert got.model_revision == data["model"]["revision"]
    assert got.license == data["model"]["license"]


@pytest.mark.parametrize("field", ["optimizer", "checkpointing", "modules", "dataset_revision", "adapter_dtype"])
def test_unknown_training_information(field):
    data = payload()
    data["training"][field] = None
    assert estimate(bind(data)).status == "needs_information"


@pytest.mark.parametrize("field", ["optimizer_bytes_per_parameter", "gradient_bytes_per_parameter",
                                  "activation_bytes_per_token", "extra_weight_bytes", "host_bytes"])
def test_unknown_allocation_is_not_zero(field):
    data = payload()
    data["profile"][field] = None
    got = estimate(request(data))
    assert got.status == "needs_information" and got.pools[0].required_bytes is None


@pytest.mark.parametrize("change", ["workload", "backend_version", "precision", "expiry", "configuration"])
def test_support_evidence_exact_match(change):
    data = payload()
    evidence = data["evidence"][0]
    if change == "workload":
        evidence["workload"] = "inference"
    elif change == "expiry":
        evidence["expires"] = "2026-11-14"
    elif change == "configuration":
        evidence["configuration_checksum"] = "sha256:" + "0" * 64
    else:
        evidence[change] = "different"
    assert estimate(request(data)).status == "needs_information"


@pytest.mark.parametrize("claim,status", [("unsupported", "unsupported"), ("conditional", "needs_information"),
                                         ("unknown", "needs_information")])
def test_non_supported_claims(claim, status):
    data = payload()
    data["evidence"][0]["support"] = claim
    assert estimate(request(data)).status == status


def test_conflicting_support_stays_unknown():
    data = payload()
    other = deepcopy(data["evidence"][0])
    other["support"] = "unsupported"
    data["evidence"].append(other)
    assert estimate(request(data)).support == "unknown"


@pytest.mark.parametrize("field,value", [("weight_dtype", "int4"), ("format", "gguf")])
def test_quantized_or_gguf_not_silently_lora(field, value):
    data = payload()
    data["model"][field] = value
    assert estimate(bind(data)).status == "unsupported"


@pytest.mark.parametrize("field,value", [("bias", "all"), ("modules_to_save", ["lm_head"])])
def test_other_trainable_weights_are_not_omitted(field, value):
    data = payload()
    data["training"][field] = value
    assert estimate(bind(data)).status == "unsupported"


def test_unknown_optimizer_with_profile_still_needs_information():
    data = payload()
    data["training"]["optimizer"] = "unknown"
    assert estimate(bind(data)).status == "needs_information"


@pytest.mark.parametrize("mode", ["empty", "duplicate", "rank"])
def test_invalid_modules(mode):
    data = payload()
    if mode == "empty":
        data["training"]["modules"] = []
    elif mode == "duplicate":
        data["training"]["modules"] *= 2
    else:
        data["training"]["modules"][0]["rank"] = 65
    assert estimate(bind(data)).status == "invalid_request"


@pytest.mark.parametrize("value", [True, -1, "2", 0])
def test_invalid_micro_batch_rejected_by_wire_and_python(value):
    data = payload()
    data["training"]["micro_batch"] = value
    with pytest.raises(ValidationError):
        request(data)
    assert list(Draft202012Validator(Request.model_json_schema()).iter_errors(data))


def test_deterministic_output_and_wire_schemas():
    for name in ("mlx", "cuda"):
        data = payload(name)
        result = estimate(request(data))
        Draft202012Validator(Request.model_json_schema()).validate(data)
        Draft202012Validator(Result.model_json_schema()).validate(result.model_dump(mode="json"))
        assert result.model_dump_json() == estimate(request(data)).model_dump_json()
    for model, filename in ((Request, "rec03-request.json"), (Result, "rec03-result.json")):
        assert json.loads((ROOT / "schemas" / filename).read_text()) == model.model_json_schema()


def test_non_placeholder_still_does_not_claim_execution():
    data = payload()
    data["placeholder"] = False  # caller asserting real inputs, not proof of actual training
    result = estimate(request(data))
    assert result.recommendable and result.execution_validation == "NOT_TESTED"
    assert request(data).as_of == date(2026, 11, 15)


@pytest.mark.parametrize("name,accelerator", [("mlx","apple"),("cuda","nvidia")])
def test_accelerator_positive_controls(name, accelerator):
    data = payload(name)
    data["placeholder"] = False
    result = estimate(bind(data))
    assert data["backend"]["accelerator"] == accelerator
    assert result.status == "fits" and result.recommendable


@pytest.mark.parametrize("name", ["mlx","cuda"])
@pytest.mark.parametrize("accelerator", ["cpu","amd"])
def test_matching_claim_cannot_authorize_wrong_accelerator(name, accelerator):
    data = payload(name)
    data["placeholder"] = False
    data["backend"]["accelerator"] = accelerator
    data["evidence"][0]["accelerator"] = accelerator
    result = estimate(bind(data))
    assert result.status == "unsupported" and not result.recommendable
    assert result.recommended_micro_batch is None


@pytest.mark.parametrize("name", ["mlx","cuda"])
def test_other_gpu_vendor_does_not_cross_training_paths(name):
    data = payload(name)
    data["backend"]["accelerator"] = "nvidia" if name == "mlx" else "apple"
    data["evidence"][0]["accelerator"] = data["backend"]["accelerator"]
    assert estimate(bind(data)).status == "unsupported"


@pytest.mark.parametrize("name", ["mlx","cuda"])
def test_absent_accelerator_is_missing_not_unsupported(name):
    data = payload(name)
    data["backend"]["accelerator"] = None
    result = estimate(bind(data))
    assert result.status == "needs_information"
    assert "backend.accelerator" in result.missing
    assert not result.recommendable


@pytest.mark.parametrize("include_valid", [False, True])
def test_used_and_excluded_support_references(include_valid):
    data = payload()
    template = deepcopy(data["evidence"][0])
    data["evidence"] = []
    changes = [
        ("inference", {"workload":"inference"}, "workload_mismatch"),
        ("expired", {"expires":"2026-11-14","collected":"2026-11-13"}, "expired"),
        ("future", {"collected":"2026-11-16"}, "not_yet_collected"),
        ("wrong-cell", {"backend_version":"different"}, "cell_mismatch"),
        ("wrong-config", {"configuration_checksum":"sha256:" + "0"*64}, "configuration_mismatch"),
        ("invalid-dates", {"expires":"2026-11-13"}, "invalid_date_range"),
    ]
    for label, change, _ in changes:
        data["evidence"].append(template | change | {"reference":"fixture:"+label})
    if include_valid:
        data["evidence"].append(template | {"reference":"fixture:valid"})
    result = estimate(request(data))
    assert result.status == ("fits" if include_valid else "needs_information")
    assert result.support_references == (["fixture:valid"] if include_valid else [])
    assert result.used_evidence_indices == ([6] if include_valid else [])
    assert [(x.input_index,x.reference,x.reason) for x in result.excluded_evidence] == [
        (i,"fixture:"+label,reason) for i,(label,_,reason) in enumerate(changes)]
    assert not set(result.references) & {"fixture:"+label for label,_,_ in changes}
    assert set(result.references) == set(result.support_references + result.estimate_references)


def test_same_url_can_identify_distinct_claims_by_input_index():
    data = payload()
    data["evidence"].append(data["evidence"][0] | {"workload":"inference"})
    result = estimate(request(data))
    assert result.used_evidence_indices == [0]
    assert result.excluded_evidence[0].input_index == 1
    assert result.excluded_evidence[0].reason == "workload_mismatch"
    assert len(result.support_references) == 1


def test_conflicting_active_claims_are_both_used():
    data = payload()
    data["evidence"].append(data["evidence"][0] | {"support":"unsupported","reference":"fixture:conflict"})
    result = estimate(request(data))
    assert result.support == "unknown"
    assert result.used_evidence_indices == [0,1] and result.excluded_evidence == []
    assert "fixture:conflict" in result.support_references


@pytest.mark.parametrize("as_of", ["2026-11-15","2026-11-16"])
def test_evidence_window_endpoints_inclusive(as_of):
    data = payload()
    data["as_of"] = as_of
    result = estimate(request(data))
    assert result.used_evidence_indices == [0] and result.excluded_evidence == []


def test_stale_profile_not_in_estimate_references():
    data = payload()
    data["profile"]["configuration_checksum"] = "sha256:" + "0"*64
    result = estimate(request(data))
    assert data["profile"]["reference"] not in result.estimate_references
    assert data["profile"]["reference"] not in result.references
