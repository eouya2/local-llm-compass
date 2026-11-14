"""Pinned HW-04 runtime profile table (v2), C2 selection and the D5 lease wire shape (no database)."""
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
        pytest.skip(f"contracts/{name} is not in this checkout; manifest SHA-256 pins the vendored copy instead")
    assert (VENDOR / name).read_bytes() == source.read_bytes().replace(b"\r\n", b"\n")


def fact(value):
    return {"value": value, "status": "observed" if value is not None else "unknown"}


def gpu(vendor, driver=None, model="GPU", device_id="gpu-0"):
    return {"id": device_id, "vendor": fact(vendor), "model": fact(model), "driver_version": fact(driver)}


def report(os_value, architecture, context=None, devices=()):
    return {"system": {"os": fact(os_value), "architecture": fact(architecture),
                       "execution_context": fact(context)},
            "gpu_inventory": {"devices": list(devices)}}


def profile(profile_id):
    return next(p for p in TABLE["profiles"] if p["id"] == profile_id)


def selected(value):
    return [(entry["runtime"]["profile_id"], entry["device_id"]) for entry in runtime_profiles.select_runtimes(value)]


def test_cpu_profile_is_copied_verbatim():
    source = next(p for p in TABLE["profiles"]
                  if p["platform"] == {"os": "macos", "architecture": "aarch64"} and p["accelerator"] is None)
    entry, = runtime_profiles.select_runtimes(report("macos", "aarch64"))
    assert entry == {"device_id": "cpu", "runtime": {
        "profile_id": source["id"], "name": "llama.cpp", "version": source["runtime"]["version"], "backend": "cpu",
        "source": source["artifact"]["source"], "checksum": source["artifact"]["checksum"],
        "download_bytes": source["artifact"]["download_bytes"],
        "installed_bytes": source["artifact"]["installed_bytes"], "format": "tar.gz",
        "entrypoint": source["entrypoint"], "source_revision": source["runtime"]["source_revision"],
        "license": source["license"]["spdx_id"], "accelerator": None, "extra_artifacts": []}}
    m.LeaseRuntime.model_validate(entry["runtime"])
    entry["runtime"]["profile_id"] = "mutated"
    assert selected(report("macos", "aarch64")) == [(source["id"], "cpu")]


def test_gpu_profile_carries_accelerator_and_extra_artifacts():
    source = profile("llama-cpp-b12110-cuda13-linux-x86-64")
    entry = runtime_profiles.select_runtimes(report("linux", "x86_64", "native_host", [gpu("nvidia", "590.48.01")]))[0]
    assert entry["runtime"]["accelerator"] == source["accelerator"]
    assert entry["runtime"]["extra_artifacts"] == source["extra_artifacts"] != []
    assert entry["runtime"]["backend"] == "cuda" and entry["device_id"] == "gpu-0"
    m.LeaseRuntime.model_validate(entry["runtime"])


CPU_LINUX_X64 = ("llama-cpp-b12110-cpu-linux-x86-64", "cpu")
CPU_LINUX_ARM = ("llama-cpp-b12110-cpu-linux-aarch64", "cpu")


@pytest.mark.parametrize("value,expected", [
    # Apple Silicon: no WSL/VM on macOS, so an unobserved context counts as native_host.
    (report("macos", "aarch64", None, [gpu("apple", "com.apple.AGXG17X 362.5.1", "Apple M5 Max")]),
     [("llama-cpp-b12110-metal-macos-aarch64", "gpu-0"), ("llama-cpp-b12110-cpu-macos-aarch64", "cpu")]),
    (report("linux", "x86_64", "native_host", [gpu("nvidia", "575.57.08")]),
     [("llama-cpp-b12110-cuda12-linux-x86-64", "gpu-0"), CPU_LINUX_X64]),
    (report("linux", "x86_64", "native_host", [gpu("nvidia", "590.48.01")]),
     [("llama-cpp-b12110-cuda13-linux-x86-64", "gpu-0"), CPU_LINUX_X64]),
    (report("linux", "x86_64", "native_host", [gpu("nvidia", "580.65.06")]),
     [("llama-cpp-b12110-cuda13-linux-x86-64", "gpu-0"), CPU_LINUX_X64]),
    (report("linux", "x86_64", "native_host", [gpu("nvidia", "580.65.05")]),
     [("llama-cpp-b12110-cuda12-linux-x86-64", "gpu-0"), CPU_LINUX_X64]),
    (report("linux", "x86_64", "native_host", [gpu("nvidia", "560.35.03")]), [CPU_LINUX_X64]),
    (report("linux", "x86_64", "native_host", [gpu("nvidia", None)]), [CPU_LINUX_X64]),
    (report("linux", "x86_64", "native_host", [gpu("nvidia", "590.48.01-beta")]), [CPU_LINUX_X64]),
    (report("linux", "x86_64", "wsl", [gpu("nvidia", "591.44")]),
     [("llama-cpp-b12110-cuda13-linux-x86-64", "gpu-0"), CPU_LINUX_X64]),
    # Unknown context on Linux is never assumed native.
    (report("linux", "x86_64", None, [gpu("nvidia", "590.48.01")]), [CPU_LINUX_X64]),
    (report("linux", "x86_64", "vm", [gpu("nvidia", "590.48.01")]), [CPU_LINUX_X64]),
    (report("linux", "aarch64", "native_host", [gpu("nvidia", "580.95.05", "NVIDIA GB10")]),
     [("llama-cpp-b12110-cuda13-linux-aarch64", "gpu-0"), CPU_LINUX_ARM]),
    (report("linux", "aarch64", "native_host", [gpu("nvidia", "575.57.08", "NVIDIA GB10")]), [CPU_LINUX_ARM]),
    # Vulkan is native-host only: an AMD iGPU under WSL stays on the CPU.
    (report("linux", "x86_64", "wsl", [gpu("amd", "32.0.23017.1001", "AMD Radeon 780M Graphics")]), [CPU_LINUX_X64]),
    (report("linux", "x86_64", "native_host", [gpu("amd", None)]),
     [("llama-cpp-b12110-vulkan-linux-x86-64", "gpu-0"), CPU_LINUX_X64]),
    (report("linux", "x86_64", "native_host", [gpu("intel", None), gpu("nvidia", "590.48.01", device_id="gpu-1")]),
     [("llama-cpp-b12110-cuda13-linux-x86-64", "gpu-1"), ("llama-cpp-b12110-vulkan-linux-x86-64", "gpu-0"),
      CPU_LINUX_X64]),
    # A GPU profile binds the first device it applies to.
    (report("linux", "x86_64", "native_host", [gpu("nvidia", "560.1"), gpu("nvidia", "575.1", device_id="gpu-1")]),
     [("llama-cpp-b12110-cuda12-linux-x86-64", "gpu-1"), CPU_LINUX_X64]),
    (report("macos", "aarch64", "native_host", [gpu("nvidia", "590.48.01")]),
     [("llama-cpp-b12110-cpu-macos-aarch64", "cpu")]),
])
def test_gpu_first_selection(value, expected):
    assert selected(value) == expected


