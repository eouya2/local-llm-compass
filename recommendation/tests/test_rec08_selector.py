"""Offline algorithm regression; synthetic data never demonstrates model execution."""
from copy import deepcopy
from datetime import date
import json
from pathlib import Path

from jsonschema import Draft202012Validator
import pytest

from rec06_contract import load_catalog
from rec07_contract import Request
from rec08_selector import (ALGORITHM_REVISION, CatalogSnapshot, ModelIdentity, Option,
                            Target, expand_candidates, matching_platforms, recommend_with_trace)

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = load_catalog(ROOT / "contracts/rec06/catalog.json")
SCHEMA = json.loads((ROOT / "schemas/response.json").read_text())


def data(name="cpu-only"):
    return json.loads((ROOT / f"fixtures/rec08/{name}.json").read_text(encoding="utf-8"))


def select(raw):
    request = Request.model_validate_json(json.dumps(raw["request"]))
    catalog = CatalogSnapshot.model_validate_json(json.dumps(raw["catalog"]))
    result = recommend_with_trace(request, catalog, PLATFORMS)
    Draft202012Validator(SCHEMA).validate(result.response.model_dump(mode="json"))
    return result


@pytest.mark.parametrize("name", ["cpu-only", "m5", "spark", "wsl2"])
def test_frozen_replay_and_public_schema(name):
    raw = data(name)
    result = select(raw)
    assert result.response.model_dump(mode="json") == raw["response"]
    assert result.trace == raw["trace"]
    assert result.response.selected.execution_validation == "NOT_TESTED"
    assert result.response.placeholder


def test_order_independence():
    raw = data()
    original = select(raw)
    raw["request"]["candidate_ids"].reverse()
    raw["catalog"]["candidates"].reverse()
    raw["catalog"]["evidence"].reverse()
    actual = select(raw)
    assert original == actual


@pytest.mark.parametrize("context", [None, "native_host", "vm", "container"])
def test_cpu_context_does_not_block_same_scope_binary(context):
    raw = data("spark")
    raw["catalog"]["target"]["execution_context"] = context
    assert select(raw).response.status == "ready"
    assert raw["catalog"]["target"]["execution_context"] == context


@pytest.mark.parametrize("field", ["available_bytes", "memory_pool_id"])
def test_unknown_memory_is_not_zero(field):
    raw = data()
    raw["request"]["available_bytes"] = None
    if field == "memory_pool_id":
        raw["request"][field] = raw["catalog"]["target"][field] = None
    result = select(raw)
    assert result.response.status == "needs_information"
    assert field in result.response.missing_fields


@pytest.mark.parametrize("budget,status", [(2**30,"ready"), (2**30-1,"no_candidates"), (0,"no_candidates"), (-1,"no_candidates")])
def test_budget_boundaries(budget, status):
    raw = data()
    raw["request"]["available_bytes"] = raw["request"]["reserved_bytes"] + budget
    assert select(raw).response.status == status


@pytest.mark.parametrize("claim,status", [("unknown","needs_information"), ("conditional","needs_information"),
                                         ("unsupported","no_candidates")])
def test_support_states(claim, status):
    raw = data()
    for evidence in raw["catalog"]["evidence"]:
        evidence["claim"] = claim
    assert select(raw).response.status == status


def test_expired_conflicting_and_missing_evidence():
    for mode in ("expired", "conflict", "missing"):
        raw = data()
        if mode == "expired":
            raw["catalog"]["evidence_as_of"] = "2027-01-02"
        elif mode == "missing":
            raw["catalog"]["evidence"] = []
        else:
            other = deepcopy(raw["catalog"]["evidence"])
            for e in other:
                e["claim"] = "unsupported"
            raw["catalog"]["evidence"].extend(other)
        assert select(raw).response.status == "needs_information"


@pytest.mark.parametrize("priority,index", [("memory",0),("quality",1),("context",1),("speed",0)])
def test_priority_rules(priority, index):
    raw = data()
    raw["request"]["priority"] = priority
    result = select(raw)
    expected = raw["catalog"]["candidates"][index]["candidate_id"]
    assert result.response.selected.candidate_id == expected
    assert all(t["score"] is not None for t in result.trace["candidates"])
    if priority == "speed":
        assert any("실측 속도가 아닙니다" in r for r in result.response.selected.reasons)


