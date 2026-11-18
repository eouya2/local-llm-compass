"""Complete split-file pins through acquisition, private staging and both native runner modes."""
import copy
import os
import struct
import threading

import pytest

from compass_agent import model_cache, runner as runner_module, runner_artifacts
from compass_agent.chat_session import LlamaChatServer
from compass_agent.mlx_contract import check_model_files, model_checksum
from compass_agent.planning_validation import PlanError
from compass_agent.runner import LlamaRunner
from compass_agent.runner_contract import MAX_MODEL_BYTES, validate_request
from test_model_cache import Response
from test_runner import _fake_process, _linux, request, server_request
from test_runner_artifacts import checksum


def split_target(spec, original):
    revision = spec["model_artifact"]["version"]
    repo = "org/large-model"
    second = original.with_name("second.gguf")
    second.write_bytes(struct.pack("<4sIQQ", b"GGUF", 3, 0, 0) + b"second shard")
    files = [{"path": f"weights/model-0000{index}-of-00002.gguf",
              "source": f"https://huggingface.co/{repo}/resolve/{revision}/weights/model-0000{index}-of-00002.gguf",
              "checksum": checksum(path.read_bytes()), "size_bytes": path.stat().st_size}
             for index, path in enumerate((original, second), 1)]
    spec["model_files"] = files
    size = sum(item["size_bytes"] for item in files)
    spec["model_artifact"].update(source=f"https://huggingface.co/{repo}/tree/{revision}",
                                  checksum=model_checksum(repo, revision, files),
                                  installed_bytes=size, download_bytes=size)
    spec["model_layout"]["files"] = [
        {**{key: item[key] for key in ("path", "checksum", "size_bytes")}, "role": "weights"}
        for item in files]
    return [original, second]


@pytest.mark.parametrize("change", [
    lambda spec: spec["model_files"].pop(),
    lambda spec: spec["model_files"][1].update(checksum="sha256:" + "0" * 64),
    lambda spec: spec["model_files"][1].update(source="https://huggingface.co/org/large-model/resolve/main/x.gguf"),
    lambda spec: spec["model_files"].reverse(),
    lambda spec: spec["model_layout"]["files"].pop(),
])
def test_split_request_rejects_incomplete_or_unbound_files(tmp_path, change):
    spec, _, original = request(tmp_path)
    split_target(spec, original)
    validate_request(spec)
    change(spec)
    with pytest.raises(PlanError):
        validate_request(spec)


def test_rehashed_manifest_still_requires_all_named_shards(tmp_path):
    spec, _, original = request(tmp_path)
    split_target(spec, original)
    files = spec["model_files"][:1]
    spec["model_files"] = files
    spec["model_artifact"].update(checksum=model_checksum("org/large-model", "a" * 40, files),
                                  installed_bytes=files[0]["size_bytes"], download_bytes=files[0]["size_bytes"])
    with pytest.raises(PlanError):
        validate_request(spec)


def test_split_cache_downloads_all_reuses_verified_files_and_cancels(tmp_path, monkeypatch):
    spec, _, original = request(tmp_path)
    paths = split_target(spec, original)
    data = {item["source"]: path.read_bytes() for item, path in zip(spec["model_files"], paths)}
    calls = []

    def open_url(url, timeout, **kwargs):
        calls.append(url)
        return Response(data[url])

    monkeypatch.setattr(model_cache, "_open_url", open_url)
    digest = validate_request(spec)
    result = model_cache.acquire_model(spec, tmp_path / "cache", approved_digest=digest)
    assert calls == [item["source"] for item in spec["model_files"]]
    assert [path.read_bytes() for path in result["model_path"]] == [path.read_bytes() for path in paths]
    repeated = model_cache.acquire_model(spec, tmp_path / "cache", approved_digest=digest)
    assert repeated["cache_hit"] and repeated["attempts"] == 0
    assert len(calls) == 2
    stop = threading.Event()
    stop.set()
    with pytest.raises(PlanError, match="model_download_cancelled"):
        model_cache.acquire_model(spec, tmp_path / "other-cache", approved_digest=digest, cancel_event=stop)
    assert len(calls) == 2


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
@pytest.mark.parametrize("damage", ["missing", "tampered"])
def test_split_staging_checks_later_shards_and_cleans_private_files(tmp_path, monkeypatch, damage):
    spec, runtime, original = request(tmp_path)
    paths = split_target(spec, original)
    _linux(monkeypatch, runner_module)
    if damage == "missing":
        paths[1].unlink()
    else:
        paths[1].write_bytes(b"tampered second shard")
    job = tmp_path / "private-job"
    job.mkdir(mode=0o700)
    with pytest.raises(PlanError):
        runner_artifacts.stage_artifacts(spec, runtime, paths, job)
    assert list(job.iterdir()) == []
    assert original.exists()


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_single_inference_invokes_first_shard_and_tracks_every_identity(tmp_path, monkeypatch):
    spec, runtime, original = request(tmp_path)
    paths = split_target(spec, original)
    _linux(monkeypatch, runner_module)
    _fake_process(monkeypatch, runner_module)
    runner = LlamaRunner(spec, runtime, paths, tmp_path, approved_digest=validate_request(spec))
    runner.start()
    argv = runner._process._argv
    assert argv[argv.index("--model") + 1] == str(runner.job_dir / "model" / spec["model_files"][0]["path"])
    assert len(runner._model) == 2
    assert all((runner.job_dir / "model" / item["path"]).is_file() for item in spec["model_files"])
    runner.logs()["stderr"].write_text("generate: n_ctx = 256,\n")
    # Mutation through a cached hard link on a non-entrypoint shard cannot be accepted as success.
    with paths[1].open("ab") as stream:
        stream.write(b"changed")
    assert runner.wait()["error"] == "staged_model_modified"
    runner.close()


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_chat_invokes_first_shard_and_tracks_later_shard_mutations(tmp_path, monkeypatch):
    from test_chat_session import FakeLlama

    spec, runtime, original, _, extras = server_request(tmp_path)
    spec.pop("speculative")
    spec["session"] = {"mode": "chat", "idle_timeout_seconds": 60, "max_session_seconds": 600}
    paths = split_target(spec, original)
    _linux(monkeypatch, runner_module)
    fake = FakeLlama(monkeypatch)
    server = LlamaChatServer(spec, runtime, paths, tmp_path, approved_digest=validate_request(spec), extra_paths=extras)
    server.start()
    assert fake.argv[fake.argv.index("--model") + 1] == str(server.job_dir / "model" / spec["model_files"][0]["path"])
    assert len(server._identities) == 2
    with paths[1].open("ab") as stream:
        stream.write(b"changed")
    assert not server._model_unchanged()
    server.finish()
    assert server.wait()["error"] == "staged_model_modified"
    server.close()


