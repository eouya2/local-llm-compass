"""Real private cache files, cross-process activity and explicit deletion boundaries."""

from copy import deepcopy
import errno
import multiprocessing
import os
from pathlib import Path

import pytest

from compass_agent import cache_manager, model_cache, runner_contract
from compass_agent.cache_manager import cache_in_use, delete_cache, inspect_cache
from compass_agent.cache_manager import (
    cache_job_origin, comparison_download_bytes, delete_comparison_cleanup,
    preview_comparison_cleanup, snapshot_comparison_cache,
)
from compass_agent.planning_validation import PlanError, canonical_digest
from compass_agent.runner_contract import validate_request
from test_model_cache import Response, symlink_or_skip
from test_runner import request


def private_file(path, body=b"cached bytes"):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(body)
    path.chmod(0o600)
    return path


def legacy_entry(root, key="a" * 64, name="model.gguf", body=b"cached bytes"):
    root.mkdir(mode=0o700, exist_ok=True)
    return private_file(root / key / name, body)


def hold_cache(root, entered, release):
    with cache_in_use(root):
        entered.set()
        if not release.wait(15):
            raise RuntimeError("parent did not release cache user")


def attempt_delete(root, result):
    try:
        result.put(delete_cache(root, ["*"]))
    except PlanError as error:
        result.put(error.code)


def test_native_job_use_is_shared_but_deletion_fails_in_another_process(tmp_path):
    root = tmp_path / "cache"
    path = legacy_entry(root)
    context = multiprocessing.get_context("spawn")
    entered, release = context.Event(), context.Event()
    user = context.Process(target=hold_cache, args=(root, entered, release))
    user.start()
    try:
        assert entered.wait(10), "cache user must acquire its cross-process lock"
        with cache_in_use(root):
            with cache_in_use(root):
                assert inspect_cache(root)["busy"] is True
                result = context.Queue()
                remover = context.Process(target=attempt_delete, args=(root, result))
                remover.start()
                remover.join(10)
                try:
                    assert not remover.is_alive(), "busy deletion must not wait for a job"
                    assert remover.exitcode == 0
                    assert result.get(timeout=2) == "cache_busy"
                finally:
                    if remover.is_alive():
                        remover.terminate()
                        remover.join(5)
                    result.close()
        assert path.read_bytes() == b"cached bytes"
    finally:
        release.set()
        user.join(10)
        if user.is_alive():
            user.terminate()
            user.join(5)
    assert user.exitcode == 0
    assert inspect_cache(root)["busy"] is False
    assert delete_cache(root, ["*"])["removed_bytes"] == len(b"cached bytes")


def test_exclusive_deletion_prevents_new_users_and_inventory_reports_busy(tmp_path):
    root = tmp_path / "cache"
    path = legacy_entry(root)
    with cache_manager._activity(root, exclusive=True):
        with pytest.raises(PlanError, match="cache_busy"):
            with cache_in_use(root):
                pytest.fail("exclusive deletion must exclude a new job")
        assert inspect_cache(root) == {"entries": [], "size_bytes": 0, "busy": True}
    assert path.exists()


def test_inventory_is_offline_and_legacy_bytes_remain_unknown_and_usable(tmp_path, monkeypatch):
    spec, _, source = request(tmp_path)
    root = tmp_path / "cache"
    key = canonical_digest(spec["model_artifact"]).removeprefix("sha256:")
    path = legacy_entry(root, key, body=source.read_bytes())
    monkeypatch.setattr(model_cache, "_open_url", lambda *a, **kw: pytest.fail("unexpected network"))
    snapshot = inspect_cache(root)
    assert snapshot["size_bytes"] == source.stat().st_size
    assert snapshot["entries"] == [{"entry_id": key, "name": "Unknown cache / " + key,
                                     "kind": "unknown", "version": None,
                                     "size_bytes": source.stat().st_size, "partial": False}]
    hit = model_cache.acquire_model(spec, root, approved_digest=validate_request(spec))
    assert hit["cache_hit"] is True and hit["attempts"] == 0
    assert hit["model_path"] == path
    entry = inspect_cache(root)["entries"][0]
    assert entry["kind"] == "model" and entry["name"] == spec["model_artifact"]["name"]
    assert entry["version"] == spec["model_artifact"]["version"]


