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
# Qwen3-Coder-30B-A3B: 48 layers x 128 experts x 3 projections x (2048 x 768) routed-expert parameters.
CODER = {"architecture": "qwen3moe", "parameters": 30532122624, "layers": 48, "heads": 32, "kv_heads": 4,
         "expert_parameters": 48 * 128 * 3 * 2048 * 768,
         "extra": {"qwen3moe.expert_count": 128, "qwen3moe.expert_used_count": 8}}
CODER_ACTIVE = 30532122624 - 48 * 128 * 3 * 2048 * 768 + 48 * 8 * 3 * 2048 * 768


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
    # Each recorded candidate below has only the fixture artifacts that we actually serve.
    for key, body in hub.api.items():
        if key.startswith("/api/models/") and any(repo == body["id"] for repo, _ in hub.files):
            body["siblings"] = [item for item in body["siblings"]
                                if not item["rfilename"].endswith(".gguf")
                                or (body["id"], item["rfilename"]) in hub.files]
    return hub


def evaluate(repo, hub, model_format="gguf", policy=GGUF_POLICY):
    with serving(hub):
        return d.evaluate(d.Hub(), policy, model_format, repo, NOW)


def excluded(repo, hub, model_format="gguf"):
    outcome = evaluate(repo, hub, model_format)
    assert outcome["excluded"], outcome
    return outcome["excluded"][0]


# ---------------------------------------------------------------- policy

def test_policy_file_names_publishers_licenses_and_pinned_runtime_architectures():
    policy = d.load_policy(ROOT.parent / "config/model-discovery.json")
    assert {"Qwen", "unsloth", "openai", "nvidia"} <= set(policy.publishers["gguf"])
    assert policy.publishers["mlx"] == ["mlx-community", "lmstudio-community"]
    assert policy.licenses == ["apache-2.0", "mit", "bsd-2-clause", "bsd-3-clause"]
    assert policy.max_artifact_bytes == 256 * 1024 ** 3
    gguf_runtime, mlx_runtime = policy.runtimes["gguf"], policy.runtimes["mlx"]
    assert (gguf_runtime.name, gguf_runtime.version, mlx_runtime.name, mlx_runtime.version) == (
        "llama.cpp", "b12110", "mlx-lm", "0.32.2")
    assert all(gguf_runtime.source_revision in url for url in gguf_runtime.references)
    assert all(mlx_runtime.source_revision in url for url in mlx_runtime.references)
    assert {"qwen3", "llama", "gemma3"} <= set(gguf_runtime.architectures)
    assert {"qwen3", "llama", "mistral"} <= set(mlx_runtime.architectures)
    assert "qwen3moe" in gguf_runtime.moe_architectures and "qwen3_moe" in mlx_runtime.moe_architectures
    assert {"mamba", "rwkv7"} <= set(gguf_runtime.excluded_architectures["recurrent"])
    assert {"qwen3next", "qwen35", "qwen35moe"} <= set(gguf_runtime.hybrid_architectures)
    assert {"qwen3_next", "qwen3_5"} <= set(mlx_runtime.hybrid_architectures)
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
    metadata, parameters, experts = d.parse_gguf(reader(raw, first=64, calls=calls))
    assert (parameters, experts) == (QWEN3_8["parameters"], 0)
    assert len(calls) > 3 and calls[0] == (0, 63) and all(end - start < 2 * len(raw) for start, end in calls)
    family, shape, moe, recurrent, template = d.gguf_shape(metadata)
    assert (family, shape, moe, recurrent, template) == (
        "qwen3", {"layers": 36, "kv_heads": 8, "head_dim": 128, "context_length": 40960}, (0, None), False, True)
    assert m.Architecture.model_validate(d.architecture(family, shape, parameters, 5027783488)).model_dump() == DEMO["qwen3-8b"]["architecture"]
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
        result = d.discover(d.Hub(), GGUF_POLICY, "gguf", "qwen3", 12, NOW)
        found, excluded_ = result["records"], result["excluded"]
    assert [(r["hf"]["repo"], r["quantization"]) for r in found] == [
        ("Qwen/Qwen3-8B-GGUF", "Q4_K_M"), ("Qwen/Qwen3-4B-GGUF", "Q4_K_M"), ("unsloth/Qwen3-4B-GGUF", "Q4_K_M"),
        ("unsloth/Qwen3-Coder-30B-A3B-Instruct-GGUF", "Q4_K_M"),
        ("Qwen/Qwen3-14B-GGUF", "Q4_K_M"), ("Qwen/Qwen3-0.6B-GGUF", "Q8_0"), ("unsloth/Qwen3-1.7B-GGUF", "Q4_K_M"),
        ("unsloth/Qwen3-0.6B-GGUF", "Q4_K_M"), ("unsloth/Qwen3-0.6B-GGUF", "Q8_0")]
    assert excluded_ == []
    # A MoE keeps every expert resident (whole file) but runs non-expert tensors + 8 of 128 experts per token.
    coder = found[3]["architecture"]
    assert (coder["family"], coder["parameters"], coder["active_parameters"]) == ("qwen3moe", CODER["parameters"], CODER_ACTIVE)
    assert found[0]["architecture"]["active_parameters"] is None
    eight = found[0]
    body = hf.info("Qwen/Qwen3-8B-GGUF")
    lfs = hf.sibling(body, "Qwen3-8B-Q4_K_M.gguf")["lfs"]
    assert eight == {
        "model_id": "hf-qwen-qwen3-8b-gguf-qwen3-8b-q4-k-m", "revision": body["sha"], "format": "gguf",
        "quantization": "Q4_K_M", "size_bytes": lfs["size"], "license": "apache-2.0", "gated": False,
        "source": f"https://huggingface.co/Qwen/Qwen3-8B-GGUF/resolve/{body['sha']}/Qwen3-8B-Q4_K_M.gguf",
        "checksum": "sha256:" + lfs["sha256"], "access_conditions": None, "support_evidence": [],
        "origin": "discovered", "architecture": DEMO["qwen3-8b"]["architecture"] | {"tensor_types": [0]},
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
                                      "sort": "downloads", "limit": "12"}
               for r in searches)
    assert all("authorization" not in r.headers for r in hub.requests)
    reads = [r for r in hub.requests if "/resolve/" in r.url.path]
    assert reads and all(r.headers["Range"].startswith("bytes=") for r in reads)


