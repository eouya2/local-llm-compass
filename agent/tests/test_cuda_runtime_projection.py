"""Synthetic installed bytes only: never install wheels or import a framework."""

import hashlib
import io
import os
import struct
import sys
import zipfile

import pytest

from compass_agent import cuda_runtime_projection as projection
from compass_agent.plan_contracts.cuda_training_contract import CUDA_TRAINING_CWD_POLICY, PROFILES
from compass_agent.planning_validation import PlanError

MACHINE = 62  # ELF e_machine of the active profile (set by the ``profile`` fixture)


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def elf(*, runpath=None, tag=29, needed=None):
    strings = bytearray(b"\0")
    dynamic = []
    for kind, text in ((tag, runpath), (1, needed)):
        if text is not None:
            dynamic.append((kind, len(strings)))
            strings.extend(text.encode() + b"\0")
    string_offset = 176
    dynamic_offset = string_offset + len(strings)
    dynamic.extend([(5, 0x1000 + string_offset), (10, len(strings)), (0, 0)])
    size = dynamic_offset + 16 * len(dynamic)
    header = bytearray(64)
    header[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HHI", header, 16, 3, MACHINE, 1)
    struct.pack_into("<Q", header, 32, 64)
    struct.pack_into("<H", header, 52, 64)
    struct.pack_into("<HH", header, 54, 56, 2)
    header.extend(struct.pack("<IIQQQQQQ", 1, 4, 0, 0x1000, 0, size, size, 1))
    header.extend(struct.pack("<IIQQQQQQ", 2, 4, dynamic_offset, 0x1000 + dynamic_offset,
                              0, 16 * len(dynamic), 16 * len(dynamic), 1))
    header.extend(strings)
    header.extend(b"".join(struct.pack("<qQ", *item) for item in dynamic))
    return bytes(header)


@pytest.fixture(params=sorted(PROFILES))
def profile(request, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "MACHINE", PROFILES[request.param]["elf_machine"])
    return request.param


@pytest.fixture
def rules(profile):
    return PROFILES[profile]


@pytest.fixture
def installed(tmp_path, monkeypatch, profile, rules):
    # One synthetic owner substitutes request/ownership routing; byte pins, ELF
    # parsing and closure validation remain the production implementations.
    calls = []
    monkeypatch.setattr(projection, "validate_request", lambda spec: calls.append(spec))
    monkeypatch.setattr(projection, "_cuda_training_wheel_excluded_member",
                        lambda artifact, member: member in rules["excluded_wheel_paths"])
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)
    site = root / "python/lib/python3.13/site-packages"
    site.mkdir(parents=True)
    files = {name: elf(runpath="/unused/vendor/lib")
             for name in rules["excluded_wheel_paths"]}
    files.update({name: elf(runpath=recipe["original"])
                  for name, recipe in rules["wheel_runpath_rewrites"].items()})
    files.update({name: elf(runpath=recipe["original"])
                  for name, recipe in rules["unchanged_wheel_cwd_normalizations"].items()})
    files["synthetic.dist-info/licenses/LICENSE"] = b"Synthetic source-license notice."
    files["safe/provider.so"] = elf(needed="libc.so.6", runpath="$ORIGIN")
    files["synthetic.dist-info/RECORD"] = b"original provenance,not rewritten\n"
    runtime = root / "python/bin/python3.13"
    runtime.parent.mkdir()
    runtime.write_bytes(elf(needed="libc.so.6"))
    wheel = tmp_path / "synthetic.whl"

    def populate(changes=None):
        files.update(changes or {})
        with zipfile.ZipFile(wheel, "w") as archive:
            for name, data in files.items():
                archive.writestr(name, data)
                path = site / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        raw = wheel.read_bytes()
        artifact = {"id": "synthetic", "checksum": digest(raw), "download_bytes": len(raw),
                    "installed_bytes": sum(map(len, files.values())) + len(runtime.read_bytes()),
                    "os": "linux", "architecture": rules["architecture"]}
        return {"schema_version": "local-cuda-training-measurement-run-v1", "profile_id": profile,
                "runtime_projection": projection.RUNTIME_PROJECTION,
                "runtime_extras": [artifact], "runtime_artifact": artifact,
                "python_environment": {"python_version": "3.13.18"}}

    spec = populate()
    return root, site, wheel, files, spec, populate, calls


def snapshot(root):
    return {str(path.relative_to(root)): path.read_bytes()
            for path in root.rglob("*") if path.is_file() and not path.is_symlink()}