def test_selected_delete_preserves_runtime_and_noncache_state_then_reacquires(tmp_path, monkeypatch):
    spec, runtime, model = request(tmp_path)
    root = tmp_path / "cache"
    calls = []

    def response(url, timeout, **options):
        calls.append(url)
        return Response(runtime.read_bytes() if url == spec["runtime_artifact"]["source"] else model.read_bytes())

    monkeypatch.setattr(model_cache, "_open_url", response)
    approval = validate_request(spec)
    acquired = model_cache.acquire_model(spec, root, approved_digest=approval)
    cached_runtime = model_cache.acquire_runtime(spec, root, approved_digest=approval)
    for name in ("environment", "history", "adapters", "credentials"):
        private_file(root / name / "keep", b"not cache")
    private_file(root / "config.json", b"not cache")
    lock_identity = (root / cache_manager.LOCK_NAME).stat().st_ino
    inventory = inspect_cache(root)
    selected = next(item for item in inventory["entries"] if item["kind"] == "model")
    assert inventory["size_bytes"] == len(model.read_bytes()) + len(runtime.read_bytes())
    result = delete_cache(root, [selected["entry_id"]])
    assert result == {"deleted": [selected["entry_id"]], "removed_bytes": model.stat().st_size,
                      "remaining_bytes": runtime.stat().st_size}
    assert not acquired["model_path"].exists()
    assert cached_runtime["runtime_path"].read_bytes() == runtime.read_bytes()
    again = model_cache.acquire_model(spec, root, approved_digest=approval)
    assert again["cache_hit"] is False and again["model_path"].read_bytes() == model.read_bytes()
    assert len(calls) == 3
    assert delete_cache(root, ["*"])["remaining_bytes"] == 0
    assert (root / cache_manager.LOCK_NAME).stat().st_ino == lock_identity
    for name in ("environment", "history", "adapters", "credentials"):
        assert (root / name / "keep").read_bytes() == b"not cache"
    assert (root / "config.json").read_bytes() == b"not cache"


def test_download_holds_activity_during_stream_and_cleanup(tmp_path, monkeypatch):
    spec, _, model = request(tmp_path)
    root = tmp_path / "cache"
    checked = []

    def during_read():
        with pytest.raises(PlanError, match="cache_busy"):
            delete_cache(root, ["*"])
        checked.append(True)

    monkeypatch.setattr(model_cache, "_open_url", lambda *a, **kw: Response(model.read_bytes(), on_read=during_read))
    result = model_cache.acquire_model(spec, root, approved_digest=validate_request(spec))
    assert checked and result["model_path"].read_bytes() == model.read_bytes()
    assert inspect_cache(root)["busy"] is False


def test_mlx_files_are_one_deletable_group_and_incomplete_group_is_partial(tmp_path, monkeypatch):
    from test_mlx_runner import inputs
    from urllib.parse import urlsplit, unquote

    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "arm64")
    spec, runtime, wheels, sources, job = inputs(tmp_path)
    source_root = runtime.parent
    root = tmp_path / "cache"
    checked = []

    def response(url, timeout, **options):
        with pytest.raises(PlanError, match="cache_busy"):
            delete_cache(root, ["*"])
        checked.append(True)
        return Response((source_root / Path(unquote(urlsplit(url).path)).name).read_bytes())

    monkeypatch.setattr(model_cache, "_open_url", response)
    result = model_cache.acquire_model_files(spec, root, approved_digest=validate_request(spec))
    snapshot = inspect_cache(root)
    assert len(checked) == len(sources)
    assert len(snapshot["entries"]) == 1
    entry = snapshot["entries"][0]
    assert entry["kind"] == "model" and entry["partial"] is False
    assert entry["size_bytes"] == sum(path.stat().st_size for path in sources)
    assert entry["name"] == spec["model"]["name"] and entry["version"] == spec["model"]["revision"]
    missing = result["model_paths"][0]
    missing.unlink()
    missing.parent.rmdir()
    snapshot = inspect_cache(root)
    assert len(snapshot["entries"]) == 1 and snapshot["entries"][0]["partial"] is True
    deleted = delete_cache(root, [snapshot["entries"][0]["entry_id"]])
    assert deleted["remaining_bytes"] == 0
    assert all(not path.exists() for path in result["model_paths"])


