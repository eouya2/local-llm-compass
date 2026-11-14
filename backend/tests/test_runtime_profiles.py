"""Pinned HW-04 runtime profile table and the D5 lease wire shape (no database)."""
import copy
import hashlib
import json

import pytest
from pydantic import ValidationError

import models as m
import runtime_profiles
from contract import ROOT

VENDOR = ROOT / "vendor/runtime-profiles"
CONTRACTS = ROOT.parent / "contracts"
TABLE = json.loads((VENDOR / "runtime-profiles.json").read_text(encoding="utf-8"))
EXAMPLES = json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))


def test_pinned_runtime_profiles_are_unmodified():
    manifest = json.loads((VENDOR / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["files"]) == {"runtime-profiles.json", "runtime-profiles.schema.json"}
    for name, checksum in manifest["files"].items():
        assert hashlib.sha256((VENDOR / name).read_bytes()).hexdigest() == checksum


@pytest.mark.parametrize("name", ["runtime-profiles.json", "runtime-profiles.schema.json"])
def test_vendored_copy_matches_checked_out_contract(name):
    source = CONTRACTS / name
    if not source.exists():
        pytest.skip(f"contracts/{name} is not in this checkout (PR #56 not merged here); "
                    "manifest SHA-256 pins the vendored copy instead")
    assert (VENDOR / name).read_bytes() == source.read_bytes().replace(b"\r\n", b"\n")


def report(os_value, architecture):
    return {"system": {"os": {"value": os_value}, "architecture": {"value": architecture}}}


def test_exact_platform_selects_the_profile_verbatim():
    profile = next(p for p in TABLE["profiles"] if p["platform"] == {"os": "macos", "architecture": "aarch64"})
    runtime = runtime_profiles.select_runtime(report("macos", "aarch64"))
    assert runtime == {
        "profile_id": profile["id"], "name": "llama.cpp", "version": profile["runtime"]["version"], "backend": "cpu",
        "source": profile["artifact"]["source"], "checksum": profile["artifact"]["checksum"],
        "download_bytes": profile["artifact"]["download_bytes"],
        "installed_bytes": profile["artifact"]["installed_bytes"], "format": "tar.gz",
        "entrypoint": profile["entrypoint"], "source_revision": profile["runtime"]["source_revision"],
        "license": profile["license"]["spdx_id"]}
    m.LeaseRuntime.model_validate(runtime)
    runtime["profile_id"] = "mutated"
    assert runtime_profiles.select_runtime(report("macos", "aarch64"))["profile_id"] == profile["id"]


@pytest.mark.parametrize("value", [
    report("windows", "x86_64"), report("macos", "x86_64"), report(None, "aarch64"), report("linux", None),
    report("Linux", "x86_64"), report(["linux"], "x86_64"), {"system": {}}, {}, None,
])
def test_unknown_or_unmatched_platform_has_no_profile(value):
    assert runtime_profiles.select_runtime(value) is None


def test_invalid_or_ambiguous_table_fails_closed():
    duplicated = copy.deepcopy(TABLE)
    duplicated["profiles"].append(copy.deepcopy(duplicated["profiles"][0]) | {"id": "duplicate-platform"})
    with pytest.raises(ValueError):
        runtime_profiles.load(duplicated)
    broken = copy.deepcopy(TABLE)
    broken["profiles"][0]["artifact"]["checksum"] = "md5:unsafe"
    with pytest.raises(ValueError):
        runtime_profiles.load(broken)


def test_lease_is_entirely_present_or_absent():
    job = EXAMPLES["Job"] | {"configuration": EXAMPLES["Job"]["configuration"] | {"workload": "inference"},
                             "dataset": None, "input": EXAMPLES["JobInput"]}
    full = {"job": job, "lease_id": "lease-1", "expires_at": "2026-11-13T00:00:00Z",
            "runtime": EXAMPLES["LeaseRuntime"], "model": EXAMPLES["LeaseModel"]}
    m.Lease.model_validate(full)
    m.Lease.model_validate(EXAMPLES["Lease"])
    for key in full:
        with pytest.raises(ValidationError):
            m.Lease.model_validate(full | {key: None})


@pytest.mark.parametrize("changes", [{"format": "safetensors"}, {"gated": True}])
def test_lease_model_only_carries_ungated_gguf(changes):
    with pytest.raises(ValidationError):
        m.LeaseModel.model_validate(EXAMPLES["LeaseModel"] | changes)


@pytest.mark.parametrize("value", [None, {"prompt": "", "max_tokens": 1}, {"prompt": " ", "max_tokens": 1},
                                   {"prompt": "x" * 4097, "max_tokens": 1}, {"prompt": "x", "max_tokens": 0},
                                   {"prompt": "x", "max_tokens": 1025}, {"prompt": "x", "max_tokens": 1, "extra": 1}])
def test_inference_job_requires_a_bounded_input(value):
    job = EXAMPLES["JobCreate"] | {"configuration": EXAMPLES["JobCreate"]["configuration"] | {"workload": "inference"},
                                   "dataset": None, "input": value}
    with pytest.raises(ValidationError):
        m.JobCreate.model_validate(job)


def test_training_job_must_not_carry_an_inference_input():
    with pytest.raises(ValidationError):
        m.JobCreate.model_validate(EXAMPLES["JobCreate"] | {"input": EXAMPLES["JobInput"]})
    m.JobCreate.model_validate(EXAMPLES["JobCreate"] | {"input": None})
