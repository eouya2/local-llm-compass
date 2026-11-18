"""HF discovery (HF_PLAN C6/C7) offline: recorded HF API responses, synthetic file bytes, no network."""
import importlib.util
import json
import struct

import httpx2
from huggingface_hub.hf_api import ModelInfo
import pytest

from catalog_seed import load_demo_models
from contract import ROOT
import hf_fixtures as hf
from hf_fixtures import FakeHub, gguf, serving
import model_discovery as d
import model_manifests
import models as m

NOW = "2026-11-15T03:00:00Z"
DEMO = {record["model_id"]: record for record in load_demo_models()}
GGUF_POLICY = hf.policy(publishers={"gguf": ["Qwen", "unsloth"], "mlx": ["mlx-community"]})
QWEN3_06 = {"parameters": 751632384, "layers": 28, "heads": 16}
QWEN3_17 = {"parameters": 2031739904, "layers": 28, "heads": 16}
QWEN3_4 = {"parameters": 4022468096, "layers": 36, "heads": 32}
QWEN3_8 = {"parameters": 8190735360, "layers": 36, "heads": 32}
QWEN3_14 = {"parameters": 14768307200, "layers": 40, "heads": 40}
CODER = {"architecture": "qwen3moe", "parameters": 30532122624, "layers": 48, "heads": 32, "kv_heads": 4,
         "extra": {"qwen3moe.expert_count": 128, "qwen3moe.expert_used_count": 8}}


def gguf_hub():
    """Recorded Qwen/unsloth qwen3 search, with a synthetic header behind every file it may read."""
    hub = FakeHub()
    hub.files = {
        ("Qwen/Qwen3-8B-GGUF", "Qwen3-8B-Q4_K_M.gguf"): gguf(**QWEN3_8),
        ("Qwen/Qwen3-4B-GGUF", "Qwen3-4B-Q4_K_M.gguf"): gguf(**QWEN3_4),
        ("Qwen/Qwen3-14B-GGUF", "Qwen3-14B-Q4_K_M.gguf"): gguf(**QWEN3_14),
        ("Qwen/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q8_0.gguf"): gguf(**QWEN3_06),
        ("unsloth/Qwen3-4B-GGUF", "Qwen3-4B-Q4_K_M.gguf"): gguf(**QWEN3_4),
        ("unsloth/Qwen3-1.7B-GGUF", "Qwen3-1.7B-Q4_K_M.gguf"): gguf(**QWEN3_17),
        ("unsloth/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_K_M.gguf"): gguf(**QWEN3_06),
        ("unsloth/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q8_0.gguf"): gguf(**QWEN3_06),
        ("unsloth/Qwen3-Coder-30B-A3B-Instruct-GGUF", "Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf"): gguf(**CODER),
    }
    return hub


def evaluate(repo, hub, model_format="gguf", policy=GGUF_POLICY):
    with serving(hub):
        return d.evaluate(d.Hub(), policy, model_format, repo, NOW)


def excluded(repo, hub, model_format="gguf"):
    outcome = evaluate(repo, hub, model_format)
    assert "excluded" in outcome, outcome
    return outcome["excluded"]


# ---------------------------------------------------------------- policy

def test_policy_file_names_publishers_licenses_and_pinned_runtime_architectures():
    policy = d.load_policy(ROOT.parent / "config/model-discovery.json")
    assert policy.publishers["gguf"] == ["ggml-org", "Qwen", "unsloth", "bartowski", "lmstudio-community", "google",
                                         "microsoft", "mistralai", "ibm-granite", "HuggingFaceTB", "deepseek-ai"]
    assert policy.publishers["mlx"] == ["mlx-community", "lmstudio-community"]
    assert policy.licenses == ["apache-2.0", "mit", "bsd-2-clause", "bsd-3-clause"]
    assert policy.max_artifact_bytes == 48 * 1024 ** 3
    gguf_runtime, mlx_runtime = policy.runtimes["gguf"], policy.runtimes["mlx"]
    assert (gguf_runtime.name, gguf_runtime.version, mlx_runtime.name, mlx_runtime.version) == (
        "llama.cpp", "b12110", "mlx-lm", "0.32.2")
    assert all(gguf_runtime.source_revision in url for url in gguf_runtime.references)
    assert all(mlx_runtime.source_revision in url for url in mlx_runtime.references)
    assert {"qwen3", "llama", "gemma3"} <= set(gguf_runtime.architectures)
    assert {"qwen3", "llama", "mistral"} <= set(mlx_runtime.architectures)
    assert "qwen3moe" in gguf_runtime.moe_architectures and "qwen3_moe" in mlx_runtime.moe_architectures
    assert {"mamba", "rwkv7"} <= set(gguf_runtime.excluded_architectures["recurrent"])
    assert "qwen3next" in gguf_runtime.excluded_architectures["hybrid"]
    assert "qwen3_next" in mlx_runtime.excluded_architectures["recurrent_or_hybrid"]
    assert "bert" in gguf_runtime.excluded_architectures["non_generative"]


