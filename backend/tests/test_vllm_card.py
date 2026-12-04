"""Synthetic report and Hub responses; these tests do not download or execute a model."""
import copy
import hashlib
import json
import time
from contextlib import nullcontext

import pytest
import httpx2
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException

from app import app
import catalog
from contract import ROOT
import gpu_reports as hw
import vllm_card as v

SHA = "a" * 40
REPO = "Qwen/Qwen3-8B"


def hardware(driver="570.124.06", *, context="native_host", cc="sm_89", **kwargs):
    report = hw.nvidia_dgpu(driver, context=context, **kwargs)
    report["gpu_inventory"]["devices"][0]["architecture"] = hw.observed(cc, "vram-probe")
    if context == "wsl":
        report["system"]["wsl_version"] = hw.observed(2, "fastfetch-kernel")
    return report


class HubFixture:
    """Store only JSON bodies and manifest file metadata. A weight URL lookup is a test failure."""
    def __init__(self, repo=REPO, sharded=False):
        self.repo = repo
        self.config = dict(architectures=["Qwen3ForCausalLM"], model_type="qwen3", torch_dtype="bfloat16",
                           num_hidden_layers=36, head_dim=128, num_key_value_heads=8, max_position_embeddings=40960)
        self.sidecars = {"config.json": self.config, "tokenizer_config.json": {"tokenizer_class": "Qwen2Tokenizer"}}
        self.meta = dict(id=repo, sha=SHA, gated=False, private=False, disabled=False,
                         library_name="transformers", pipeline_tag="text-generation",
                         safetensors={"parameters": {"BF16": 1_000_000}, "total": 1_000_000})
        weights = ["model-00001-of-00002.safetensors", "model-00002-of-00002.safetensors"] if sharded else ["model.safetensors"]
        self.large = [self.lfs(n, 2_000_000 // len(weights) + 128) for n in weights]
        self.large.append(self.lfs("tokenizer.json", 11422654, "aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4"))
        if sharded:
            self.sidecars["model.safetensors.index.json"] = {"weight_map": {str(i): w for i, w in enumerate(weights)}}
        self.bad_blob = False

    @staticmethod
    def lfs(name, size, digest="b" * 64):
        return {"rfilename": name, "size": size, "lfs": {"sha256": digest, "size": size}}

    def read(self, url, cap):
        files = {n: json.dumps(c).encode() for n, c in self.sidecars.items()}
        if url == f"https://huggingface.co/api/models/{self.repo}/revision/{SHA}?blobs=true":
            data = json.dumps(self.meta | {"siblings": self.large + [
                {"rfilename": n, "size": len(b), "blobId": "f" * 40 if self.bad_blob else
                 hashlib.sha1(f"blob {len(b)}\0".encode() + b, usedforsecurity=False).hexdigest()} for n, b in files.items()]}).encode()
        else:
            prefix = f"https://huggingface.co/{self.repo}/raw/{SHA}/"
            assert url.startswith(prefix)
            data = files[url.removeprefix(prefix)]
        assert len(data) <= cap
        return data

    def plan(self):
        return v.snapshot(self.repo, SHA, 2048, self.read)


@pytest.mark.parametrize("repo,sharded", [(REPO, True), ("Qwen/Qwen3-0.6B", False), ("Qwen/Qwen3-8B-Base", True),
                                          ("Qwen/Qwen3-4B-Instruct-2507", True)])
def test_snapshot_binds_exact_files_hashes_and_layout(repo, sharded):
    hub = HubFixture(repo, sharded)
    files, precision, needed = hub.plan()
    assert precision == "bfloat16" and needed > 2 * v.GIB
    assert [f["path"] for f in files] == sorted(f["path"] for f in files)
    assert all(f["source"] == f"https://huggingface.co/{repo}/resolve/{SHA}/{f['path']}" for f in files)
    assert files[0]["checksum"] == "sha256:" + hashlib.sha256(json.dumps(hub.config).encode()).hexdigest()


@pytest.mark.parametrize("change", [
    lambda h: h.meta.update(gated="auto"), lambda h: h.meta.update(private=True), lambda h: h.meta.update(sha="f"*40),
    lambda h: h.config.update(model_type="qwen3_moe"), lambda h: h.config.update(architectures=["LlamaForCausalLM"]),
    lambda h: h.config.update(quantization_config={}), lambda h: h.config.update(auto_map={}),
    lambda h: h.sidecars["tokenizer_config.json"].update(auto_map={}), lambda h: h.sidecars.pop("tokenizer_config.json"),
    lambda h: h.large.pop(), lambda h: h.large.pop(0), lambda h: h.large[0]["lfs"].pop("sha256"),
    lambda h: h.large[0].update(size=0), lambda h: h.large.append(h.large[0]),
    lambda h: h.large.append({"rfilename": "modeling_qwen.py"}), lambda h: h.meta.update(safetensors={"total": 2, "parameters": {"F32": 2}}),
    lambda h: h.sidecars["model.safetensors.index.json"].update(weight_map={"x": "../other.safetensors"}),
    lambda h: h.config.update(max_position_embeddings=512), lambda h: setattr(h, "bad_blob", True),
])
def test_inadmissible_model_cannot_be_staged(change):
    hub = HubFixture(sharded=True)
    change(hub)
    with pytest.raises(HTTPException) as err:
        hub.plan()
    assert err.value.status_code == 422


@pytest.mark.parametrize("repo", ["user/Qwen3-8B", "Qwen/Qwen3-8B-AWQ", "Qwen/Qwen3-8B-GGUF", "Qwen/Qwen3-30B-A3B"])
def test_no_network_or_substitution_for_untrusted_variants(repo):
    with pytest.raises(HTTPException) as err:
        v.snapshot(repo, SHA, 2048, lambda *_: pytest.fail("unapproved URL"))
    assert err.value.status_code == 422


@pytest.mark.parametrize("status,headers,expected", [
    (200, {}, 422), (302, {"location": "https://example.invalid/leak"}, 503), (429, {}, 503),
    (401, {}, 422), (200, {"content-encoding": "gzip"}, 422),
])
def test_metadata_fetch_is_bounded_anonymous_and_never_follows_redirects(status, headers, expected):
    def send(request):
        assert request.url.host == "huggingface.co"
        assert "authorization" not in request.headers and request.headers["accept-encoding"] == "identity"
        return httpx2.Response(status, headers=headers, stream=httpx2.ByteStream(b"oversized"))

    with httpx2.Client(transport=httpx2.MockTransport(send), follow_redirects=False) as client, \
            pytest.raises(HTTPException) as error:
        v.fetch(client, v.HF + "/api/models/Qwen/Qwen3-8B", 4, time.monotonic() + 5)
    assert error.value.status_code == expected


@pytest.mark.parametrize("report", [hardware(driver="570.124.05"), hardware(context="container"), hardware(cc="sm_75"),
                                     hardware(context="wsl", driver="572.60"), hardware(vram_available=v.GIB),
                                     hardware(with_pool=False), hw.apple(), hw.amd_igpu_wsl(), hw.gb10()])
def test_ineligible_reports_do_not_grant_gpu(report):
    with pytest.raises(HTTPException) as err:
        v.eligible_devices(report)
    assert err.value.status_code == 409


def test_only_wsl2_with_windows_driver_and_observed_free_budget():
    report = hardware(context="wsl", driver="572.61")
    target, = v.eligible_devices(report)
    assert target["compute_capability"] == "8.9" and target["vram_total_bytes"] == 24 * v.GIB
    assert target["available_vram_bytes"] == 22 * v.GIB and "device_uuid" not in target
    report["system"]["wsl_version"]["value"] = 1
    with pytest.raises(HTTPException):
        v.eligible_devices(report)


@pytest.mark.parametrize("free,limit,percent", [(22, None, 80), (15, None, 58), (10, 6, 25)])
def test_budget_leaves_free_vram_for_display_and_respects_device_limit(free, limit, percent):
    report = hardware(vram_available=free * v.GIB, limit=limit * v.GIB if limit else None)
    target, = v.eligible_devices(report)
    assert target["gpu_memory_utilization_percent"] == percent
    assert target["vram_budget_bytes"] == target["vram_total_bytes"] * percent // 100 <= (free - 1) * v.GIB


def test_identical_nvidia_devices_are_not_bound_by_ordinal():
    report = hardware()
    devices = report["gpu_inventory"]["devices"]
    devices.append(copy.deepcopy(devices[0]) | {"id": "gpu-1"})
    with pytest.raises(HTTPException) as err:
        v.eligible_devices(report)
    assert err.value.status_code == 409


def test_owner_preview_selects_report_local_device_not_gpu0(monkeypatch):
    hub = HubFixture()
    report = hardware()
    devices = report["gpu_inventory"]["devices"]
    unavailable = copy.deepcopy(devices[0])
    unavailable["model"] = hw.observed("NVIDIA GeForce RTX 3080", "gpu-probe")
    unavailable["driver_version"] = hw.unknown("gpu-probe")
    devices[0]["id"] = "gpu-1"
    devices.insert(0, unavailable)
    request = dict(repo=REPO, revision=SHA, context_length=2048, report_id=report["report_id"])
    path = "/api/v1/hosts/host-test/card-routes/vllm"
    client = TestClient(app)
    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal, lambda: catalog.Principal("alice"))
    monkeypatch.setattr(v.c, "transaction", lambda _: nullcontext(None))
    monkeypatch.setattr(v, "owned_report", lambda conn, actor, req: report)
    monkeypatch.setattr(v, "fetch", lambda client, url, cap, deadline: hub.read(url, cap))
    answer = client.post(path, json=request)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["host_id"] == "host-test" and body["device_id"] == "gpu-1" and body["image"] == v.IMAGE["image"]
    assert body["model_bytes"] == sum(f["size_bytes"] for f in body["files"])
    assert "device_uuid" not in body and "device_index" not in body
    assert client.post(path, json=request | {"flags": ["--trust-remote-code"]}).status_code == 400
    assert client.post(path, json=request | {"revision": "main"}).status_code == 400
    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal, lambda: catalog.Principal("alice", "agent"))
    assert client.post(path, json=request).status_code == 403


def test_agent_and_server_pin_identical_publisher_artifact():
    path = ROOT.parent / "agent/src/compass_agent/plan_contracts/vllm-image.json"
    if not path.exists() and not (ROOT.parent / "agent").is_dir():
        pytest.skip("agent checkout absent in backend-only builds")
    assert json.loads(path.read_bytes()) == v.IMAGE
    assert v.IMAGE["platform"] == "linux/amd64" and v.IMAGE["image_bytes"] == 11465533671