def test_exact_projection_preserves_originals_and_revalidates_every_elf(installed, monkeypatch, rules):
    root, site, wheel, files, spec, _, calls = installed
    original_wheel = wheel.read_bytes()
    inspected = []
    strict = projection._elf_metadata

    def inspect(stream, size, artifact, budget, **kwargs):
        metadata = strict(stream, size, artifact, budget, **kwargs)
        inspected.append(metadata)
        return metadata

    monkeypatch.setattr(projection, "_elf_metadata", inspect)
    facts = projection.project_installed_cuda_runtime(spec, root, [wheel])
    assert calls == [spec]
    assert wheel.read_bytes() == original_wheel
    assert facts["id"] == projection.RUNTIME_PROJECTION
    assert len(facts["pruned"]) == len(rules["excluded_wheel_paths"])
    assert len(inspected) == 2 * (
        len(rules["wheel_runpath_rewrites"])
        + len(rules["unchanged_wheel_cwd_normalizations"]) + 2)
    assert "linux_native_dependency_closure_verified" in facts["checks"]
    assert "stale" in facts["record_provenance"]
    for name in rules["excluded_wheel_paths"]:
        assert not (site / name).exists()
    for name, recipe in rules["wheel_runpath_rewrites"].items():
        old, new = files[name], (site / name).read_bytes()
        offset, original, replacement = projection._slot(io.BytesIO(old), len(old), name, rules)
        assert new == old[:offset] + replacement + old[offset + len(original):]
        assert len(new) == len(old)
        assert recipe["replacement"].encode() + b"\0" in new
        record = next(item for item in facts["files"] if item["path"] == name)
        assert record["before"]["checksum"] == digest(old)
        assert record["after"]["checksum"] == digest(new)
        assert record["source_license"]["original_notice_members"]
        assert record["modification_notice"]
    for name in rules["unchanged_wheel_cwd_normalizations"]:
        assert (site / name).read_bytes() == files[name]
        record = next(item for item in facts["files"] if item["path"] == name)
        assert record["before"] == record["after"]
        assert record["operation"] == "unchanged_binary_empty_cwd_policy"
    cwd = projection.verify_cuda_training_cwd(root)
    assert cwd == root / "empty-cwd"
    assert cwd.stat().st_mode & 0o777 == 0o500
    assert not list(cwd.iterdir())
    assert facts["cwd_policy"]["id"] == CUDA_TRAINING_CWD_POLICY
    assert (site / "synthetic.dist-info/RECORD").read_bytes() == files["synthetic.dist-info/RECORD"]
    with pytest.raises(PlanError) as missing:
        projection.project_installed_cuda_runtime(spec, root, [wheel])
    assert isinstance(missing.value.__cause__, FileNotFoundError)


@pytest.mark.parametrize("kind", ["empty", "absolute", "unknown", "already_projected", "rpath", "both_tags"])
def test_unexpected_rewrite_metadata_never_mutates(installed, kind, rules):
    root, _, wheel, _, _, populate, _ = installed
    name, recipe = next(iter(rules["wheel_runpath_rewrites"].items()))
    text = {"empty": "", "absolute": "/unexpected/lib", "unknown": "$ORIGIN/unknown",
            "already_projected": recipe["replacement"]}.get(kind, recipe["original"])
    data = elf(runpath=text, tag=15 if kind == "rpath" else 29)
    if kind == "both_tags":
        data = bytearray(elf(runpath=text, needed="libc.so.6"))
        dynamic = struct.unpack_from("<Q", data, 64 + 56 + 8)[0]
        struct.pack_into("<q", data, dynamic + 16, 15)
        data = bytes(data)
    spec = populate({name: data})
    before, source = snapshot(root), wheel.read_bytes()
    with pytest.raises(PlanError):
        projection.project_installed_cuda_runtime(spec, root, [wheel])
    assert snapshot(root) == before
    assert wheel.read_bytes() == source


@pytest.mark.parametrize("fault", ["program_offset", "program_count", "dynamic_size", "string_size", "string_index", "unterminated"])
def test_elf_table_bounds_fail_before_mutation(installed, fault, rules):
    root, _, wheel, _, _, populate, _ = installed
    name, recipe = next(iter(rules["wheel_runpath_rewrites"].items()))
    data = bytearray(elf(runpath=recipe["original"]))
    dynamic = struct.unpack_from("<Q", data, 64 + 56 + 8)[0]
    if fault == "program_offset":
        struct.pack_into("<Q", data, 32, 2 ** 63)
    elif fault == "program_count":
        struct.pack_into("<H", data, 56, 4097)
    elif fault == "dynamic_size":
        struct.pack_into("<Q", data, 64 + 56 + 32, 2 ** 63)
    elif fault == "string_size":
        struct.pack_into("<Q", data, dynamic + 2 * 16 + 8, 2 ** 63)
    elif fault == "string_index":
        struct.pack_into("<Q", data, dynamic + 8, len(data))
    elif fault == "unterminated":
        data[dynamic - 1] = ord("x")
    spec = populate({name: bytes(data)})
    before = snapshot(root)
    with pytest.raises(PlanError):
        projection.project_installed_cuda_runtime(spec, root, [wheel])
    assert snapshot(root) == before