def test_speed_uses_one_comparison_group_or_cohort_fallback():
    raw = data()
    raw["request"]["priority"] = "speed"
    for i, c in enumerate(raw["catalog"]["candidates"]):
        c["speed"] = dict(tokens_per_second=float(10+i*10), comparison_group="fixture-group", reference="fixture://speed")
    result = select(raw)
    assert result.response.selected.candidate_id == raw["catalog"]["candidates"][1]["candidate_id"]
    assert result.trace["ranking_policy"] == "measured_speed"
    assert any("실측한 생성 속도(tok/s) 순" in r for r in result.response.selected.reasons)
    raw["catalog"]["candidates"][1]["speed"]["comparison_group"] = "other-platform"
    result = select(raw)
    assert result.response.selected.candidate_id == raw["catalog"]["candidates"][0]["candidate_id"]
    assert result.trace["ranking_policy"] == "speed"
    assert any("실측 속도가 아닙니다" in r for r in result.response.selected.reasons)
    raw["catalog"]["candidates"][0]["speed_rank"] = None
    assert select(raw).response.status == "needs_information"


def quality(score, group="fixture-eval-v1"):
    return dict(score=score, comparison_group=group, reference="https://example.test/eval")


def test_measured_quality_reorders_against_quality_rank():
    raw = data()
    raw["request"]["priority"] = "quality"
    a, b = raw["catalog"]["candidates"]
    assert b["quality_rank"] < a["quality_rank"]
    a["quality"], b["quality"] = quality(0.71), quality(0.42)
    result = select(raw)
    assert result.response.selected.candidate_id == a["candidate_id"]
    assert result.trace["ranking_policy"] == "measured_quality"
    assert any("같은 평가 세트에서 실측한 정답률 순" in r for r in result.response.selected.reasons)
    assert not any("실측 품질 점수가 아닙니다" in r for r in result.response.selected.reasons)
    # A measurement does not need the policy rank, and never changes the candidate id.
    a["quality_rank"] = b["quality_rank"] = None
    assert select(raw).response.selected.candidate_id == a["candidate_id"]


@pytest.mark.parametrize("change", ["missing", "mixed_group"])
def test_quality_without_one_comparison_group_falls_back_to_rank(change):
    raw = data()
    raw["request"]["priority"] = "quality"
    a, b = raw["catalog"]["candidates"]
    a["quality"] = quality(0.71)
    if change == "mixed_group":
        b["quality"] = quality(0.42, "other-eval")
    result = select(raw)
    assert result.response.selected.candidate_id == b["candidate_id"]
    assert result.trace["ranking_policy"] == "quality"
    assert any("실측 품질 점수가 아닙니다" in r for r in result.response.selected.reasons)
    b["quality_rank"] = None
    assert select(raw).response.status == "needs_information"


@pytest.mark.parametrize("priority", ["speed", "quality"])
def test_estimated_values_rank_with_measured_ones_and_say_so(priority):
    raw = data()
    raw["request"]["priority"] = priority
    a, b = raw["catalog"]["candidates"]
    field, value = ("speed", "tokens_per_second") if priority == "speed" else ("quality", "score")
    group = "fixture-group"
    a[field] = {value: 0.9 if priority == "quality" else 90.0, "comparison_group": group,
                "reference": "https://example.test/fit", "estimated": True}
    b[field] = {value: 0.5 if priority == "quality" else 50.0, "comparison_group": group,
                "reference": "https://example.test/measured"}
    a["memory"]["estimated"] = True
    result = select(raw)
    selected, alternative = result.response.selected, result.response.alternatives[0]
    # Same unit, same group: one ranking, estimate first because it is larger.
    assert selected.candidate_id == a["candidate_id"]
    assert result.trace["ranking_policy"] == "measured_" + priority
    mixed = "실측·추정 생성 속도(tok/s) 순" if priority == "speed" else "실측·추정 정답률 순"
    assert all(any(mixed in r for r in choice.reasons) for choice in (selected, alternative))
    assert any("추정식의 추정값" in r for r in selected.reasons)
    assert sum("추정값입니다." in r for r in selected.reasons) == 3  # memory, ranking, own value
    assert not any("추정식의 추정값" in r for r in alternative.reasons)
    # An estimate never changes the candidate id; without one, the measured wording is unchanged.
    del a[field]["estimated"], a["memory"]["estimated"]
    plain = select(raw)
    assert plain.response.selected.candidate_id == a["candidate_id"]
    assert not any("추정" in r and "추정 메모리" not in r for r in plain.response.selected.reasons)


