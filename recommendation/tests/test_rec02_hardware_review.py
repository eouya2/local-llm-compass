"""Real pinned tensor/KV inputs; synthetic policy is not an execution approval."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest
from test_rec02_memory import payload, run

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / "fixtures/rec02"
MODELS = json.loads((DIRECTORY / "gguf-model-metadata.json").read_text())["models"]
SOURCE = json.loads((DIRECTORY / "MODEL_MATRIX_M5.source.json").read_text())
WEIGHTS = [798801920, 1276487680, 1907462144, 2491323904, 5021827072, 8995793920]
KV_MIB = [224, 224, 144, 288, 288, 320]


def actual_model(index, context=2048):
    raw = payload()
    raw["model"] = deepcopy(MODELS[index])
    raw["configuration"].update(
        os="macos",
        architecture="aarch64",
        backend_version="b12110",
        context_tokens=context,
        prompt_batch_tokens=512,
        precision="Q8_0" if index == 0 else "Q4_K_M",
    )
    raw["profile"].update(
        model_revision=raw["model"]["revision"],
        model_checksum=raw["model"]["checksum"],
        configuration=deepcopy(raw["configuration"]),
        extra_weight_bytes=1,
    )
    raw["hardware"].update(os="macos", architecture="aarch64", topology="unified")
    raw["hardware"]["pools"][0].update(
        kind="shared_system", available_bytes=128 * 2**30
    )
    raw["cell"].update(
        os="macos",
        backend_version="b12110",
        model=raw["model"]["model_id"],
        revision=raw["model"]["revision"],
        license=raw["model"]["license"],
        precision=raw["configuration"]["precision"],
    )
    raw["evidence"][0]["cell"] = deepcopy(raw["cell"])
    # One byte is only a component-isolation control, NOT a sufficient real profile.
    return raw


@pytest.mark.parametrize("index", range(6))
@pytest.mark.parametrize("context", [2048, 8192])
def test_real_tensor_and_kv_components(index, context):
    result = run(actual_model(index, context))
    components = {c.name: c.bytes for c in result.components}
    assert components["weights"] == WEIGHTS[index]
    assert components["kv_cache"] == KV_MIB[index] * (context // 2048) * 2**20
    observed = next(
        m for m in SOURCE["results"] if m["model"] == MODELS[index]["model_id"]
    )
    summary = next(
        r["summary"] for r in observed["runs"] if r["context_tokens"] == context
    )
    assert components["kv_cache"] == int(summary["kv_buffer_mib"] * 2**20)
    assert result.recommendable is False  # placeholder; not a product policy


@pytest.mark.parametrize("index", range(6))
@pytest.mark.parametrize("extra", [None, 0])
def test_arm64_missing_repack_cannot_fit(index, extra):
    raw = actual_model(index)
    raw["profile"]["extra_weight_bytes"] = extra
    assert run(raw).status == "needs_information"


@pytest.mark.parametrize("os", ["macos", "linux"])
def test_unified_cpu_14b_repack_exceeds_11_gib_budget(os):
    raw = actual_model(5)
    for item in [
        raw["configuration"],
        raw["profile"]["configuration"],
        raw["hardware"],
        raw["cell"],
        raw["evidence"][0]["cell"],
    ]:
        item["os"] = os
    raw["hardware"]["pools"][0].update(available_bytes=12 * 2**30, reserved_bytes=2**30)
    # M5 log-derived input; Linux control only tests accounting, not Spark measurement.
    raw["profile"]["extra_weight_bytes"] = (816013 * 2**20 + 99) // 100
    assert run(raw).status == "does_not_fit"


@pytest.mark.parametrize("scope", ["physical_host", "unknown"])
@pytest.mark.parametrize("runner", ["cpu-native", "cuda-worker"])
def test_hw_unusable_scope_is_information_gap(scope, runner):
    raw = payload(runner)
    raw["hardware"]["pools"][0]["scope"] = scope
    assert run(raw).status == "needs_information"


def test_hw_dedicated_vram_wire_value():
    raw = payload("cuda-worker")
    assert raw["hardware"]["pools"][1]["kind"] == "dedicated_vram"
    assert run(raw).status == "fits"


def test_b12110_effective_context_and_sequence_semantics():
    raw = actual_model(0, 3000)
    assert run(raw).status == "needs_information"
    raw = actual_model(0, 3072)
    raw["configuration"]["parallel_sequences"] = 2
    raw["profile"]["configuration"] = deepcopy(raw["configuration"])
    result = run(raw)
    kv = next(c.bytes for c in result.components if c.name == "kv_cache")
    assert kv == 224 * 2**20 * 3  # 3072 each, 6144 total; not CLI ctx=3072


def test_source_scope_and_git_blob():
    fixture = json.loads((DIRECTORY / "m5-reference-errors.json").read_text())
    blob = (DIRECTORY / "MODEL_MATRIX_M5.source.json").read_bytes()
    assert fixture["source_scope"] == SOURCE["scope"]
    assert (
        fixture["source_git_blob"]
        == hashlib.sha1(b"blob " + str(len(blob)).encode() + b"\0" + blob).hexdigest()
    )