@pytest.mark.parametrize("fault", ["modified", "prune_modified", "wheel_pin", "missing_wheel", "unknown_elf", "unsafe_selected", "missing_dependency"])
def test_all_candidates_prevalidated_before_any_mutation(installed, fault, rules):
    root, site, wheel, _, spec, populate, _ = installed
    if fault in {"unsafe_selected", "missing_dependency"}:
        spec = populate({"safe/provider.so": elf(runpath="/unsafe" if fault == "unsafe_selected" else "$ORIGIN",
                                                  needed="missing.so" if fault == "missing_dependency" else None)})
    elif fault in {"modified", "prune_modified"}:
        name = (next(iter(rules["wheel_runpath_rewrites"])) if fault == "modified"
                else rules["excluded_wheel_paths"][0])
        with (site / name).open("ab") as handle:
            handle.write(b"changed")
    elif fault == "wheel_pin":
        spec["runtime_extras"][0]["checksum"] = "sha256:" + "0" * 64
    elif fault == "unknown_elf":
        (site / "unknown.so").write_bytes(elf())
    before, source = snapshot(root), wheel.read_bytes()
    with pytest.raises(PlanError):
        projection.project_installed_cuda_runtime(spec, root, [] if fault == "missing_wheel" else [wheel])
    assert snapshot(root) == before
    assert wheel.read_bytes() == source


@pytest.mark.parametrize("fault", ["root_mode", "root_link", "directory_link", "file_link", "hardlink"])
def test_private_runtime_and_escape_rejection(installed, tmp_path, fault, rules):
    root, site, wheel, _, spec, _, _ = installed
    name = next(iter(rules["wheel_runpath_rewrites"]))
    victim = site / name
    if fault == "root_mode":
        root.chmod(0o755)
    elif fault == "root_link":
        link = tmp_path / "alias"
        link.symlink_to(root, target_is_directory=True)
        root = link
    elif fault == "directory_link":
        (site / "escape").symlink_to(tmp_path, target_is_directory=True)
    else:
        outside = tmp_path / "outside.so"
        outside.write_bytes(victim.read_bytes())
        victim.unlink()
        if fault == "file_link":
            victim.symlink_to(outside)
        else:
            os.link(outside, victim)
    source = wheel.read_bytes()
    with pytest.raises(PlanError):
        projection.project_installed_cuda_runtime(spec, root, [wheel])
    assert wheel.read_bytes() == source
    assert all((site / item).exists() for item in rules["excluded_wheel_paths"])


@pytest.mark.parametrize("kind", ["cancel", "deadline"])
def test_cancellation_and_deadline_before_mutation(installed, kind):
    root, _, wheel, _, spec, _, _ = installed
    before = snapshot(root)
    kwargs = {"stop_requested": lambda: True} if kind == "cancel" else {"deadline": 0}
    with pytest.raises(PlanError) as caught:
        projection.project_installed_cuda_runtime(spec, root, [wheel], **kwargs)
    assert caught.value.code == ("model_download_cancelled" if kind == "cancel" else "training_timeout")
    assert snapshot(root) == before


def test_request_validation_is_mandatory(installed, monkeypatch):
    root, _, wheel, _, spec, _, _ = installed

    def reject(_):
        raise PlanError("invalid_runner_request")

    monkeypatch.setattr(projection, "validate_request", reject)
    before = snapshot(root)
    with pytest.raises(PlanError, match="invalid_runner_request"):
        projection.project_installed_cuda_runtime(spec, root, [wheel])
    assert snapshot(root) == before


def test_cancellation_at_read_barrier_preserves_originals(installed):
    root, _, wheel, _, spec, _, _ = installed
    before = snapshot(root)
    calls = 0

    def stop():
        nonlocal calls
        calls += 1
        return calls >= 15

    with pytest.raises(PlanError) as caught:
        projection.project_installed_cuda_runtime(spec, root, [wheel], stop_requested=stop)
    assert caught.value.code == "model_download_cancelled"
    assert snapshot(root) == before


def test_runtime_metadata_is_strictly_validated_before_projection(installed):
    root, _, wheel, _, spec, _, _ = installed
    runtime = root / "python/bin/python3.13"
    runtime.write_bytes(elf(runpath="/unsafe/absolute"))
    before = snapshot(root)
    with pytest.raises(PlanError):
        projection.project_installed_cuda_runtime(spec, root, [wheel])
    assert snapshot(root) == before