def test_partial_and_orphan_staging_are_explicitly_removable(tmp_path):
    root = tmp_path / "cache"
    root.mkdir(mode=0o700)
    key = "b" * 64
    partial = private_file(root / f".{key}.partial", b"prefix")
    staging = private_file(root / ".partial-abcdef12" / "model.file", b"orphan")
    empty = root / ("c" * 64)
    empty.mkdir(mode=0o700)
    snapshot = inspect_cache(root)
    assert len(snapshot["entries"]) == 3
    assert all(entry["partial"] for entry in snapshot["entries"])
    result = delete_cache(root, ["*"])
    assert result["removed_bytes"] == 12 and result["remaining_bytes"] == 0
    assert not partial.exists() and not staging.parent.exists() and not empty.exists()


def test_complete_entry_and_kept_prefix_are_one_selection(tmp_path):
    root = tmp_path / "cache"
    path = legacy_entry(root)
    prefix = private_file(root / f".{path.parent.name}.partial", b"prefix")
    snapshot = inspect_cache(root)
    assert len(snapshot["entries"]) == 1
    entry = snapshot["entries"][0]
    assert entry["partial"] is True and entry["size_bytes"] == path.stat().st_size + prefix.stat().st_size
    assert delete_cache(root, [entry["entry_id"]])["removed_bytes"] == entry["size_bytes"]
    assert not prefix.exists() and not path.parent.exists()


@pytest.mark.parametrize("selection", [None, [], "*", ["*", "a" * 64], ["a" * 64, "a" * 64],
                                       ["../environment"], ["not-present"], [True]])
def test_invalid_selection_never_removes_even_one_valid_entry(tmp_path, selection):
    root = tmp_path / "cache"
    path = legacy_entry(root)
    with pytest.raises(PlanError, match="cache_invalid_selection"):
        delete_cache(root, selection)
    assert path.read_bytes() == b"cached bytes"
    if isinstance(selection, list) and selection == ["not-present"]:
        with pytest.raises(PlanError, match="cache_invalid_selection"):
            delete_cache(root, [path.parent.name, "not-present"])
        assert path.exists()