def test_policy_is_refused_when_lists_overlap_or_file_is_missing(tmp_path):
    raw = json.loads((ROOT.parent / "config/model-discovery.json").read_text(encoding="utf-8"))
    raw["runtimes"]["gguf"]["moe_architectures"].append("qwen3")
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    for candidate in (path, tmp_path / "missing.json"):
        with pytest.raises(ValueError):
            d.load_policy(candidate)


LLAMA_SOURCE = """
static const std::map<llm_arch, const char *> LLM_ARCH_NAMES = {
    { LLM_ARCH_LLAMA,            "llama"            },
    { LLM_ARCH_QWEN3,            "qwen3"            },
    { LLM_ARCH_QWEN3MOE,         "qwen3moe"         },
    { LLM_ARCH_MAMBA,            "mamba"            },
    { LLM_ARCH_JAMBA,            "jamba"            },
    { LLM_ARCH_LLADA,            "llada"            },
    { LLM_ARCH_BERT,             "bert"             },
    { LLM_ARCH_UNKNOWN,          "(unknown)"        },
};
bool llm_arch_is_recurrent(const llm_arch & arch) {
    switch (arch) {
        case LLM_ARCH_MAMBA:
            return true;
        default:
            return false;
    }
}
bool llm_arch_is_hybrid(const llm_arch & arch) {
    switch (arch) {
        case LLM_ARCH_JAMBA:
            return true;
        default:
            return false;
    }
}
bool llm_arch_is_diffusion(const llm_arch & arch) {
    switch (arch) {
        case LLM_ARCH_LLADA:
            return true;
        default:
            return false;
    }
}
"""


def test_derive_rebuilds_architecture_lists_from_pinned_sources(tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    (models / "llama.py").write_text("class Model(nn.Module):\n    pass\n")
    (models / "qwen3.py").write_text("class Model(nn.Module):\n    pass\n")
    (models / "mamba.py").write_text("from .cache import MambaCache\nclass Model(nn.Module):\n    pass\n")
    (models / "mixtral.py").write_text("class Model(nn.Module):\n    pass\n")
    (models / "cache.py").write_text("class ArraysCache:\n    pass\n")
    utils = tmp_path / "utils.py"
    utils.write_text('MODEL_REMAPPING = {\n    "mistral": "llama",\n    "falcon_mamba": "mamba",\n}\n')
    llama = tmp_path / "llama-arch.cpp"
    llama.write_text(LLAMA_SOURCE)
    policy_path = tmp_path / "policy.json"
    raw = json.loads((ROOT.parent / "config/model-discovery.json").read_text(encoding="utf-8"))
    raw["runtimes"]["gguf"] |= {"moe_architectures": ["qwen3moe"], "excluded_architectures": {"non_generative": ["bert"]}}
    raw["runtimes"]["mlx"] |= {"moe_architectures": ["mixtral"], "excluded_architectures": {"non_generative": []}}
    policy_path.write_text(json.dumps(raw), encoding="utf-8")
    d.derive(policy_path, llama, models, utils)
    derived = json.loads(policy_path.read_text(encoding="utf-8"))["runtimes"]
    assert derived["gguf"]["architectures"] == ["llama", "qwen3"]
    assert derived["gguf"]["excluded_architectures"] == {
        "non_generative": ["bert"], "recurrent": ["mamba"], "hybrid": ["jamba"], "diffusion": ["llada"]}
    assert derived["mlx"]["architectures"] == ["llama", "mistral", "qwen3"]
    assert derived["mlx"]["excluded_architectures"] == {"non_generative": [],
                                                        "recurrent_or_hybrid": ["falcon_mamba", "mamba"]}
    raw["runtimes"]["gguf"]["moe_architectures"] = ["not-in-source"]
    policy_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError):
        d.derive(policy_path, llama, models, utils)