def test_additional_pinned_wheel_is_verified_even_without_native_members(installed, tmp_path):
    root, _, wheel, _, spec, _, _ = installed
    extra = tmp_path / "pure.whl"
    with zipfile.ZipFile(extra, "w") as archive:
        archive.writestr("pure.py", b"# no native code")
    spec["runtime_extras"].append({
        "id": "pure", "checksum": "sha256:" + "0" * 64,
        "download_bytes": extra.stat().st_size,
        "installed_bytes": len(b"# no native code"),
    })
    before = snapshot(root)
    with pytest.raises(PlanError) as caught:
        projection.project_installed_cuda_runtime(spec, root, [wheel, extra])
    assert caught.value.code == "artifact_checksum_mismatch"
    assert snapshot(root) == before


@pytest.mark.parametrize("fault", ["missing", "writable", "public", "file", "symlink", "nonempty"])
def test_verify_empty_cwd_rejects_unbound_state(installed, tmp_path, fault):
    root, _, _, _, _, _, _ = installed
    cwd = root / "empty-cwd"
    if fault == "file":
        cwd.write_bytes(b"not a directory")
    elif fault == "symlink":
        cwd.symlink_to(tmp_path, target_is_directory=True)
    elif fault != "missing":
        cwd.mkdir(mode=0o700)
        if fault == "nonempty":
            (cwd / "lib.so").write_bytes(b"unexpected")
        cwd.chmod(0o700 if fault == "writable" else 0o555 if fault == "public" else 0o500)
    with pytest.raises((PlanError, FileNotFoundError)):
        projection.verify_cuda_training_cwd(root)


def test_existing_empty_cwd_is_validated_and_not_scanned_as_runtime(installed):
    root, _, wheel, _, spec, _, _ = installed
    (root / "empty-cwd").mkdir(mode=0o500)
    facts = projection.project_installed_cuda_runtime(spec, root, [wheel])
    assert all("empty-cwd" not in item["path"] for item in facts["runtime_files"])
    assert projection.verify_cuda_training_cwd(root) == root / "empty-cwd"


@pytest.mark.parametrize("runpath", ["$ORIGIN", "/unsafe", "$ORIGIN::", ""])
def test_cusparselt_requires_exact_original_slot_without_mutation(installed, runpath, rules):
    root, _, wheel, _, _, populate, _ = installed
    member = next(iter(rules["unchanged_wheel_cwd_normalizations"]))
    spec = populate({member: elf(runpath=runpath)})
    before, source = snapshot(root), wheel.read_bytes()
    with pytest.raises(PlanError):
        projection.project_installed_cuda_runtime(spec, root, [wheel])
    assert snapshot(root) == before
    assert wheel.read_bytes() == source
    assert not (root / "empty-cwd").exists()


def test_missing_source_license_notice_prevents_modification(installed):
    root, _, wheel, files, _, populate, _ = installed
    del files["synthetic.dist-info/licenses/LICENSE"]
    spec = populate()
    before = snapshot(root)
    with pytest.raises(PlanError):
        projection.project_installed_cuda_runtime(spec, root, [wheel])
    assert snapshot(root) == before
    assert not (root / "empty-cwd").exists()


def test_cusparselt_is_never_opened_for_binary_modification(installed, monkeypatch, rules):
    root, site, wheel, _, spec, _, _ = installed
    protected = {str(site / member) for member in rules["unchanged_wheel_cwd_normalizations"]}
    original_open = os.open
    opened = []

    def track_open(path, flags, *args, **kwargs):
        if str(path) in protected:
            opened.append(flags)
            assert not flags & (os.O_RDWR | os.O_WRONLY | os.O_TRUNC)
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", track_open)
    projection.project_installed_cuda_runtime(spec, root, [wheel])
    assert opened


def test_projection_regular_reads_have_finite_pin_derived_budgets(installed, monkeypatch):
    root, _, wheel, _, spec, _, _ = installed
    original_open = projection.open_regular
    maximum = max(spec["runtime_artifact"]["installed_bytes"], *(
        value for artifact in spec["runtime_extras"]
        for value in (artifact["download_bytes"], artifact["installed_bytes"])))
    budgets = []
    def bounded_open(path, budget):
        assert isinstance(budget, projection.ReadBudget)
        assert 0 < budget.limit <= 8 * maximum + 8 * projection._CHUNK
        budgets.append(budget)
        return original_open(path, budget)
    monkeypatch.setattr(projection, "open_regular", bounded_open)
    facts = projection.project_installed_cuda_runtime(spec, root, [wheel])
    assert facts["id"] == projection.RUNTIME_PROJECTION
    assert budgets and all(item.consumed <= item.limit for item in budgets)


def test_missing_projection_path_is_a_caused_domain_error(tmp_path):
    with pytest.raises(PlanError, match="invalid_cuda_runtime_projection") as failure:
        projection._contained(tmp_path, "missing/native.so")
    assert isinstance(failure.value.__cause__, FileNotFoundError)