@pytest.mark.parametrize("component", ["root", "ancestor", "entry", "payload", "partial", "lock", "metadata"])
def test_symlinks_are_rejected_without_touching_targets(tmp_path, component):
    root = tmp_path / "cache"
    target = tmp_path / "outside"
    target.mkdir(mode=0o700)
    protected = private_file(target / "model.gguf", b"protected")
    if component == "root":
        symlink_or_skip(root, target, directory=True)
    elif component == "ancestor":
        alias = tmp_path / "alias"
        symlink_or_skip(alias, tmp_path, directory=True)
        root = alias / "cache"
    else:
        root.mkdir(mode=0o700)
        if component == "entry":
            symlink_or_skip(root / ("a" * 64), target, directory=True)
        elif component == "payload":
            entry = root / ("a" * 64)
            entry.mkdir(mode=0o700)
            symlink_or_skip(entry / "model.gguf", protected)
        elif component == "partial":
            symlink_or_skip(root / ("." + "a" * 64 + ".partial"), protected)
        elif component == "lock":
            symlink_or_skip(root / cache_manager.LOCK_NAME, protected)
        else:
            legacy_entry(root)
            symlink_or_skip(root / cache_manager.METADATA_NAME, target, directory=True)
    with pytest.raises(PlanError):
        delete_cache(root, ["*"])
    assert protected.read_bytes() == b"protected"
    assert sorted(path.name for path in target.iterdir()) == ["model.gguf"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX ownership and permissions")
@pytest.mark.parametrize("component", ["root", "entry", "payload", "partial", "lock"])
def test_nonprivate_components_are_preserved(tmp_path, component):
    root = tmp_path / "cache"
    path = legacy_entry(root)
    target = {"root": root, "entry": path.parent, "payload": path}.get(component)
    if component == "partial":
        target = private_file(root / ("." + "b" * 64 + ".partial"))
    elif component == "lock":
        target = private_file(root / cache_manager.LOCK_NAME)
    target.chmod(0o755 if target.is_dir() else 0o644)
    with pytest.raises(PlanError, match="cache_unsafe_path"):
        delete_cache(root, ["*"])
    assert path.exists() and target.exists()


def test_foreign_contents_in_recognized_entry_prevent_all_deletion(tmp_path):
    root = tmp_path / "cache"
    first = legacy_entry(root)
    second = legacy_entry(root, "b" * 64)
    note = private_file(second.parent / "user-note", b"keep")
    with pytest.raises(PlanError, match="cache_unsafe_entry"):
        delete_cache(root, ["*"])
    assert first.exists() and second.exists() and note.read_bytes() == b"keep"


def test_missing_cache_inventory_does_not_create_directories(tmp_path):
    root = tmp_path / "does-not-exist" / "cache"
    assert inspect_cache(root) == {"entries": [], "size_bytes": 0, "busy": False}
    assert delete_cache(root, ["*"]) == {"deleted": [], "removed_bytes": 0, "remaining_bytes": 0}
    assert not root.parent.exists()


def test_full_disk_provenance_failure_does_not_invalidate_cache_hit(tmp_path, monkeypatch):
    spec, _, model = request(tmp_path)
    root = tmp_path / "cache"
    key = canonical_digest(spec["model_artifact"]).removeprefix("sha256:")
    path = legacy_entry(root, key, body=model.read_bytes())

    def no_metadata(*args, **kwargs):
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(model_cache, "record_provenance", no_metadata)
    monkeypatch.setattr(model_cache, "_open_url", lambda *a, **kw: pytest.fail("unexpected network"))
    result = model_cache.acquire_model(spec, root, approved_digest=validate_request(spec))
    assert result["cache_hit"] is True and result["model_path"] == path
    assert inspect_cache(root)["entries"][0]["kind"] == "unknown"


def test_deleting_a_kept_partial_restarts_next_acquisition_at_zero(tmp_path, monkeypatch):
    spec, _, model = request(tmp_path)
    root = tmp_path / "cache"
    responses = iter([Response(model.read_bytes(), fail_after=1), Response(model.read_bytes())])
    offsets = []

    def response(url, timeout, *, start=0, **options):
        offsets.append(start)
        return next(responses)

    monkeypatch.setattr(model_cache, "_open_url", response)
    approval = validate_request(spec)
    with pytest.raises(PlanError, match="model_download_failed"):
        model_cache.acquire_model(spec, root, approved_digest=approval, max_attempts=1)
    inventory = inspect_cache(root)
    assert len(inventory["entries"]) == 1
    entry = inventory["entries"][0]
    assert entry["kind"] == "model" and entry["partial"] is True and entry["size_bytes"] == 7
    assert delete_cache(root, [entry["entry_id"]])["removed_bytes"] == 7
    result = model_cache.acquire_model(spec, root, approved_digest=approval)
    assert result["model_path"].read_bytes() == model.read_bytes()
    assert result["cache_hit"] is False and offsets == [0, 0]


def test_malformed_advisory_metadata_does_not_hide_or_read_legacy_payload(tmp_path, monkeypatch):
    root = tmp_path / "cache"
    path = legacy_entry(root)
    private_file(root / cache_manager.METADATA_NAME / (path.parent.name + ".json"), b"{invalid")
    # Inventory must not hash, load, execute, or even open model payload bytes.
    original_open = os.open

    def metadata_only(target, *args, **kwargs):
        assert Path(target).name != "model.gguf", "inventory opened a model payload"
        return original_open(target, *args, **kwargs)

    monkeypatch.setattr(os, "open", metadata_only)
    entry = inspect_cache(root)["entries"][0]
    assert entry["kind"] == "unknown" and entry["size_bytes"] == len(b"cached bytes")
    assert delete_cache(root, [entry["entry_id"]])["remaining_bytes"] == 0


def test_foreign_staging_like_directories_are_not_cache_entries(tmp_path):
    root = tmp_path / "cache"
    root.mkdir(mode=0o700)
    foreign = private_file(root / ".partial-someone-else" / "model.gguf", b"keep")
    assert inspect_cache(root)["entries"] == []
    assert delete_cache(root, ["*"])["deleted"] == []
    assert foreign.read_bytes() == b"keep"


@pytest.mark.skipif(os.name != "posix", reason="POSIX ownership check")
def test_cache_owned_by_another_account_is_never_inspected_or_deleted(tmp_path, monkeypatch):
    root = tmp_path / "cache"
    path = legacy_entry(root)
    owner = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: owner + 1)
    with pytest.raises(PlanError, match="cache_unsafe_path"):
        inspect_cache(root)
    with pytest.raises(PlanError, match="cache_unsafe_path"):
        delete_cache(root, ["*"])
    assert path.read_bytes() == b"cached bytes"