# ---------------------------------------------------------------- GGUF header parsing

def reader(raw, first=d.FIRST_CHUNK, cap=d.HEADER_CAP, calls=None):
    def fetch(start, end):
        if calls is not None:
            calls.append((start, end))
        return raw[start:end + 1]
    return d.Ranged(fetch, first, cap)


def test_gguf_header_metadata_parameters_and_growing_range_reads():
    raw = gguf(**QWEN3_8, vocabulary=5000)
    calls = []
    metadata, parameters = d.parse_gguf(reader(raw, first=64, calls=calls))
    assert parameters == QWEN3_8["parameters"]
    assert len(calls) > 3 and calls[0] == (0, 63) and all(end - start < 2 * len(raw) for start, end in calls)
    family, shape, experts, recurrent, template = d.gguf_shape(metadata)
    assert (family, shape, experts, recurrent, template) == (
        "qwen3", {"layers": 36, "kv_heads": 8, "head_dim": 128, "context_length": 40960}, 0, False, True)
    assert d.architecture(family, shape, parameters, 5027783488) == DEMO["qwen3-8b"]["architecture"]
    # head_dim falls back to embedding_length / head_count; kv heads default to head_count.
    _, shape, _, _, _ = d.gguf_shape(d.parse_gguf(reader(gguf(**QWEN3_8, key_length=None, kv_heads=None)))[0])
    assert shape["head_dim"] == 128 and shape["kv_heads"] == 32
    # Uniform per-layer arrays are one value; differing ones are not an estimable attention shape.
    for kv, expected in (([8] * 36, (8, False)), ([8] * 18 + [0] * 18, (None, True))):
        _, shape, _, recurrent, _ = d.gguf_shape(d.parse_gguf(reader(gguf(
            **QWEN3_8, extra={"qwen3.attention.head_count_kv": kv})))[0])
        assert (shape["kv_heads"], recurrent) == expected


@pytest.mark.parametrize("raw", [
    b"GGML" + bytes(64),
    gguf(**QWEN3_8, version=1),
    gguf(**QWEN3_8)[:200],
    b"GGUF" + struct.pack("<IQQ", 3, 1, 1) + struct.pack("<Q", 2 ** 40),
])
def test_unreadable_gguf_headers(raw):
    with pytest.raises(d.Excluded) as error:
        d.parse_gguf(reader(raw))
    assert error.value.reason == "metadata_unreadable"


def test_gguf_header_read_is_capped():
    with pytest.raises(d.Excluded) as error:
        d.parse_gguf(reader(gguf(**QWEN3_8, vocabulary=5000), first=64, cap=4096))
    assert error.value.reason == "metadata_unreadable"


# ---------------------------------------------------------------- GGUF search and selection

