"""QLoRA-specific arithmetic and isolation, using explicitly unmeasured fixtures."""
from copy import deepcopy
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from pydantic import ValidationError
import pytest

from rec04_qlora_memory import Request, Result, configuration_checksum, estimate

ROOT = Path(__file__).resolve().parents[1]


def payload(name="cuda-4bit"):
    return json.loads((ROOT / f"fixtures/rec04/{name}.json").read_text(encoding="utf-8"))


def parse(data):
    return Request.model_validate_json(json.dumps(data))


def bind(data):
    """Synthetic test author explicitly supplies new policy/evidence for modified configuration."""
    digest = configuration_checksum(parse(data))
    if data["allocation"]:
        data["allocation"]["configuration_checksum"] = digest
    for claim in data["support_claims"]:
        claim["configuration_checksum"] = digest
    return parse(data)


@pytest.mark.parametrize("name,packed,metadata", [("cuda-4bit",128,168),("cuda-8bit",256,160),
                                                 ("mlx-4bit",128,160),("mlx-8bit",256,160)])
def test_components_independently_calculated(name, packed, metadata):
    got = estimate(parse(payload(name)))
    expected = dict(packed_weights=packed, quant_metadata=metadata, unquantized_weights=144,
                    adapter=144, gradients=288, optimizer=576, master_weights=288,
                    dequant_buffer=4096, extra_weights=256, runtime=1024, host=2048, activations=1408)
    assert {k: got.components_bytes[k] for k in expected} == expected
    assert got.adapter_parameters == 72 and got.status == "fits"
    subtotal = sum(expected.values()) - (2048 if name.startswith("cuda") else 0)
    assert got.pools[0].required_bytes == (subtotal * 12 + 9) // 10
    assert got.execution_validation == "NOT_TESTED" and not got.recommendable
    if name.startswith("cuda"):
        assert got.path == "nvidia_bitsandbytes_qlora"
        assert got.pools[1].required_bytes == 2458
    else:
        assert got.path == "apple_quantized_lora" and len(got.pools) == 1


@pytest.mark.parametrize("bits,padded,expected", [(4,False,33),(4,True,64),(8,False,65),(8,True,128)])
def test_partial_block_packing(bits, padded, expected):
    data = payload("mlx-4bit")
    for tensor in data["model"]["tensors"]:
        tensor.update(bits=bits, pad_last_block=padded)
    assert estimate(bind(data)).components_bytes["packed_weights"] == expected * 2


@pytest.mark.parametrize("field", ["scale_bytes","zero_bytes","codebook_bytes","nested_metadata_bytes"])
def test_unknown_quant_metadata_is_not_free(field):
    data = payload()
    data["model"]["tensors"][0][field] = None
    got = estimate(bind(data))
    assert got.status == "needs_information" and got.components_bytes["quant_metadata"] is None
    assert got.pools[0].required_bytes is None


@pytest.mark.parametrize("fixture,scheme,flag,sizes,status", [
    ("cuda-4bit", "nf4", False, [0, 4], "invalid_request"),
    ("cuda-4bit", "fp4", False, [0, 0], "fits"),
    ("cuda-4bit", "nf4", True, [0, 4], "fits"),
    ("cuda-4bit", "fp4", True, [0, 0], "invalid_request"),
    ("cuda-4bit", "nf4", True, [0, None], "needs_information"),
    ("cuda-4bit", "nf4", None, [0, 4], "needs_information"),
    ("cuda-8bit", "int8", True, [0, 0], "invalid_request"),
    ("cuda-8bit", "int8", False, [4, None], "invalid_request"),
    ("mlx-4bit", "mlx-affine", False, [0, 4], "invalid_request"),
    ("mlx-8bit", "mlx-affine", True, [0, 0], "invalid_request"),
    ("mlx-4bit", "mlx-affine", False, [0, None], "needs_information"),
])
def test_nested_metadata_consistency(fixture, scheme, flag, sizes, status):
    data = payload(fixture)
    data["placeholder"] = False
    data["model"].update(quantization=scheme, double_quantization=flag)
    for tensor, size in zip(data["model"]["tensors"], sizes, strict=True):
        tensor["nested_metadata_bytes"] = size
    got = estimate(bind(data))
    assert got.status == status
    assert got.recommendable == (status == "fits")
    if status == "fits":
        assert got.components_bytes["quant_metadata"] == 160 + sum(sizes)