def test_concurrent_metadata_refresh_never_invalidates_a_verified_cache_hit(tmp_path, monkeypatch):
    spec, _, model = request(tmp_path)
    root = tmp_path / "cache"
    monkeypatch.setattr(model_cache, "_open_url", lambda *a, **kw: Response(model.read_bytes()))
    approval = validate_request(spec)
    first = model_cache.acquire_model(spec, root, approved_digest=approval)
    metadata = root / cache_manager.METADATA_NAME / (first["cache_key"] + ".json")
    replacement = private_file(metadata.parent / ".concurrent-refresh", metadata.read_bytes())
    original_open = os.open
    replaced = []

    def replace_before_open(path, *args, **kwargs):
        if Path(path) == metadata and not replaced:
            os.replace(replacement, metadata)
            replaced.append(True)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", replace_before_open)
    monkeypatch.setattr(model_cache, "_open_url", lambda *a, **kw: pytest.fail("unexpected network"))
    hit = model_cache.acquire_model(spec, root, approved_digest=approval)
    assert replaced and hit["cache_hit"] is True and hit["model_path"] == first["model_path"]


def model_plan(spec):
    """Generated-plan wire shapes for our real, small validated acquisition requests."""
    runtime = dict(spec["runtime_artifact"], extra_artifacts=spec.get("runtime_extras", []))
    if "model_files" in spec or "model_artifact" in spec:
        model = dict(spec["model_artifact"], format="gguf", size_bytes=spec["model_artifact"]["download_bytes"])
        if "model_files" in spec:
            model["files"] = spec["model_files"]
    else:
        model = dict(spec["model"], format="mlx")
    return {"changes": [{"kind": "package", "privilege": "user", "runtime": runtime,
                         "download_bytes": sum(item["download_bytes"] for item in
                                               [runtime, *runtime["extra_artifacts"]])},
                        {"kind": "model", "privilege": "user", "model": model, "download_bytes": model["size_bytes"]}]}


def separate_plan(loser):
    winner = deepcopy(loser)
    runtime, model = winner["changes"][0]["runtime"], winner["changes"][1]["model"]
    for index, item in enumerate([runtime, *runtime["extra_artifacts"], *model.get("files", [model])]):
        item["source"] += "-other"
        item["checksum"] = f"sha256:{index + 1:064x}"
    return winner


def comparison_request(tmp_path, monkeypatch):
    spec, runtime, model = request(tmp_path)
    data = {spec["runtime_artifact"]["source"]: runtime.read_bytes(),
            spec["model_artifact"]["source"]: model.read_bytes()}
    monkeypatch.setattr(model_cache, "_open_url", lambda url, *a, **kw: Response(data[url]))
    return spec, model_plan(spec), tmp_path / "cache"


def preview(root, before, loser, winner=None):
    return preview_comparison_cleanup(root, before, winner or separate_plan(loser), loser, losing_job_id="loser")