def test_gguf_search_ranks_by_downloads_selects_quants_and_reads_headers():
    hub = gguf_hub()
    with serving(hub):
        found, excluded_ = d.discover(d.Hub(), GGUF_POLICY, "gguf", "qwen3", 12, NOW)
    assert [(r["hf"]["repo"], r["quantization"]) for r in found] == [
        ("Qwen/Qwen3-8B-GGUF", "Q4_K_M"), ("Qwen/Qwen3-4B-GGUF", "Q4_K_M"), ("unsloth/Qwen3-4B-GGUF", "Q4_K_M"),
        ("Qwen/Qwen3-14B-GGUF", "Q4_K_M"), ("Qwen/Qwen3-0.6B-GGUF", "Q8_0"), ("unsloth/Qwen3-1.7B-GGUF", "Q4_K_M"),
        # < 1.5B parameters: the Q4_K_M header was read first, then Q8_0 preferred.
        ("unsloth/Qwen3-0.6B-GGUF", "Q8_0")]
    assert excluded_ == [{"repo": "unsloth/Qwen3-Coder-30B-A3B-Instruct-GGUF",
                          "file": "Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf", "reason": "moe_not_estimated"}]
    eight = found[0]
    body = hf.info("Qwen/Qwen3-8B-GGUF")
    lfs = hf.sibling(body, "Qwen3-8B-Q4_K_M.gguf")["lfs"]
    assert eight == {
        "model_id": "hf-qwen-qwen3-8b-gguf-qwen3-8b-q4-k-m", "revision": body["sha"], "format": "gguf",
        "quantization": "Q4_K_M", "size_bytes": lfs["size"], "license": "apache-2.0", "gated": False,
        "source": f"https://huggingface.co/Qwen/Qwen3-8B-GGUF/resolve/{body['sha']}/Qwen3-8B-Q4_K_M.gguf",
        "checksum": "sha256:" + lfs["sha256"], "access_conditions": None, "support_evidence": [],
        "origin": "discovered", "architecture": DEMO["qwen3-8b"]["architecture"],
        "hf": {"repo": "Qwen/Qwen3-8B-GGUF", "url": "https://huggingface.co/Qwen/Qwen3-8B-GGUF",
               "downloads": body["downloads"], "likes": body["likes"], "fetched_at": NOW},
        "files": None,
        "generation_defaults": {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0,
                                "source": "https://huggingface.co/Qwen/Qwen3-8B#best-practices"}}
    # The recorded repo still serves the curated pinned file: same revision, checksum and size.
    assert (eight["revision"], eight["checksum"], eight["size_bytes"]) == (
        DEMO["qwen3-8b"]["revision"], DEMO["qwen3-8b"]["checksum"], DEMO["qwen3-8b"]["size_bytes"])
    assert all(m.Model.model_validate(record) and model_manifests.dispatchable(record) for record in found)
    assert model_manifests.lease_model(eight) == ({key: eight[key] for key in model_manifests.LEASE_FIELDS}
                                                 | {"generation_defaults": eight["generation_defaults"]})
    searches = [r for r in hub.requests if r.url.path == "/api/models"]
    assert sorted(dict(r.url.params)["author"] for r in searches) == ["Qwen", "unsloth"]
    assert all(dict(r.url.params) == {"author": dict(r.url.params)["author"], "search": "qwen3", "filter": "gguf",
                                      "pipeline_tag": "text-generation", "sort": "downloads", "limit": "12"}
               for r in searches)
    assert all("authorization" not in r.headers for r in hub.requests)
    reads = [r for r in hub.requests if "/resolve/" in r.url.path]
    assert reads and all(r.headers["Range"].startswith("bytes=") for r in reads)


def test_gguf_search_stops_at_the_limit_and_empty_query_is_not_sent():
    with serving(gguf_hub()) as hub:
        found, excluded_ = d.discover(d.Hub(), GGUF_POLICY, "gguf", "", 2, NOW)
    assert [r["hf"]["repo"] for r in found] == ["Qwen/Qwen3-8B-GGUF", "Qwen/Qwen3-4B-GGUF"] and excluded_ == []
    assert all("search" not in r.url.params for r in hub.requests if r.url.path == "/api/models")


def test_quant_is_a_whole_filename_token():
    known = {"Q4_K_M", "Q4_K_S", "Q5_K_M", "Q6_K", "Q8_0"}
    assert d.gguf_quant("Qwen3-8B-Q4_K_M.gguf", known) == "Q4_K_M"
    assert d.gguf_quant("Qwen_Qwen3-8B-q6_k.gguf", known) == "Q6_K"
    assert d.gguf_quant("Q8_0/model-Q8_0-00001-of-00002.gguf", known) == "Q8_0"
    for other in ("flint-UD-Q6_K_XL.gguf", "Model-Q6_K_L.gguf", "Qwen3-4B-UD-Q4_K_XL.gguf", "Qwen3-4B-IQ4_XS.gguf"):
        assert d.gguf_quant(other, known) is None, other


def test_model_ids_are_deterministic_slugs_within_the_id_limit():
    assert d.model_id("Qwen/Qwen3-8B-GGUF", "Qwen3-8B-Q4_K_M") == "hf-qwen-qwen3-8b-gguf-qwen3-8b-q4-k-m"
    assert d.model_id("mlx-community/Qwen3-8B-4bit") == "hf-mlx-community-qwen3-8b-4bit"
    long = d.model_id("org/" + "A" * 96, "B" * 90)
    assert len(long) == 128 and long == d.model_id("org/" + "A" * 96, "B" * 90)
    assert long != d.model_id("org/" + "A" * 96, "B" * 89 + "C")
    m.DiscoveryImport.model_validate({"model_ids": [long]})


def edited(repo, change):
    """gguf_hub() with one recorded model_info body changed in place."""
    hub = gguf_hub()
    body = hub.api[f"/api/models/{repo}"]
    change(body)
    return hub