def option_of(candidate, **changes):
    fields = {k: v for k, v in candidate.items() if k in Option.model_fields} | changes
    return Option.model_validate_json(json.dumps(fields))


def test_measurements_do_not_change_candidate_ids():
    candidate = data()["catalog"]["candidates"][0]
    model = ModelIdentity.model_validate_json(json.dumps(candidate["model"]))
    plain, = expand_candidates(model, [option_of(candidate)])
    measured, = expand_candidates(model, [option_of(candidate, quality=quality(0.5), speed=dict(
        tokens_per_second=12.5, comparison_group="g", reference="r"))])
    assert plain.candidate_id == measured.candidate_id == candidate["candidate_id"]


def test_quality_score_bounds():
    candidate = data()["catalog"]["candidates"][0]
    for score in (0.0, 1.0):
        assert option_of(candidate, quality=quality(score)).quality.score == score
    for score in (-0.01, 1.01, float("nan")):
        with pytest.raises(ValueError):
            option_of(candidate, quality=quality(score))


def test_tie_break_install_memory_identifier():
    raw = data()
    raw["request"]["priority"] = "quality"
    a, b = raw["catalog"]["candidates"]
    a["quality_rank"] = b["quality_rank"] = 1
    a["install_items"], b["install_items"] = 2, 1
    assert select(raw).response.selected.candidate_id == b["candidate_id"]
    a["install_items"] = 1
    assert select(raw).response.selected.candidate_id == a["candidate_id"]
    b["memory"]["bytes"] = a["memory"]["bytes"]
    assert select(raw).response.selected.candidate_id == min(a["candidate_id"], b["candidate_id"])


@pytest.mark.parametrize("change", ["inactive", "inaccessible", "placeholder", "failed", "context", "foreign_target"])
def test_hard_rejection_and_alternative_isolation(change):
    raw = data()
    a, b = raw["catalog"]["candidates"]
    if change in ("inactive", "inaccessible"):
        a["model"]["active" if change == "inactive" else "accessible"] = False
    elif change == "placeholder":
        raw["request"]["placeholder"] = False
        raw["catalog"]["placeholder"] = False
        b["model"]["placeholder"] = False
    elif change == "failed":
        a["execution_validation"] = "FAILED"
    elif change == "context":
        a["context_tokens"] = 128
    else:
        a["runner"], a["backend"], a["platform_id"] = "cuda-worker", "pytorch", "nvidia-linux"
    result = select(raw)
    assert result.response.selected.candidate_id == b["candidate_id"]
    assert result.response.alternatives == []
    assert next(t for t in result.trace["candidates"] if t["candidate_id"] == a["candidate_id"])["disposition"] == "excluded"


@pytest.mark.parametrize("field", ["revision", "license"])
def test_missing_model_metadata(field):
    raw = data()
    for c in raw["catalog"]["candidates"]:
        c["model"][field] = None
    assert select(raw).response.status == "needs_information"


def test_missing_estimates_and_platform_conditions():
    for field, value in (("memory",None), ("platform_conditions",{})):
        raw = data()
        for c in raw["catalog"]["candidates"]:
            c[field] = value
        assert select(raw).response.status == "needs_information"


@pytest.mark.parametrize("limit,status", [(None,"needs_information"),(128,"no_candidates"),(8192,"ready")])
def test_model_context_limit(limit,status):
    raw = data()
    for candidate in raw["catalog"]["candidates"]:
        candidate["model"]["max_context_tokens"] = limit
    assert select(raw).response.status == status