def test_comparison_cache_removes_only_confirmed_new_losing_pins(tmp_path, monkeypatch):
    spec, loser, root = comparison_request(tmp_path, monkeypatch)
    winner = separate_plan(loser)
    approval = validate_request(spec)
    before = snapshot_comparison_cache(root)
    # Identical display names are not identity. A third job, normal cache files and
    # a 'system' archive outside the dedicated cache are not in the offered list.
    outside = private_file(tmp_path / "installed" / "runtime.archive", b"not managed")
    other = legacy_entry(root, "b" * 64)
    with cache_job_origin("loser"):
        runtime = model_cache.acquire_runtime(spec, root, approved_digest=approval)["runtime_path"]
        model = model_cache.acquire_model(spec, root, approved_digest=approval)["model_path"]
    view = preview(root, before, loser, winner)
    assert {(r.kind, r.name, r.size_bytes) for r in view.entries} == {
        ("runtime", spec["runtime_artifact"]["name"], runtime.stat().st_size),
        ("model", spec["model_artifact"]["name"], model.stat().st_size)}
    for selection in (["*"], [], [other.parent.name], [view.entries[0].entry_id, "../installed"]):
        with pytest.raises(PlanError, match="cache_invalid_selection"):
            delete_comparison_cleanup(root, view, selection)
    assert model.exists() and runtime.exists()
    chosen = next(r for r in view.entries if r.kind == "runtime")
    assert delete_comparison_cleanup(root, view, [chosen.entry_id]) == {
        "deleted": [chosen.entry_id], "removed_bytes": chosen.size_bytes}
    assert not runtime.exists() and model.exists() and outside.exists() and other.exists()
    with pytest.raises(PlanError, match="cache_comparison_changed"):
        delete_comparison_cleanup(root, view, [chosen.entry_id])


def test_comparison_winner_preexisting_and_other_job_claim_all_protected(tmp_path, monkeypatch):
    spec, loser, root = comparison_request(tmp_path, monkeypatch)
    approval = validate_request(spec)
    with cache_job_origin("earlier"):
        runtime = model_cache.acquire_runtime(spec, root, approved_digest=approval)["runtime_path"]
    before = snapshot_comparison_cache(root)
    with cache_job_origin("loser"):
        model_cache.acquire_runtime(spec, root, approved_digest=approval)
        model = model_cache.acquire_model(spec, root, approved_digest=approval)["model_path"]
    winner = separate_plan(loser)
    assert [r.entry_id for r in preview(root, before, loser, winner).entries] == [model.parent.name]
    # Same pinned content, even under a different URL, is retained for the winner.
    winner["changes"][1]["model"]["checksum"] = spec["model_artifact"]["checksum"]
    assert preview(root, before, loser, winner).entries == ()
    assert preview_comparison_cleanup(root, before, separate_plan(loser), loser, losing_job_id="unrelated").entries == ()
    assert runtime.exists() and model.exists()


def test_local_winner_pin_protects_a_leased_loser_file(tmp_path, monkeypatch):
    spec, losing_plan, root = comparison_request(tmp_path, monkeypatch)
    before = snapshot_comparison_cache(root)
    approval = validate_request(spec)
    with cache_job_origin("loser"):
        model_cache.acquire_runtime(spec, root, approved_digest=approval)
        model_cache.acquire_model(spec, root, approved_digest=approval)
    for invalid in (None, set(), {"no digest"}):
        with pytest.raises(PlanError, match="cache_unpinned_plan"):
            cache_manager.preview_lease_loser_cleanup(root, before, losing_plan, losing_job_id="loser",
                                                       protected_checksums=invalid)
    view = cache_manager.preview_lease_loser_cleanup(root, before, losing_plan, losing_job_id="loser",
                                                      protected_checksums={spec["model_artifact"]["checksum"]})
    assert [entry.kind for entry in view.entries] == ["runtime"]