def test_every_gguf_exclusion_code():
    hub = gguf_hub()
    assert excluded("google/gemma-3-4b-it-qat-q4_0-gguf", hub) == {
        "repo": "google/gemma-3-4b-it-qat-q4_0-gguf", "file": None, "reason": "gated"}
    assert excluded("bartowski/Meta-Llama-3.1-8B-Instruct-GGUF", hub)["reason"] == "license_not_allowed"
    assert excluded("unsloth/Qwen3-235B-A22B-GGUF", hub) == {
        "repo": "unsloth/Qwen3-235B-A22B-GGUF", "file": None, "reason": "split_gguf_unsupported"}
    eight = "Qwen/Qwen3-8B-GGUF"
    file = "Qwen3-8B-Q4_K_M.gguf"

    def only_q5_0(body):
        body["siblings"] = [s for s in body["siblings"] if not s["rfilename"].endswith(
            ("Q4_K_M.gguf", "Q5_K_M.gguf", "Q6_K.gguf", "Q8_0.gguf"))]
    assert excluded(eight, edited(eight, only_q5_0))["reason"] == "no_allowed_quant"

    def huge(body):
        item = hf.sibling(body, file)
        item["size"] = item["lfs"]["size"] = 48 * 1024 ** 3 + 1
    assert excluded(eight, edited(eight, huge)) == {"repo": eight, "file": file, "reason": "too_large"}

    def no_license(body):
        body["tags"] = [tag for tag in body["tags"] if not tag.startswith("license:")]
    assert excluded(eight, edited(eight, no_license))["reason"] == "license_not_allowed"
    cases = [
        (gguf(**QWEN3_8, template=False), "no_chat_template"),
        (gguf(**{**QWEN3_8, "architecture": "bert"}), "architecture_unsupported"),
        (gguf(**{**QWEN3_8, "architecture": "mamba"}, extra={"mamba.ssm.state_size": 16}), "architecture_unsupported"),
        (gguf(**QWEN3_8, extra={"qwen3.full_attention_interval": 4}), "architecture_unsupported"),
        (gguf(**{**QWEN3_8, "architecture": "qwen3moe"}), "moe_not_estimated"),
        (gguf(**QWEN3_8, extra={"qwen3.expert_count": 8}), "moe_not_estimated"),
        (gguf(**QWEN3_8, extra={"qwen3.block_count": None}), "metadata_unreadable"),
        (b"GGUF" + bytes(12), "metadata_unreadable"),
        (None, "metadata_unreadable"),  # file missing (404)
    ]
    for raw, reason in cases:
        hub = gguf_hub()
        if raw is None:
            del hub.files[(eight, file)]
        else:
            hub.files[(eight, file)] = raw
        assert excluded(eight, hub) == {"repo": eight, "file": file, "reason": reason}, reason
    missing = gguf_hub()
    del missing.api[f"/api/models/{eight}"]
    assert excluded(eight, missing) == {"repo": eight, "file": None, "reason": "metadata_unreadable"}


# ---------------------------------------------------------------- MLX

def mlx_hub(repo, **snapshot):
    hub = FakeHub()
    body = hub.api[f"/api/models/{repo}"]
    files, parameters = hf.mlx_snapshot(body, **snapshot)
    hub.files = {(repo, path): raw for path, raw in files.items()}
    return hub, body, files, parameters