@pytest.mark.parametrize("field", ["report_id", "runtime_id", "device_id", "memory_pool_id"])
def test_request_target_must_match(field):
    raw = data()
    raw["catalog"]["target"][field] = "other"
    assert select(raw).response.status == "invalid_request"


def test_revision_duplicate_and_unknown_candidate_rejection():
    for field in ("algorithm_revision", "catalog_revision", "duplicate", "absent"):
        raw = data()
        if field in ("duplicate", "absent"):
            raw["request"]["candidate_ids"].append(raw["request"]["candidate_ids"][0] if field == "duplicate" else "absent")
        else:
            raw["request"][field] = "f"*40
        assert select(raw).response.status == "invalid_request"


def test_synthetic_catalog_cannot_be_promoted_by_request_flag():
    raw = data()
    raw["request"]["placeholder"] = False
    assert select(raw).response.status == "invalid_request"


def test_failed_conditions_are_not_overridden_by_supported_model_evidence():
    raw = data("m5")
    for c in raw["catalog"]["candidates"]:
        c["platform_conditions"] = {"unrelated condition": ["fixture://irrelevant"]}
    assert select(raw).response.status == "needs_information"


def test_gpu_limit_unknown_zero_and_pool_budget():
    raw = data("m5")
    raw["request"].update(device_id="gpu",addressable_memory_limit_bytes=2**30)
    raw["catalog"]["target"].update(device_id="gpu",runtime_backend="metal",execution_context="native_host",
                                      gpu_vendor="apple",device_kind="soc")
    row = next(r for r in PLATFORMS.rows if r.platform_id == "apple-metal" and r.workload == "inference")
    for c, e in zip(raw["catalog"]["candidates"],raw["catalog"]["evidence"]):
        c.update(runner="mlx-native",backend="mlx",accelerator="apple-silicon",platform_id="apple-metal",
                 platform_conditions={s:["fixture://conditions"] for s in row.conditions})
        e["cell"].update(runner="mlx-native",backend="mlx",accelerator="apple-silicon")
    result = select(raw)
    assert result.trace["budget_bytes"] == 2**30
    assert result.response.status == "ready" and not result.response.alternatives
    raw["request"]["addressable_memory_limit_bytes"] = 0
    assert select(raw).response.status == "no_candidates"
    raw["request"]["addressable_memory_limit_bytes"] = None
    assert select(raw).response.status == "needs_information"


def test_backend_name_keeps_evidence_isolated():
    raw = data()
    for evidence in raw["catalog"]["evidence"]:
        evidence["cell"]["backend"] = "different-backend"
    assert select(raw).response.status == "needs_information"


def test_gpu_profile_never_infers_identity_or_maps_amd_to_cuda():
    target = Target(report_id="r",runtime_id="rt",device_id="gpu",memory_pool_id="p",
                    os="linux",architecture="aarch64",execution_context="native_host",
                    runtime_backend="cuda",gpu_vendor="nvidia",device_kind="discrete")
    assert matching_platforms(PLATFORMS, target) == []  # Jetson != Spark
    target = target.model_copy(update={"verified_platform":"dgx-spark"})
    assert matching_platforms(PLATFORMS, target) == ["nvidia-spark"]
    assert matching_platforms(PLATFORMS, target.model_copy(update={"execution_context":None})) == []
    assert matching_platforms(PLATFORMS, target.model_copy(update={"gpu_vendor":"amd"})) == []