def test_allocation_provenance_follows_configuration_binding():
    data = payload()
    policy = data["allocation"]
    applied = estimate(parse(data))
    assert applied.rejected_allocation is None
    assert applied.policy_revision == policy["policy_revision"]
    assert policy["reference"] in applied.estimate_references
    assert set(policy["assumptions"]) <= set(applied.assumptions)
    data["training"]["sequence_length"] += 1
    stale = estimate(parse(data))
    assert stale.status == "needs_information"
    assert stale.rejected_allocation.model_dump() == {
        "policy_revision": policy["policy_revision"], "reference": policy["reference"],
        "reason": "configuration_checksum_mismatch"}
    data["allocation"] = None
    absent = estimate(parse(data))
    assert absent.rejected_allocation is None
    assert stale.policy_revision is absent.policy_revision is None
    assert stale.estimate_references == absent.estimate_references == [data["model"]["metadata_reference"]]
    assert stale.assumptions == absent.assumptions
    assert stale.components_bytes == absent.components_bytes
    assert stale.components_bytes["dequant_buffer"] is None


@pytest.mark.parametrize("field", ["dequant_buffer_bytes","extra_weight_bytes","host_bytes",
                                  "optimizer_bytes_per_parameter","activation_linear_bytes"])
def test_unknown_training_overhead(field):
    data = payload()
    data["allocation"][field] = None
    got = estimate(parse(data))
    assert got.status == "needs_information" and not got.recommendable


def test_dequant_is_counted_and_not_replaced_by_storage_size():
    data = payload()
    before = estimate(parse(data))
    data["allocation"]["dequant_buffer_bytes"] += 1000
    after = estimate(parse(data))
    assert after.pools[0].required_bytes - before.pools[0].required_bytes == 1200


@pytest.mark.parametrize("field,value", [("sequence_length",32),("micro_batch",4),("checkpointing",True),
                                       ("compute_dtype","float32"),("paged_optimizer",True),
                                       ("dataset_revision","e"*40)])
def test_configuration_change_does_not_reuse_allocation_or_support(field,value):
    data = payload()
    data["training"][field] = value
    got = estimate(parse(data))
    assert got.status == "needs_information" and got.support == "unknown"
    assert got.components_bytes["dequant_buffer"] is None


@pytest.mark.parametrize("field", ["driver_version","backend_version","training_library_version",
                                  "quantization_library_version","gpu_architecture"])
def test_environment_binding_and_unknown(field):
    data = payload()
    data["environment"][field] = "different"
    assert estimate(parse(data)).status == "needs_information"
    data["environment"][field] = None
    assert estimate(bind(data)).status == "needs_information"


def test_rank_batch_activation_and_accumulation():
    data = payload()
    old = estimate(parse(data))
    for target in data["training"]["targets"]:
        target["rank"] = 4
    data["training"]["micro_batch"] = 4
    new = estimate(bind(data))
    assert new.components_bytes["adapter"] == 2 * old.components_bytes["adapter"]
    assert new.components_bytes["activations"] == 2 * (old.components_bytes["activations"] - 64) + 64
    data["training"]["gradient_accumulation"] = 8
    assert estimate(bind(data)).components_bytes == new.components_bytes


def test_sequence_quadratic_term_is_present():
    data = payload()
    data["training"]["sequence_length"] = 32
    assert estimate(bind(data)).components_bytes["activations"] == 64 + 2 * (10*32 + 2*32**2)


@pytest.mark.parametrize("kind", ["inference","lora"])
def test_other_workloads_cannot_authorize_qlora(kind):
    data = payload()
    data["support_claims"][0]["workload"] = kind
    got = estimate(parse(data))
    assert got.status == "needs_information" and got.support_references == []


@pytest.mark.parametrize("verdict,status", [("unsupported","unsupported"),("conditional","needs_information"),
                                           ("unknown","needs_information")])
def test_backend_verdict_not_overridden_by_large_memory(verdict,status):
    data = payload()
    data["support_claims"][0]["verdict"] = verdict
    data["hardware"]["target_pool"]["available_bytes"] = 10**15
    assert estimate(parse(data)).status == status


def test_expired_and_conflicting_support():
    data = payload()
    data["support_claims"][0]["expires"] = "2026-11-14"
    assert estimate(parse(data)).support == "unknown"
    data = payload()
    other = deepcopy(data["support_claims"][0])
    other["verdict"] = "unsupported"
    data["support_claims"].append(other)
    assert estimate(parse(data)).support == "unknown"


def test_cross_backend_claim_not_reused():
    data = payload("mlx-4bit")
    data["support_claims"] = payload("cuda-4bit")["support_claims"]
    assert estimate(parse(data)).status == "needs_information"


@pytest.mark.parametrize("name", ["cuda-4bit","mlx-4bit"])
@pytest.mark.parametrize("delta,status", [(-1,"does_not_fit"),(0,"fits"),(1,"fits")])
def test_exact_byte_budget(name,delta,status):
    data = payload(name)
    need = estimate(parse(data)).pools[0].required_bytes
    data["hardware"]["addressable_limit_bytes"] = need + delta
    assert estimate(parse(data)).status == status