def test_large_model_inspection_budget_is_not_old_128_gib_limit(tmp_path):
    spec, _, _ = request(tmp_path)
    spec["model_artifact"].update(download_bytes=MAX_MODEL_BYTES, installed_bytes=MAX_MODEL_BYTES)
    spec["model_layout"]["files"][0]["size_bytes"] = MAX_MODEL_BYTES
    validate_request(spec)
    assert runner_artifacts._budget(spec).limit > 2 * MAX_MODEL_BYTES


def test_mlx_manifest_accepts_512_files_but_not_513():
    revision, repo = "a" * 40, "org/model"
    names = ["config.json", *[f"model-{index:05d}.safetensors" for index in range(511)]]
    files = [{"path": name, "source": f"https://huggingface.co/{repo}/resolve/{revision}/{name}",
              "checksum": "sha256:" + "b" * 64, "size_bytes": 1} for name in names]
    check_model_files(repo, revision, files, len(files), model_checksum(repo, revision, files))
    extra = copy.deepcopy(files[-1])
    extra.update(path="z.safetensors", source=f"https://huggingface.co/{repo}/resolve/{revision}/z.safetensors")
    files.append(extra)
    with pytest.raises(PlanError, match="invalid_model_files"):
        check_model_files(repo, revision, files, len(files), model_checksum(repo, revision, files))


def test_leased_split_gguf_authorization_preserves_file_pins(tmp_path, monkeypatch):
    from compass_agent.job_worker import authorize, lease_runtime, select_profile
    from test_job_worker import MODEL, SETTINGS, TABLE, make_job

    spec, _, original = request(tmp_path)
    split_target(spec, original)
    artifact = spec["model_artifact"]
    model = {**MODEL, "source": artifact["source"], "revision": artifact["version"],
             "checksum": artifact["checksum"], "size_bytes": artifact["installed_bytes"],
             "files": spec["model_files"]}
    job = make_job()
    job["configuration"]["model_revision"] = model["revision"]
    _linux(monkeypatch, runner_module)
    platform = ("linux", "x86_64")
    profile = select_profile(TABLE, platform)
    leased, digest = authorize(
        {"job": job, "runtime": lease_runtime(profile), "model": model}, TABLE, platform, SETTINGS)
    assert leased["model_files"] == model["files"]
    assert leased["model_artifact"]["checksum"] == model["checksum"]
    assert validate_request(leased) == digest


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_split_draft_preserves_its_names_and_tracks_all_files(tmp_path, monkeypatch):
    from test_runner import FakeServer

    spec, runtime, target, draft, extras = server_request(tmp_path, gpu=False)
    draft_spec = {"model_artifact": spec["speculative"]["draft"], "model_layout": copy.deepcopy(spec["model_layout"])}
    draft_paths = split_target(draft_spec, draft)
    spec["speculative"]["draft_files"] = draft_spec["model_files"]
    _linux(monkeypatch, runner_module)
    fake = FakeServer(monkeypatch, runner_module, log="srv load_model: initializing, n_ctx_slot = 256,\n")
    runner = LlamaRunner(spec, runtime, target, tmp_path, approved_digest=validate_request(spec),
                         extra_paths=extras, draft_path=draft_paths)
    runner.start()
    entry = runner.job_dir / "draft" / draft_spec["model_files"][0]["path"]
    assert fake.argv[fake.argv.index("--model-draft") + 1] == str(entry)
    assert len(runner._model) == 3
    assert runner.wait()["state"] == "succeeded"
    runner.close()


def test_corrupt_cached_nonentry_shard_is_not_reused(tmp_path, monkeypatch):
    spec, _, original = request(tmp_path)
    paths = split_target(spec, original)
    data = {item["source"]: path.read_bytes() for item, path in zip(spec["model_files"], paths)}
    calls = []

    def open_url(url, timeout, **kwargs):
        calls.append(url)
        return Response(data[url])

    monkeypatch.setattr(model_cache, "_open_url", open_url)
    digest = validate_request(spec)
    cached = model_cache.acquire_model(spec, tmp_path / "cache", approved_digest=digest)
    second = cached["model_path"][1]
    content = bytearray(second.read_bytes())
    content[-1] ^= 1
    second.write_bytes(content)
    with pytest.raises(PlanError):
        model_cache.acquire_model(spec, tmp_path / "cache", approved_digest=digest)
    assert len(calls) == 2
    assert second.read_bytes() == content