@pytest.mark.parametrize("workload", ["lora", "qlora"])
def test_training_options_preserve_rank_and_dataset_and_use_exact_task_evidence(workload):
    raw = data("m5")
    raw["request"].update(workload=workload,dataset_revision="d"*40,device_id="gpu",
                          addressable_memory_limit_bytes=4*2**30)
    raw["catalog"]["target"].update(device_id="gpu",runtime_backend="metal",execution_context="native_host",
                                      gpu_vendor="apple",device_kind="soc")
    row = next(r for r in PLATFORMS.rows if r.platform_id == "apple-metal" and r.workload == workload)
    for c, e in zip(raw["catalog"]["candidates"],raw["catalog"]["evidence"]):
        c.update(workload=workload,runner="mlx-native",backend="mlx",accelerator="apple-silicon",
                 platform_id="apple-metal",training=dict(dataset_revision="d"*40,lora_rank=8,
                                                         num_layers=8,iters=120,max_seq_length=512),
                 platform_conditions={s:["fixture://conditions"] for s in row.conditions})
        e["cell"].update(task=workload,runner="mlx-native",backend="mlx",accelerator="apple-silicon")
    result = select(raw)
    assert result.response.status == "ready"
    assert result.response.selected.training.lora_rank == 8
    assert result.response.selected.execution_validation == "NOT_TESTED"
    raw["request"]["dataset_revision"] = None
    assert select(raw).response.status == "needs_information"


def test_expansion_is_deterministic_and_binds_config():
    raw = data()["catalog"]["candidates"][0]
    model = ModelIdentity.model_validate(raw["model"])
    option = Option.model_validate_json(json.dumps({k:v for k,v in raw.items()
        if k not in {"model","candidate_id","execution_validation"}}))
    larger = option.model_copy(update={"context_tokens":8192})
    assert expand_candidates(model,[option,larger]) == expand_candidates(model,[larger,option])
    assert len(expand_candidates(model,[option,option])) == 1
    assert len(expand_candidates(model,[option,larger])) == 2


def test_expiry_boundary_is_an_explicit_replay_input():
    raw = data()
    raw["catalog"]["evidence_as_of"] = "2027-01-01"
    assert select(raw).response.status == "ready"
    assert CatalogSnapshot.model_validate_json(json.dumps(raw["catalog"])).evidence_as_of == date(2027,1,1)
    assert raw["request"]["algorithm_revision"] == ALGORITHM_REVISION


def gpu_fixture(platform_id, runner, backend, accelerator, target):
    raw = data("m5")
    raw["request"].update(device_id="gpu-0", addressable_memory_limit_bytes=8*2**30)
    raw["catalog"]["target"].update(device_id="gpu-0", **target)
    row = next(r for r in PLATFORMS.rows if r.platform_id == platform_id and r.workload == "inference"
               and r.backend == backend)
    for c, e in zip(raw["catalog"]["candidates"], raw["catalog"]["evidence"]):
        c.update(runner=runner, backend=backend, accelerator=accelerator, platform_id=platform_id,
                 os=target.get("os", c["os"]), platform_conditions={s: ["fixture://conditions"] for s in row.conditions})
        e["cell"].update(runner=runner, backend=backend, accelerator=accelerator, os=c["os"])
    return raw


def test_llamacpp_metal_runner_is_selected_on_apple_metal():
    target = dict(runtime_backend="metal", execution_context="native_host", gpu_vendor="apple", device_kind="soc")
    result = select(gpu_fixture("apple-metal", "metal-native", "llama.cpp", "metal", target))
    assert result.response.status == "ready"
    assert {c.runner for c in (result.response.selected, *result.response.alternatives)} == {"metal-native"}
    # The MLX row does not admit the llama.cpp Metal runner and vice versa.
    mismatched = gpu_fixture("apple-metal", "metal-native", "llama.cpp", "metal", target)
    for c, e in zip(mismatched["catalog"]["candidates"], mismatched["catalog"]["evidence"]):
        c["runner"] = e["cell"]["runner"] = "mlx-native"
    assert select(mismatched).response.status == "no_candidates"


def test_spark_cuda_requires_verified_platform():
    target = dict(runtime_backend="cuda", execution_context="native_host", gpu_vendor="nvidia",
                  verified_platform="dgx-spark", os="linux", architecture="aarch64")
    raw = gpu_fixture("nvidia-spark", "cuda-worker", "llama.cpp", "cuda", target)
    assert select(raw).response.status == "ready"
    raw["catalog"]["target"]["verified_platform"] = None
    assert select(raw).response.status == "needs_information"  # target.platform_support