def test_unobserved_gpu_facts_never_apply():
    device = gpu("nvidia", "590.48.01")
    device["vendor"]["status"] = "unknown"
    assert selected(report("linux", "x86_64", "native_host", [device])) == [CPU_LINUX_X64]
    device = gpu("nvidia", "590.48.01")
    device["driver_version"]["status"] = "inferred"
    assert selected(report("linux", "x86_64", "native_host", [device])) == [CPU_LINUX_X64]


@pytest.mark.parametrize("value", [
    report("windows", "x86_64"), report("macos", "x86_64"), report(None, "aarch64"), report("linux", None),
    report("Linux", "x86_64"), {"system": {"os": {"value": ["linux"], "status": "observed"},
                                           "architecture": fact("x86_64")}},
    {"system": {"os": {"value": "linux"}, "architecture": {"value": "x86_64"}}}, {"system": {}}, {}, None,
])
def test_unknown_or_unmatched_platform_has_no_profile(value):
    assert runtime_profiles.select_runtimes(value) == []


@pytest.mark.parametrize("value,minimum,expected", [
    ("580.65.06", "580.65.06", True), ("580.65.6", "580.65.06", True), ("580.65", "580.65.06", False),
    ("580.66", "580.65.06", True), ("1000.0", "580.65.06", True), ("580", "580.0", True),
    ("580.65.06.1", "580.65.06", True), ("v580", "570.26", False), ("", "570.26", False),
    (None, "570.26", False), ("anything", None, True),
])
def test_numeric_driver_comparison(value, minimum, expected):
    assert runtime_profiles.driver_at_least(value, minimum) is expected


def mutate(change):
    table = copy.deepcopy(TABLE)
    change(table)
    return table


@pytest.mark.parametrize("change", [
    lambda t: t["profiles"].append(copy.deepcopy(t["profiles"][0]) | {"id": "duplicate-cpu"}),
    lambda t: t["profiles"].append(copy.deepcopy(next(p for p in t["profiles"] if p["accelerator"]))
                                   | {"id": "duplicate-gpu"}),
    lambda t: t["profiles"].remove(next(p for p in t["profiles"] if p["id"] == "llama-cpp-b12110-cpu-linux-aarch64")),
    lambda t: next(p for p in t["profiles"] if p["accelerator"])["runtime"].update(backend="cpu"),
    lambda t: next(p for p in t["profiles"] if p["accelerator"])["accelerator"].update(backend="vulkan"),
    lambda t: t["profiles"][0].update(accelerator=copy.deepcopy(
        next(p for p in t["profiles"] if p["accelerator"])["accelerator"])),
    lambda t: t["profiles"][0]["artifact"].update(checksum="md5:unsafe"),
    lambda t: t.update(schema_version="runtime-profiles-v1"),
])
def test_invalid_or_ambiguous_table_fails_closed(change):
    with pytest.raises(ValueError):
        runtime_profiles.load(mutate(change))


def test_table_shape():
    profiles = runtime_profiles.load(TABLE)
    platforms = {runtime_profiles.PLATFORMS[r["profile_id"]] for r in profiles}
    for platform in platforms:
        cpu = [r for r in profiles if runtime_profiles.PLATFORMS[r["profile_id"]] == platform and r["backend"] == "cpu"]
        assert len(cpu) == 1
    for runtime in profiles:
        assert (runtime["accelerator"] is None) == (runtime["backend"] == "cpu")
        assert all(extra["role"] == "cuda_runtime" for extra in runtime["extra_artifacts"])


@pytest.mark.parametrize("changes", [
    {"backend": "metal"}, {"backend": "rocm"},
    {"accelerator": EXAMPLES["LeaseAccelerator"]},
    {"extra_artifacts": [{"role": "other", "source": "https://example.com/x.tar.gz",
                          "checksum": "sha256:" + "0" * 64, "download_bytes": 1, "installed_bytes": 1,
                          "format": "tar.gz"}]},
])
def test_lease_runtime_binds_backend_and_accelerator(changes):
    with pytest.raises(ValidationError):
        m.LeaseRuntime.model_validate(EXAMPLES["LeaseRuntime"] | changes)
    gpu_runtime = EXAMPLES["LeaseRuntime"] | {"backend": "cuda", "accelerator": EXAMPLES["LeaseAccelerator"]}
    m.LeaseRuntime.model_validate(gpu_runtime)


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