def test_gguf_search_stops_at_the_limit_and_empty_query_is_not_sent():
    with serving(gguf_hub()) as hub:
        result = d.discover(d.Hub(), GGUF_POLICY, "gguf", "", 2, NOW)
        found, excluded_ = result["records"], result["excluded"]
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
    assert excluded("unsloth/Qwen3-235B-A22B-GGUF", hub)["reason"] in (
        "split_gguf_unsupported", "metadata_unreadable")
    eight = "Qwen/Qwen3-8B-GGUF"
    file = "Qwen3-8B-Q4_K_M.gguf"

    def only_q5_0(body):
        body["siblings"] = [s for s in body["siblings"] if not s["rfilename"].endswith(
            ("Q4_K_M.gguf", "Q5_K_M.gguf", "Q6_K.gguf", "Q8_0.gguf"))]
    assert excluded(eight, edited(eight, only_q5_0))["reason"] == "no_allowed_quant"

    def huge(body):
        item = hf.sibling(body, file)
        item["size"] = item["lfs"]["size"] = 256 * 1024 ** 3 + 1
    assert excluded(eight, edited(eight, huge)) == {"repo": eight, "file": file, "reason": "too_large"}

    def no_license(body):
        body["tags"] = [tag for tag in body["tags"] if not tag.startswith("license:")]
    assert excluded(eight, edited(eight, no_license))["reason"] == "license_not_allowed"
    cases = [
        (gguf(**QWEN3_8, template=False), "no_chat_template"),
        (gguf(**{**QWEN3_8, "architecture": "bert"}), "architecture_unsupported"),
        (gguf(**{**QWEN3_8, "architecture": "mamba"}, extra={"mamba.ssm.state_size": 16}), "architecture_unsupported"),
        (gguf(**QWEN3_8, extra={"qwen3.full_attention_interval": 4}), "architecture_unsupported"),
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
    record = outcome["records"][0]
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
        "architecture": m.Architecture.model_validate(
            {"family": "qwen3", "parameters": parameters, "layers": 36, "kv_heads": 8, "head_dim": 128,
             "context_length": 40960, "bits_per_weight": round(record["size_bytes"] * 8 / parameters, 4),
             "active_parameters": None}).model_dump(),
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
    assert evaluate(small, hub, "mlx")["records"][0]["quantization"] == "8bit"
    four = "mlx-community/Qwen3-0.6B-4bit"
    hub, *_ = mlx_hub(four, bits=4, weights=596_000_000, layers=28, hidden=1024)
    assert evaluate(four, hub, "mlx")["records"][0]["quantization"] == "4bit"
    repo = "mlx-community/Qwen3-8B-4bit"
    # A MoE with countable experts is accepted; its active parameters are non-expert + 8/128 of the experts.
    hub, body, files, parameters = mlx_hub(repo, model_type="qwen3_moe", experts=128, experts_per_token=8)
    dense = 4096 * sum(path.endswith(".safetensors") for path in files)
    architecture = evaluate(repo, hub, "mlx")["records"][0]["architecture"]
    assert (architecture["family"], architecture["parameters"]) == ("qwen3_moe", parameters)
    assert architecture["active_parameters"] == dense + (parameters - dense) * 8 // 128
    for snapshot, reason in (
            ({"model_type": "mamba"}, "architecture_unsupported"),
            ({"model_type": "not_in_mlx_lm"}, "architecture_unsupported"),
            ({"template": False}, "no_chat_template"),
            ({"bits": 7}, "no_allowed_quant")):
        hub, *_ = mlx_hub(repo, **snapshot)
        assert excluded(repo, hub, "mlx") == {"repo": repo, "file": None, "reason": reason}, snapshot
    hub, body, *_ = mlx_hub(repo)
    for item in body["siblings"]:
        item["size"] = (item.get("lfs") or {}).get("size", item["size"])
    big = next(item for item in body["siblings"] if item["rfilename"].endswith(".safetensors"))
    big["size"] = big["lfs"]["size"] = 256 * 1024 ** 3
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
        base = model_id.removesuffix("-8bit").removesuffix("-mlx").removesuffix("-cuda-training")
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
    # added later are seeded with their architecture by catalog_seed instead.
    assert set(DEMO) - set(backfill) == (
        {f"qwen3-{size}-cuda-training" for size in ("0-6b", "1-7b", "4b", "8b")}
        | {f"qwen3-{size}-mlx-8bit" for size in ("1-7b", "4b", "8b")})
    # The curated models are dense: their (later, optional) active_parameters is null.
    assert backfill == {model_id: (record["revision"], record["checksum"],
                                   {key: value for key, value in record["architecture"].items()
                                    if key in backfill[model_id][2]})
                        for model_id, record in DEMO.items() if model_id in backfill}
    assert all(DEMO[model_id]["architecture"]["active_parameters"] is None for model_id in backfill)


def test_discovered_sources_and_explicit_manifests_are_bound():
    record = dict(DEMO["qwen3-8b"], origin="discovered")
    with pytest.raises(ValueError):
        m.Model.model_validate(record)  # no hf block
    mlx = dict(DEMO["qwen3-0-6b-mlx"])
    files = model_manifests.files_for(mlx)
    m.Model.model_validate(mlx | {"files": files})  # explicit curated manifests are bound just like discovered ones
    hf_block = {"repo": "mlx-community/Qwen3-0.6B-8bit", "url": "https://huggingface.co/mlx-community/Qwen3-0.6B-8bit",
                "downloads": 1, "likes": 0, "fetched_at": NOW}
    discovered = m.Model.model_validate(mlx | {"origin": "discovered", "hf": hf_block, "files": files}).model_dump()
    assert model_manifests.lease_model(discovered)["files"] == files
    with pytest.raises(ValueError):
        m.Model.model_validate(discovered | {"files": list(reversed(files))})


def artifact_hub(artifacts):
    """A pinned public repository with independently valid or corrupt test artifacts."""
    repo = "Qwen/Qwen3-8B-GGUF"
    hub = gguf_hub()
    body = hub.api[f"/api/models/{repo}"]
    body["siblings"] = []
    for index, (path, raw, size) in enumerate(artifacts):
        checksum = f"{index + 1:064x}"
        body["siblings"].append({"rfilename": path, "size": size,
                                 "lfs": {"sha256": checksum, "size": size, "pointerSize": 128}})
        hub.files[(repo, path)] = raw
    return repo, hub


def test_evaluate_retains_every_supported_quant_and_isolates_bad_artifacts():
    quants = [("Q2_K", 10), ("Q3_K_M", 11), ("IQ2_XS", 17), ("IQ3_S", 21),
              ("MXFP4", 39), ("NVFP4", 40), ("Q4_K_M", 12)]
    repo, hub = artifact_hub([(f"model-{quant}.gguf", gguf(tensor_type=kind), 10**9)
                              for quant, kind in quants] + [
                                 ("broken-Q5_K_M.gguf", b"broken", 10**9),
                                 ("mmproj-Q4_K_M.gguf", b"auxiliary", 100),
                                 ("draft-Q4_K_M.gguf", b"auxiliary", 100)])
    outcome = evaluate(repo, hub)
    assert {r["quantization"] for r in outcome["records"]} == {q for q, _ in quants}
    assert outcome["excluded"] == [{"repo": repo, "file": "broken-Q5_K_M.gguf", "reason": "metadata_unreadable"}]
    assert {r["quantization"]: r["architecture"]["tensor_types"] for r in outcome["records"]} == {
        quant: [kind] for quant, kind in quants}
    assert all(r["files"] is None and "/resolve/" in r["source"] for r in outcome["records"])


def test_quant_label_cannot_hide_unknown_or_mislabelled_tensor_encodings():
    repo, hub = artifact_hub([
        ("unknown-Q4_K_M.gguf", gguf(tensor_type=99), 1000),
        ("pretend-NVFP4.gguf", gguf(tensor_type=12), 1000),
        ("mixed-Q3_K_M.gguf", gguf(tensor_type=40), 10**9)])
    outcome = evaluate(repo, hub)
    assert [record["architecture"]["tensor_types"] for record in outcome["records"]] == [[40]]
    assert len(outcome["excluded"]) == 2
    assert {item["reason"] for item in outcome["excluded"]} == {"no_allowed_quant"}


def split_artifacts(*, duplicate=False, wrong_count=False):
    result = []
    for index in range(2):
        metadata = {"split.no": index, "split.count": 2, "split.tensors.count": 99 if wrong_count else 2}
        raw = gguf(parameters=320 * 1024**3, tensor_prefix="" if duplicate else f"shard{index}.", extra=metadata)
        result.append((f"model-Q2_K-{index + 1:05}-of-00002.gguf", raw, 80 * 1024**3))
    return result


def test_split_gguf_aggregates_all_headers_and_binds_complete_manifest():
    repo, hub = artifact_hub(split_artifacts())
    outcome = evaluate(repo, hub)
    assert outcome["excluded"] == []
    [record] = outcome["records"]
    assert record["architecture"]["parameters"] == 640 * 1024**3
    assert record["size_bytes"] == 160 * 1024**3
    assert [file["path"] for file in record["files"]] == [
        "model-Q2_K-00001-of-00002.gguf", "model-Q2_K-00002-of-00002.gguf"]
    assert record["checksum"] == model_manifests.digest(
        {"repo": repo, "revision": record["revision"], "files": record["files"]})
    assert model_manifests.lease_model(record)["files"] == record["files"]
    assert model_manifests.dispatchable(record)


@pytest.mark.parametrize("artifacts", [
    split_artifacts()[:1], split_artifacts(duplicate=True), split_artifacts(wrong_count=True)])
def test_split_gguf_rejects_missing_duplicate_or_inconsistent_shards(artifacts):
    repo, hub = artifact_hub(artifacts)
    outcome = evaluate(repo, hub)
    assert outcome["records"] == []
    assert outcome["excluded"][0]["reason"] in ("split_gguf_unsupported", "metadata_unreadable")


def test_moe_with_unknown_active_count_remains_runnable_not_dense():
    repo, hub = artifact_hub([("model-Q4_K_M.gguf", gguf(
        architecture="qwen3moe", extra={"qwen3moe.expert_count": 128}), 10**9)])
    [record] = evaluate(repo, hub)["records"]
    assert record["architecture"]["is_moe"] is True
    assert record["architecture"]["active_parameters"] is None
    repo = "mlx-community/Qwen3-8B-4bit"
    hub, *_ = mlx_hub(repo, model_type="qwen3_moe", experts=128)
    [record] = evaluate(repo, hub, "mlx")["records"]
    assert record["architecture"]["is_moe"] is True
    assert record["architecture"]["active_parameters"] is None


@pytest.mark.parametrize("bits", [2, 3, 4, 5, 6, 8])
def test_mlx_metadata_quantization_is_independent_of_repo_suffix_or_model_size(bits):
    repo = "mlx-community/Qwen3-8B-4bit"
    hub, *_ = mlx_hub(repo, bits=bits, weights=596_000_000)
    [record] = evaluate(repo, hub, "mlx")["records"]
    assert record["quantization"] == f"{bits}bit"


@pytest.mark.parametrize("mode,group,bits", [("mxfp4", 32, 4), ("nvfp4", 16, 4), ("mxfp8", 32, 8)])
def test_mlx_native_floating_quant_layout(mode, group, bits):
    repo = "mlx-community/Qwen3-8B-4bit"
    hub, *_ = mlx_hub(repo, mode=mode, group_size=group, bits=bits)
    [record] = evaluate(repo, hub, "mlx")["records"]
    assert record["quantization"] == mode.upper()
    hub, *_ = mlx_hub(repo, mode=mode, group_size=64, bits=bits)
    assert excluded(repo, hub, "mlx")["reason"] == "no_allowed_quant"


def test_mlx_loader_ignores_nested_checkpoints_and_auxiliary_safetensors():
    repo = "mlx-community/Qwen3-8B-4bit"
    hub, body, *_ = mlx_hub(repo)
    for path in ("draft/model.safetensors", "vision.safetensors", "adapter.safetensors", "extras/config.json"):
        body["siblings"].append({"rfilename": path, "size": 999_000_000_000})
    outcome = evaluate(repo, hub, "mlx")
    assert outcome["excluded"] == []
    assert all("/" not in item["path"] and not item["path"].startswith(("draft", "vision", "adapter", "extras"))
               for item in outcome["records"][0]["files"])


def test_hybrid_metadata_matches_pinned_qwen_delta_state_layouts():
    metadata = {f"qwen35.{key}": value for key, value in {
        "ssm.conv_kernel": 4, "ssm.inner_size": 8192, "ssm.state_size": 128,
        "ssm.group_count": 16, "ssm.time_step_rank": 64, "full_attention_interval": 4}.items()}
    repo, hub = artifact_hub([("model-Q4_K_M.gguf", gguf(
        architecture="qwen35", layers=32, extra=metadata), 10**9)])
    arch = evaluate(repo, hub)["records"][0]["architecture"]
    assert arch["cache_type"] == "hybrid" and arch["attention_layers"] == 8
    assert arch["recurrent_state_bytes"] == 24 * 4 * (3 * (8192 + 2 * 16 * 128) + 128 * 8192)


@pytest.mark.parametrize("family", ["qwen3_5", "qwen3_5_moe"])
def test_mlx_hybrid_and_moe_wrappers_use_the_same_delta_state_layout(family):
    config = {"full_attention_interval": 4, "linear_conv_kernel_dim": 4, "linear_num_key_heads": 16,
              "linear_num_value_heads": 64, "linear_key_head_dim": 128, "linear_value_head_dim": 128}
    repo = "mlx-community/Qwen3-8B-4bit"
    hub, *_ = mlx_hub(repo, model_type=family, layers=32, config_extra=config)
    arch = evaluate(repo, hub, "mlx")["records"][0]["architecture"]
    assert arch["cache_type"] == "hybrid" and arch["attention_layers"] == 8
    assert arch["recurrent_state_bytes"] == 24 * (3 * (2 * 16 * 128 + 64 * 128) * 2 + 64 * 128 * 128 * 4)
    hub, *_ = mlx_hub(repo, model_type=family, layers=32)
    arch = evaluate(repo, hub, "mlx")["records"][0]["architecture"]
    assert arch["cache_type"] == "unknown" and arch["recurrent_state_bytes"] is None


def test_evaluate_retains_completed_quant_when_later_fetch_is_unavailable():
    repo, hub = artifact_hub([("model-Q4_K_M.gguf", gguf(), 10**9),
                              ("model-Q2_K.gguf", gguf(), 10**9)])
    hub.fail = lambda request: httpx2.Response(503) if request.url.path.endswith("model-Q2_K.gguf") else None
    outcome = evaluate(repo, hub)
    assert [record["quantization"] for record in outcome["records"]] == ["Q4_K_M"]
    assert outcome["errors"] and outcome["excluded"] == []


def test_split_gguf_sums_routed_experts_from_every_shard():
    artifacts = []
    for index in range(2):
        raw = gguf(architecture="qwen3moe", parameters=4096, expert_parameters=1024,
                   tensor_prefix=f"shard{index}.", extra={
                       "split.no": index, "split.count": 2, "split.tensors.count": 4,
                       "qwen3moe.expert_count": 8, "qwen3moe.expert_used_count": 2})
        artifacts.append((f"model-Q2_K-{index + 1:05}-of-00002.gguf", raw, 1024))
    repo, hub = artifact_hub(artifacts)
    [record] = evaluate(repo, hub)["records"]
    assert record["architecture"]["parameters"] == 8192
    assert record["architecture"]["active_parameters"] == 8192 - 2048 + 2048 * 2 // 8


def test_mlx_per_layer_bits_and_shape_consistency_are_checked():
    header = d.safetensors_header(reader(hf.safetensors({
        "a.weight": ("U32", (2, 8)), "a.scales": ("BF16", (2, 1)),
        "b.weight": ("U32", (2, 16)), "b.scales": ("BF16", (2, 1))})))
    config = {"quantization": {"bits": 4, "group_size": 64,
                               "b": {"bits": 8, "group_size": 64}}}
    modes = set()
    assert d.mlx_parameters([header], config, modes) == (256, 0)
    assert modes == {"4bit", "8bit"}
    header["b.scales"]["shape"] = [2, 2]
    with pytest.raises(d.Excluded) as error:
        d.mlx_parameters([header], config)
    assert error.value.reason == "metadata_unreadable"


def test_mlx_rejects_incomplete_index_and_excess_file_count():
    repo = "mlx-community/Qwen3-8B-4bit"
    hub, body, *_ = mlx_hub(repo)
    path = "model.safetensors.index.json"
    raw = json.dumps({"weight_map": {"missing.weight": "model-99999-of-99999.safetensors"}}).encode()
    existing = next((item for item in body["siblings"] if item["rfilename"] == path), None)
    if existing is None:
        body["siblings"].append({"rfilename": path, "size": len(raw)})
    else:
        existing["size"] = len(raw)
    hub.files[(repo, path)] = raw
    assert excluded(repo, hub, "mlx")["reason"] == "metadata_unreadable"
    hub, body, *_ = mlx_hub(repo)
    body["siblings"].extend({"rfilename": f"extra-{index}.json", "size": 1} for index in range(512))
    assert excluded(repo, hub, "mlx")["reason"] == "metadata_unreadable"


def test_nested_gguf_alternatives_keep_unique_ids_without_renaming_existing_single():
    name = "model-Q4_K_M.gguf"
    repo, hub = artifact_hub([(name, gguf(), 10**9), (f"alternative/{name}", gguf(), 10**9),
                              (f"EAGLE3/{name}", b"auxiliary", 1000)])
    outcome = evaluate(repo, hub)
    assert outcome["excluded"] == []
    assert len(outcome["records"]) == 2
    original, alternative = outcome["records"]
    assert original["model_id"] == d.model_id(repo, "model-Q4_K_M")
    assert alternative["model_id"] != original["model_id"]
    assert original["checksum"] != alternative["checksum"]


def test_hybrid_gguf_excludes_mtp_layers_from_attention_and_state():
    values = {"qwen35.block_count": 9, "qwen35.nextn_predict_layers": 1,
              "qwen35.full_attention_interval": 4, "qwen35.attention.recurrent_layers": [1, 1, 1, 0, 1, 1, 1, 0, 0],
              "qwen35.ssm.conv_kernel": 4, "qwen35.ssm.inner_size": 512, "qwen35.ssm.state_size": 64,
              "qwen35.ssm.group_count": 2, "qwen35.ssm.time_step_rank": 8}
    repo, hub = artifact_hub([("model-Q4_K_M.gguf", gguf(architecture="qwen35", extra=values), 10**9)])
    arch = evaluate(repo, hub)["records"][0]["architecture"]
    assert arch["layers"] == 8 and arch["attention_layers"] == 2
    assert arch["recurrent_state_bytes"] == 6 * 4 * (3 * (512 + 2 * 2 * 64) + 64 * 512)


def test_hub_search_parameter_band_does_not_filter_out_multimodal_text_loaders():
    hub = gguf_hub()
    with serving(hub):
        result = d.Hub(deadline_seconds=10).search(
            "Qwen", "gguf", "qwen", 20, num_parameters="min:32B,max:80B")
    assert result
    [request] = [request for request in hub.requests if request.url.path == "/api/models"]
    assert request.url.params["num_parameters"] == "min:32B,max:80B"
    assert "pipeline_tag" not in request.url.params


def test_explicit_allowed_repo_is_resolved_when_the_listing_api_is_unavailable():
    hub = gguf_hub()
    hub.fail = lambda request: httpx2.Response(503) if request.url.path == "/api/models" else None
    with serving(hub):
        result = d.discover(d.Hub(deadline_seconds=10), GGUF_POLICY,
                            "gguf", "Qwen/Qwen3-8B-GGUF", 12, NOW)
    assert {(record["hf"]["repo"], record["quantization"]) for record in result["records"]} == {
        ("Qwen/Qwen3-8B-GGUF", "Q4_K_M")}
    assert result["errors"] == [] and result["excluded"] == []