@pytest.mark.parametrize("limit,status", [(None,"needs_information"),(0,"does_not_fit")])
def test_unknown_not_unlimited(limit,status):
    data = payload()
    data["hardware"]["addressable_limit_bytes"] = limit
    got = estimate(parse(data))
    assert got.status == status and got.pools[0].budget_bytes == limit


def test_negative_budget_is_preserved():
    data = payload()
    data["hardware"]["target_pool"].update(available_bytes=1,reserved_bytes=2)
    got = estimate(parse(data))
    assert got.status == "does_not_fit" and got.pools[0].budget_bytes == -1


def test_host_oom_and_duplicate_pool():
    data = payload()
    data["hardware"]["host_pool"].update(available_bytes=2457,reserved_bytes=0)
    got = estimate(parse(data))
    assert got.status == "does_not_fit" and got.pools[0].headroom_bytes > 0
    data["hardware"]["host_pool"]["id"] = data["hardware"]["target_pool"]["id"]
    assert estimate(parse(data)).status == "invalid_request"


@pytest.mark.parametrize("scope", ["physical_host","unknown"])
def test_unresolved_scope(scope):
    data = payload()
    data["hardware"]["target_pool"]["scope"] = scope
    assert estimate(parse(data)).status == "needs_information"


@pytest.mark.parametrize("field", ["available_bytes","reserved_bytes"])
def test_unknown_budget(field):
    data = payload()
    data["hardware"]["target_pool"][field] = None
    assert estimate(parse(data)).status == "needs_information"


@pytest.mark.parametrize("field", ["revision","license","checksum","metadata_reference","tensors"])
def test_missing_metadata_never_recommends(field):
    data = payload()
    data["model"][field] = None
    got = estimate(bind(data))
    assert got.status == "needs_information" and not got.recommendable


@pytest.mark.parametrize("mutation", ["tensor_duplicate","target_duplicate","count","scheme_bits","rank"])
def test_invalid_dimensions(mutation):
    data = payload()
    if mutation == "tensor_duplicate":
        data["model"]["tensors"] *= 2
    elif mutation == "target_duplicate":
        data["training"]["targets"] *= 2
    elif mutation == "count":
        data["model"]["total_parameters"] += 1
    elif mutation == "scheme_bits":
        data["model"]["tensors"][0]["bits"] = 8
    else:
        data["training"]["targets"][0]["rank"] = 6
    assert estimate(bind(data)).status == "invalid_request"


@pytest.mark.parametrize("mutation", ["gguf","mlx_nf4","mlx_paged","cuda_macos","offload","bias"])
def test_explicitly_out_of_scope_paths(mutation):
    data = payload("mlx-4bit" if mutation.startswith("mlx") else "cuda-4bit")
    if mutation == "gguf":
        data["model"]["format"] = "gguf"
    elif mutation == "mlx_nf4":
        data["model"]["quantization"] = "nf4"
    elif mutation == "mlx_paged":
        data["training"]["paged_optimizer"] = True
    elif mutation == "cuda_macos":
        data["environment"]["os"] = "macos"
    elif mutation == "offload":
        data["training"]["cpu_offload"] = True
    else:
        data["training"]["bias"] = "all"
    assert estimate(bind(data)).status == "unsupported"


@pytest.mark.parametrize("field", ["optimizer","checkpointing","paged_optimizer","cpu_offload"])
def test_unknown_training_not_unsupported(field):
    data = payload()
    data["training"][field] = None
    assert estimate(bind(data)).status == "needs_information"


def test_paging_does_not_assume_state_disappears():
    data = payload()
    before = estimate(parse(data))
    data["training"]["paged_optimizer"] = True
    after = estimate(bind(data))
    assert after.components_bytes == before.components_bytes
    assert len(after.pools) == 2


@pytest.mark.parametrize("value", [True,0,-1,"16"])
def test_numeric_validation(value):
    data = payload()
    data["training"]["sequence_length"] = value
    with pytest.raises(ValidationError):
        parse(data)
    assert list(Draft202012Validator(Request.model_json_schema()).iter_errors(data))


def test_wire_schemas_and_deterministic_results():
    for name in ("cuda-4bit","cuda-8bit","mlx-4bit","mlx-8bit"):
        data = payload(name)
        got = estimate(parse(data))
        assert got.model_dump_json() == estimate(parse(data)).model_dump_json()
        Draft202012Validator(Request.model_json_schema()).validate(data)
        Draft202012Validator(Result.model_json_schema()).validate(got.model_dump(mode="json"))
        assert got.support_references != got.estimate_references
    for cls,name in ((Request,"request"),(Result,"result")):
        assert json.loads((ROOT/f"schemas/rec04-{name}.json").read_text()) == cls.model_json_schema()


def test_non_placeholder_is_not_execution_success():
    data = payload()
    data["placeholder"] = False
    got = estimate(parse(data))
    assert got.recommendable and got.execution_validation == "NOT_TESTED"