@pytest.mark.parametrize("change", ["used", "anonymous", "replaced", "hardlink", "foreign", "symlink"])
def test_comparison_confirmation_revalidates_all_members_before_removal(tmp_path, monkeypatch, change):
    spec, loser, root = comparison_request(tmp_path, monkeypatch)
    approval = validate_request(spec)
    before = snapshot_comparison_cache(root)
    with cache_job_origin("loser"):
        runtime = model_cache.acquire_runtime(spec, root, approved_digest=approval)["runtime_path"]
        model = model_cache.acquire_model(spec, root, approved_digest=approval)["model_path"]
    view = preview(root, before, loser)
    assert len(view.entries) == 2
    outside = private_file(tmp_path / "unmanaged" / "original", model.read_bytes())
    if change == "used":
        with cache_job_origin("some-other-job"):
            model_cache.acquire_model(spec, root, approved_digest=approval)
        # Reacquisition by the loser cannot restore sole ownership.
        with cache_job_origin("loser"):
            model_cache.acquire_model(spec, root, approved_digest=approval)
    elif change == "anonymous":
        model_cache.acquire_model(spec, root, approved_digest=approval)
    elif change == "replaced":
        replacement = private_file(tmp_path / "replacement", model.read_bytes())
        os.replace(replacement, model)
    elif change == "hardlink":
        os.link(model, tmp_path / "retained-job-link")
    elif change == "foreign":
        private_file(model.parent / "not-a-cache-payload")
    else:
        model.unlink()
        symlink_or_skip(model, outside)
    with pytest.raises(PlanError):
        delete_comparison_cleanup(root, view, [runtime.parent.name, model.parent.name])
    assert model.exists() and runtime.exists() and outside.exists()


def test_comparison_busy_unknown_plan_and_different_cache_fail_closed(tmp_path, monkeypatch):
    spec, loser, root = comparison_request(tmp_path, monkeypatch)
    before = snapshot_comparison_cache(root)
    with cache_job_origin("loser"):
        model = model_cache.acquire_model(spec, root, approved_digest=validate_request(spec))["model_path"]
    view = preview(root, before, loser)
    with cache_in_use(root):
        for action in (lambda: snapshot_comparison_cache(root), lambda: preview(root, before, loser),
                       lambda: delete_comparison_cleanup(root, view, [model.parent.name])):
            with pytest.raises(PlanError, match="cache_busy"):
                action()
    with pytest.raises(PlanError, match="cache_comparison_changed"):
        delete_comparison_cleanup(tmp_path / "wrong", view, [model.parent.name])
    bad = deepcopy(loser)
    del bad["changes"][0]["runtime"]["extra_artifacts"]
    assert comparison_download_bytes(before, loser, bad) is None
    with pytest.raises(PlanError, match="cache_unpinned_plan"):
        preview(root, before, loser, bad)
    assert model.exists()


@pytest.mark.parametrize("protection", ["none", "prefix", "incomplete-manifest", "winner-file", "used-wheel"])
def test_comparison_mlx_snapshot_and_wheels_with_real_acquisition(tmp_path, monkeypatch, protection):
    from test_mlx_runner import inputs
    from urllib.parse import urlsplit, unquote

    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "arm64")
    spec, runtime, wheels, sources, job = inputs(tmp_path)
    data = {spec["runtime_artifact"]["source"]: runtime.read_bytes()}
    for group in (spec["runtime_extras"], spec["model"]["files"]):
        for item in group:
            data[item["source"]] = (runtime.parent / Path(unquote(urlsplit(item["source"]).path)).name).read_bytes()
    monkeypatch.setattr(model_cache, "_open_url", lambda url, *a, **kw: Response(data[url]))
    loser = model_plan(spec)
    winner = separate_plan(loser)
    root = tmp_path / "cache"
    root.mkdir(mode=0o700)
    approval = validate_request(spec)
    if protection == "prefix":
        first_key = canonical_digest(spec["model"]["files"][0]).removeprefix("sha256:")
        private_file(root / f".{first_key}.partial", sources[0].read_bytes()[:1])
    if protection == "incomplete-manifest":
        # Leave one complete shard and provenance for the missing siblings. The
        # eventual whole-group ID changes and cannot grant ownership of the group.
        first = model_cache.acquire_model_files(spec, root, approved_digest=approval)["model_paths"]
        for path in first[1:]:
            path.unlink()
            path.parent.rmdir()
    before = snapshot_comparison_cache(root)
    expected = sum(len(body) for body in data.values())
    if protection == "incomplete-manifest":
        expected -= sources[0].stat().st_size
    assert comparison_download_bytes(before, loser, loser) == expected
    with cache_job_origin("loser"):
        retained = model_cache.acquire_runtime(spec, root, approved_digest=approval)["runtime_path"]
        extras = [model_cache.acquire_runtime(spec, root, approved_digest=approval, extra_index=index)["runtime_path"]
                  for index in range(len(wheels))]
        result = model_cache.acquire_model_files(spec, root, approved_digest=approval)
    if protection == "winner-file":
        winner["changes"][1]["model"]["files"][1] = loser["changes"][1]["model"]["files"][1]
    if protection == "used-wheel":
        with cache_job_origin("third-job"):
            model_cache.acquire_runtime(spec, root, approved_digest=approval, extra_index=0)
    view = preview(root, before, loser, winner)
    runtime_ids = {r.entry_id for r in view.entries if r.kind == "runtime"}
    assert runtime_ids == {retained.parent.name, *(p.parent.name for p in
                                                   (extras[1:] if protection == "used-wheel" else extras))}
    models = [r for r in view.entries if r.kind == "model"]
    if protection in {"none", "used-wheel"}:
        assert len(models) == 1 and models[0].size_bytes == sum(p.stat().st_size for p in sources)
    else:
        assert models == []
    delete_comparison_cleanup(root, view, [r.entry_id for r in view.entries])
    assert all(p.exists() == (not models) for p in result["model_paths"])
    assert extras[0].exists() == (protection == "used-wheel")
    assert job.exists() and runtime.exists() and all(p.exists() for p in wheels + sources)