def test_mlx_record_files_digest_and_lease():
    repo = "mlx-community/Qwen3-8B-4bit"
    hub, body, files, parameters = mlx_hub(repo, weights=8_190_000_000)
    outcome = evaluate(repo, hub, "mlx")
    record = outcome["record"]
    expected = [item for item in sorted(body["siblings"], key=lambda s: s["rfilename"])
                if item["rfilename"] not in (".gitattributes", "README.md")]
    assert [item["path"] for item in record["files"]] == [item["rfilename"] for item in expected]
    for item, sibling in zip(record["files"], expected):
        lfs = sibling.get("lfs")
        assert item == {"path": sibling["rfilename"], "size_bytes": sibling["size"],
                        "source": f"https://huggingface.co/{repo}/resolve/{body['sha']}/{sibling['rfilename']}",
                        "checksum": "sha256:" + (lfs["sha256"] if lfs else hf.sha256(files[sibling["rfilename"]]))}
    assert record["checksum"] == model_manifests.digest({"repo": repo, "revision": body["sha"], "files": record["files"]})
    assert record | {"files": None, "checksum": None, "hf": None} == {
        "model_id": "hf-mlx-community-qwen3-8b-4bit", "revision": body["sha"], "format": "mlx",
        "quantization": "4bit", "size_bytes": sum(s["size"] for s in expected), "license": "apache-2.0",
        "gated": False, "source": f"https://huggingface.co/{repo}/tree/{body['sha']}", "checksum": None,
        "access_conditions": None, "support_evidence": [], "origin": "discovered", "files": None, "hf": None,
        "architecture": {"family": "qwen3", "parameters": parameters, "layers": 36, "kv_heads": 8, "head_dim": 128,
                         "context_length": 40960,
                         "bits_per_weight": round(record["size_bytes"] * 8 / parameters, 4)},
        "generation_defaults": {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0,
                                "source": "https://huggingface.co/Qwen/Qwen3-8B#best-practices"}}
    # The lease carries the record's own files (C9), bound by the canonical digest.
    lease = model_manifests.lease_model(record)
    assert lease["files"] == record["files"] and model_manifests.dispatchable(record)
    tampered = record | {"files": [dict(record["files"][0], checksum="sha256:" + "0" * 64)] + record["files"][1:]}
    assert model_manifests.record_files(tampered) is None and not model_manifests.dispatchable(tampered)
    with pytest.raises(ValueError):
        model_manifests.lease_model(tampered)


def test_mlx_selection_matches_the_curated_pinned_snapshot():
    """At the curated revision, the file rule picks exactly the pinned manifest's files."""
    curated = DEMO["qwen3-0-6b-mlx"]
    body = hf.info("mlx-community/Qwen3-0.6B-8bit", curated["revision"])
    chosen = d.mlx_files(ModelInfo(**body).siblings)
    manifest = model_manifests.MANIFESTS[("qwen3-0-6b-mlx", curated["revision"])]["files"]
    assert [s.rfilename for s in chosen] == [item["path"] for item in manifest]
    assert [s.size for s in chosen] == [item["size_bytes"] for item in manifest]
    for s, item in zip(chosen, manifest):
        if s.lfs is not None:
            assert "sha256:" + s.lfs.sha256 == item["checksum"]


def test_mlx_quantization_rule_and_exclusions():
    small = "mlx-community/Qwen3-0.6B-8bit"
    hub, *_ = mlx_hub(small, bits=8, weights=596_000_000, layers=28, hidden=1024)
    assert evaluate(small, hub, "mlx")["record"]["quantization"] == "8bit"
    four = "mlx-community/Qwen3-0.6B-4bit"
    hub, *_ = mlx_hub(four, bits=4, weights=596_000_000, layers=28, hidden=1024)
    assert excluded(four, hub, "mlx") == {"repo": four, "file": None, "reason": "no_allowed_quant"}
    repo = "mlx-community/Qwen3-8B-4bit"
    for snapshot, reason in (
            ({"experts": 128}, "moe_not_estimated"),
            ({"model_type": "qwen3_moe"}, "moe_not_estimated"),
            ({"model_type": "mamba"}, "architecture_unsupported"),
            ({"model_type": "not_in_mlx_lm"}, "architecture_unsupported"),
            ({"template": False}, "no_chat_template"),
            ({"bits": 8}, "metadata_unreadable")):  # config bits disagree with the repo name
        hub, *_ = mlx_hub(repo, **snapshot)
        assert excluded(repo, hub, "mlx") == {"repo": repo, "file": None, "reason": reason}, snapshot
    hub, body, *_ = mlx_hub(repo)
    for item in body["siblings"]:
        item["size"] = (item.get("lfs") or {}).get("size", item["size"])
    big = next(item for item in body["siblings"] if item["rfilename"].endswith(".safetensors"))
    big["size"] = big["lfs"]["size"] = 48 * 1024 ** 3
    assert excluded(repo, hub, "mlx")["reason"] == "too_large"
    hub, *_ = mlx_hub(repo)
    hub.files[(repo, "config.json")] = b"{" + b" " * (len(hub.files[(repo, "config.json")]) - 1)
    assert excluded(repo, hub, "mlx")["reason"] == "metadata_unreadable"


# ---------------------------------------------------------------- HF_UNAVAILABLE

def failing(status=None, error=None, where="/api/models"):
    def fail(request):
        if not request.url.path.startswith(where) and where not in request.url.path:
            return None
        if error is not None:
            raise error("synthetic failure", request=request)
        return httpx2.Response(status, json={"error": "synthetic"})
    return fail


@pytest.mark.parametrize("fail", [
    failing(503), failing(429), failing(error=httpx2.ConnectError), failing(error=httpx2.ReadTimeout),
    failing(502, where="/api/models/"), failing(503, where="/resolve/"),
    failing(error=httpx2.ConnectError, where="/resolve/"),
])
def test_network_and_api_failures_abort_the_whole_search(fail):
    hub = gguf_hub()
    hub.fail = fail
    with serving(hub), pytest.raises(d.HubUnavailable):
        d.discover(d.Hub(), GGUF_POLICY, "gguf", "qwen3", 12, NOW)


# ---------------------------------------------------------------- C6 records

def test_curated_records_carry_architecture_reproducing_kv_bytes_per_token():
    """docs/evidence/hw05/KV_BYTES_PER_TOKEN.json (origin/feature/16-model-matrix):
    2 x num_hidden_layers x num_key_value_heads x head_dim x 2 bytes per model."""
    kv_bytes = {"qwen3-0-6b": 114688, "qwen3-1-7b": 114688, "qwen3-4b": 147456, "qwen3-8b": 147456,
                "qwen3-14b": 163840}
    for model_id, record in DEMO.items():
        arch = record["architecture"]
        assert record["origin"] == "curated" and record["hf"] is None and record["files"] is None
        assert arch["family"] == "qwen3" and arch["context_length"] == 40960
        base = model_id.removesuffix("-mlx").removesuffix("-cuda-training")
        assert 2 * arch["layers"] * arch["kv_heads"] * arch["head_dim"] * 2 == kv_bytes[base]
        assert arch["bits_per_weight"] == round(record["size_bytes"] * 8 / arch["parameters"], 4)
    # Same stored tensors in both formats except the tied 0.6B/1.7B MLX embeddings (no separate lm_head).
    for size in ("4b", "8b", "14b"):
        assert DEMO[f"qwen3-{size}"]["architecture"]["parameters"] == DEMO[f"qwen3-{size}-mlx"]["architecture"]["parameters"]
    # The bf16 safetensors training snapshot stores the same tensors (incl. lm_head) as the GGUF file.
    assert DEMO["qwen3-0-6b-cuda-training"]["architecture"] | {"bits_per_weight": None} == \
        DEMO["qwen3-0-6b"]["architecture"] | {"bits_per_weight": None}


def test_migration_backfills_exactly_the_demo_architectures():
    spec = importlib.util.spec_from_file_location(
        "migration_0008", ROOT / "migrations/versions/0008_model_discovery.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    backfill = {model_id: (revision, checksum, migration.curated_architecture(parameters, layers, bits))
                for model_id, revision, checksum, parameters, layers, bits in migration.CURATED}
    # 0008 is immutable history: it backfills the curated rows that existed before it. Curated records
    # added later (the CUDA training snapshot) are seeded with their architecture by catalog_seed instead.
    assert set(DEMO) - set(backfill) == {"qwen3-0-6b-cuda-training"}
    assert backfill == {model_id: (record["revision"], record["checksum"], record["architecture"])
                        for model_id, record in DEMO.items() if model_id in backfill}


def test_discovered_records_need_source_metadata_and_only_mlx_carries_files():
    record = dict(DEMO["qwen3-8b"], origin="discovered")
    with pytest.raises(ValueError):
        m.Model.model_validate(record)  # no hf block
    mlx = dict(DEMO["qwen3-0-6b-mlx"])
    files = model_manifests.files_for(mlx)
    with pytest.raises(ValueError):
        m.Model.model_validate(mlx | {"files": files})  # curated records keep the pinned manifest
    hf_block = {"repo": "mlx-community/Qwen3-0.6B-8bit", "url": "https://huggingface.co/mlx-community/Qwen3-0.6B-8bit",
                "downloads": 1, "likes": 0, "fetched_at": NOW}
    discovered = m.Model.model_validate(mlx | {"origin": "discovered", "hf": hf_block, "files": files}).model_dump()
    assert model_manifests.lease_model(discovered)["files"] == files
    with pytest.raises(ValueError):
        m.Model.model_validate(discovered | {"files": list(reversed(files))})