def test_comparison_winners_speculative_draft_is_never_a_losing_model(tmp_path, monkeypatch):
    spec, loser, root = comparison_request(tmp_path, monkeypatch)
    before = snapshot_comparison_cache(root)
    with cache_job_origin("loser"):
        model_cache.acquire_model(spec, root, approved_digest=validate_request(spec))
    winner = separate_plan(loser)
    draft = loser["changes"][1]["model"]
    winner["changes"].append({"kind": "model", "privilege": "user", "download_bytes": draft["size_bytes"],
                              "speculative": {"draft_model": draft, "num_draft_tokens": 3}})
    assert preview(root, before, loser, winner).entries == ()


def test_comparison_racing_initial_claim_never_yields_an_exclusive_owner(tmp_path, monkeypatch):
    spec, loser, root = comparison_request(tmp_path, monkeypatch)
    before = snapshot_comparison_cache(root)
    artifact = spec["model_artifact"]
    group = canonical_digest(artifact).removeprefix("sha256:")

    def shared_use():
        cache_manager.record_provenance(root, [artifact], kind="model", name=artifact["name"],
                                        version=artifact["version"], group_id=group)

    real_write = cache_manager._write_metadata
    interrupted = []

    def interleave(directory, destination, record, *, replace):
        if not interrupted:
            interrupted.append(True)
            with cache_job_origin("another-job"):
                shared_use()
        return real_write(directory, destination, record, replace=replace)

    monkeypatch.setattr(cache_manager, "_write_metadata", interleave)
    with cache_job_origin("loser"):
        path = model_cache.acquire_model(spec, root, approved_digest=validate_request(spec))["model_path"]
    assert interrupted and path.exists() and preview(root, before, loser).entries == ()
    assert preview_comparison_cleanup(root, before, separate_plan(loser), loser,
                                      losing_job_id="another-job").entries == ()


def test_comparison_full_volume_hit_revokes_owner_even_if_metadata_cannot_be_rewritten(tmp_path, monkeypatch):
    spec, loser, root = comparison_request(tmp_path, monkeypatch)
    before = snapshot_comparison_cache(root)
    approval = validate_request(spec)
    with cache_job_origin("loser"):
        model = model_cache.acquire_model(spec, root, approved_digest=approval)["model_path"]
    view = preview(root, before, loser)
    assert len(view.entries) == 1

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(cache_manager, "_write_metadata", full)
    monkeypatch.setattr(cache_manager.tempfile, "mkstemp", full)
    with cache_job_origin("third-job"):
        assert model_cache.acquire_model(spec, root, approved_digest=approval)["cache_hit"]
    assert preview(root, before, loser).entries == ()
    with pytest.raises(PlanError, match="cache_comparison_changed"):
        delete_comparison_cleanup(root, view, [model.parent.name])
    assert model.exists()
