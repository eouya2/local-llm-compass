"""Synthetic native-API fixtures, not evidence of working inference hardware."""
import contextlib
import ctypes
import importlib.util
import io
import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from compass_agent import gpu_probe
from compass_agent.gpu_probe import _SCRIPTS, enrich_gpu, parse_nvidia_smi
from compass_agent.normalize import normalize, now


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).with_name("fixtures")
SPEC = importlib.util.spec_from_file_location("gpu_semantics", ROOT / "tools/check_hardware_semantics.py")
SEMANTICS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SEMANTICS)


def inventory(name="linux-x86-nvidia"):
    return json.loads((FIXTURES / (name + ".json")).read_text())


def report(name="linux-x86-nvidia"):
    return normalize(inventory(name))


@pytest.fixture
def checked():
    validator = Draft202012Validator(json.loads((ROOT / "contracts/hardware-capability.schema.json").read_text()),
                                    format_checker=FormatChecker())

    def check(value):
        # The collector finalizes timestamps after all enrichment probes.
        value["created_at"] = now()
        validator.validate(value)
        assert SEMANTICS.validate_report_semantics(value) == []
        assert json.loads(json.dumps(value, allow_nan=False)) == value
        assert value["gpu_inventory"]["status"] in {"partial", "unknown"}
        assert value["runtimes"] == []
        return value
    return check


@pytest.fixture(autouse=True)
def no_wsl_nvidia_smi(monkeypatch, tmp_path):
    monkeypatch.setattr(gpu_probe, "WSL_NVIDIA_SMI", str(tmp_path / "absent-nvidia-smi"))


def wire(data):
    def run(executable, arguments, timeout):
        if executable == "nvidia-smi":
            raise FileNotFoundError("nvidia-smi")  # these fixtures exercise the native-API fallback
        assert executable == sys.executable
        assert arguments[:2] == ["-I", "-c"]
        assert arguments[2] in _SCRIPTS.values()
        assert timeout == 3
        return subprocess.CompletedProcess([], 0, json.dumps(data), "")
    return run


def api_run(monkeypatch, modules):
    """Execute the actual child extractor against native API-shaped fixtures.

    This tests field selection, bytes conversion, exception isolation and cleanup,
    not a callback that merely echoes the report we wanted to obtain. nvidia-smi is
    absent here, so NVIDIA uses the optional NVML fallback.
    """
    def run(executable, arguments, timeout):
        if executable == "nvidia-smi":
            raise FileNotFoundError("nvidia-smi")
        assert executable == sys.executable
        assert arguments[:2] == ["-I", "-c"]
        assert timeout == 3
        output = io.StringIO()
        with monkeypatch.context() as patch, contextlib.redirect_stdout(output):
            for name, module in modules.items():
                patch.setitem(sys.modules, name, module)
            exec(arguments[2], {})
        return subprocess.CompletedProcess([], 0, output.getvalue(), "")
    return run


def smi(memory, addressing="0, HMM\n", *, executable="nvidia-smi", calls=None, capability=None):
    """nvidia-smi as the driver installs it: exact query arguments, CSV answers.

    ``addressing`` None simulates a driver predating the addressing_mode field
    (nvidia-smi exits 2 and prints that the field is not valid to query).
    """
    def run(name, arguments, timeout):
        if calls is not None:
            calls.append((name, list(arguments)))
        if name != executable:
            raise FileNotFoundError(name)
        assert timeout == 3
        if arguments == gpu_probe.NVIDIA_SMI_MEMORY:
            return subprocess.CompletedProcess([], 0, memory, "")
        if arguments == gpu_probe.NVIDIA_SMI_CAPABILITY:
            return subprocess.CompletedProcess([], 0 if capability else 2, capability or "", "")
        assert arguments == gpu_probe.NVIDIA_SMI_ADDRESSING
        if addressing is None:
            return subprocess.CompletedProcess([], 2, "", 'Field "addressing_mode" is not a valid field to query.\n')
        return subprocess.CompletedProcess([], 0, addressing, "")
    return run


def raising(error):
    def fail(*args):
        raise error
    return fail


def nvml(names, *, total=24 * 1024**3, free=17 * 1024**3, memory_error=None):
    state = []
    module = SimpleNamespace(
        nvmlInit=lambda: state.append("init"), nvmlShutdown=lambda: state.append("shutdown"),
        nvmlDeviceGetCount=lambda: len(names), nvmlDeviceGetHandleByIndex=lambda index: index,
        nvmlDeviceGetName=lambda handle: names[handle], nvmlSystemGetDriverVersion=lambda: b"570.124.06",
        nvmlDeviceGetMemoryInfo=(raising(memory_error) if memory_error else
                                 lambda handle: SimpleNamespace(total=total, free=free, used=1)),
    )
    return module, state


def amd(name, *, total=24 * 1024**3, technology=22):
    state = []
    module = SimpleNamespace(
        amdsmi_init=lambda: state.append("init"), amdsmi_shut_down=lambda: state.append("shutdown"),
        amdsmi_get_processor_handles=lambda: [object()], AmdSmiMemoryType=SimpleNamespace(VRAM=0),
        amdsmi_get_gpu_asic_info=lambda handle: {"market_name": name, "asic_serial": "PRIVATE-SERIAL"},
        amdsmi_get_gpu_driver_info=lambda handle: {"driver_version": "6.10.5", "driver_date": "private"},
        amdsmi_get_gpu_memory_total=lambda handle, memory_type: total,
        amdsmi_get_gpu_vram_info=lambda handle: {"vram_type": technology, "vram_size": 999},
        amdsmi_get_gpu_vram_usage=lambda handle: {"vram_total": total, "vram_used": 1234},
    )
    return module, state


def metal_fixture(name="Apple M5 Max", unified=True):
    calls = []
    def selector(value):
        return value
    def all_devices():
        return 100
    def dispatch(obj, method, *args):
        calls.append(method)
        return {b"count": 1, b"objectAtIndex:": 200, b"name": 300,
                b"UTF8String": name.encode(), b"respondsToSelector:": True,
                b"hasUnifiedMemory": unified, b"release": None}[method]
    metal = SimpleNamespace(MTLCopyAllDevices=all_devices)
    objc = SimpleNamespace(sel_registerName=selector, objc_msgSend=object())
    fake = SimpleNamespace(
        CDLL=lambda path: metal if "Metal.framework" in path else objc,
        cast=lambda value, target: SimpleNamespace(value=1),
        CFUNCTYPE=lambda *types: lambda address: dispatch,
        c_void_p=ctypes.c_void_p, c_char_p=ctypes.c_char_p,
        c_ulong=ctypes.c_ulong, c_bool=ctypes.c_bool,
    )
    return fake, calls


def test_nvml_extracts_direct_free_bytes_without_topology_claim(monkeypatch, checked):
    module, state = nvml([b"NVIDIA GeForce RTX 4090"])
    result = report()
    enrich_gpu(result, run=api_run(monkeypatch, {"pynvml": module}), timeout=3)
    checked(result)
    pool = result["memory"]["pools"][1]
    assert pool["total_bytes"]["value"] == 24 * 1024**3
    assert pool["available_bytes"]["value"] == 17 * 1024**3  # Not total-used (used=1).
    assert pool["kind"] == "unknown" and pool["scope"] == "device"
    gpu = result["gpu_inventory"]["devices"][0]
    assert gpu["device_kind"]["status"] == "unknown"
    assert gpu["addressable_memory_limit_bytes"]["status"] == "unknown"
    assert gpu["driver_version"]["value"] == "570.124.06"
    assert state == ["init", "shutdown"]


@pytest.mark.parametrize("memory_error", [None, RuntimeError("unsupported /private/serial")])
def test_spark_never_becomes_discrete_vram(monkeypatch, checked, memory_error):
    module, _ = nvml(["NVIDIA GB10"], total=128000000000, free=64000000000, memory_error=memory_error)
    result = report("linux-arm64-gb10-spark")
    enrich_gpu(result, run=api_run(monkeypatch, {"pynvml": module}), timeout=3)
    checked(result)
    assert all(p["kind"] != "dedicated_vram" for p in result["memory"]["pools"])
    gpu = result["gpu_inventory"]["devices"][0]
    assert gpu["device_kind"]["status"] == "unknown"
    assert "environment-ram" not in gpu["memory_pool_ids"]
    assert "/private" not in json.dumps(result)
    if memory_error:
        assert len(result["memory"]["pools"]) == 1
        assert gpu["driver_version"]["value"] == "570.124.06"


@pytest.mark.parametrize("fixture,total,technology", [
    ("linux-amd-dgpu", 24 * 1024**3, 22),
    ("wsl-x86-amd-igpu", 512 * 1024**2, 13),
])
def test_amd_capacity_is_bytes_not_vram_info_megabytes_or_used(monkeypatch, checked, fixture, total, technology):
    result = report(fixture)
    name = result["gpu_inventory"]["devices"][0]["model"]["value"]
    module, state = amd(name, total=total, technology=technology)
    enrich_gpu(result, run=api_run(monkeypatch, {"amdsmi": module}), timeout=3)
    checked(result)
    pool = result["memory"]["pools"][1]
    assert pool["total_bytes"]["value"] == total
    assert pool["available_bytes"]["reason"] == "not_measured"
    assert pool["kind"] == "unknown" and pool["scope"] == "device"
    gpu = result["gpu_inventory"]["devices"][0]
    assert gpu["device_kind"]["status"] == "unknown"
    assert gpu["memory_pool_ids"] == [pool["id"]]
    assert "PRIVATE-SERIAL" not in json.dumps(result)
    assert any("vram_type=" in e["source"] for e in result["evidence"])
    assert state == ["init", "shutdown"]


def test_amd_used_only_does_not_fabricate_available(monkeypatch, checked):
    result = report("linux-amd-dgpu")
    module, _ = amd("AMD Radeon RX 7900 XTX")
    module.amdsmi_get_gpu_memory_total = raising(RuntimeError("unsupported"))
    enrich_gpu(result, run=api_run(monkeypatch, {"amdsmi": module}), timeout=3)
    checked(result)
    assert len(result["memory"]["pools"]) == 1
    assert result["gpu_inventory"]["devices"][0]["driver_version"]["value"] == "6.10.5"


def test_metal_native_extractor_links_shared_pool_once(monkeypatch, checked):
    fake, calls = metal_fixture()
    result = report("apple-m5-max-macos")
    original_total = deepcopy(result["memory"]["environment_total_bytes"])
    enrich_gpu(result, run=api_run(monkeypatch, {"ctypes": fake}), timeout=3)
    checked(result)
    assert len(result["memory"]["pools"]) == 1
    assert result["memory"]["pools"][0]["kind"] == "shared_system"
    assert result["memory"]["environment_total_bytes"] == original_total
    assert result["cpu"]["memory_pool_ids"] == ["environment-ram"]
    gpu = result["gpu_inventory"]["devices"][0]
    assert gpu["memory_pool_ids"] == ["environment-ram"]
    assert gpu["addressable_memory_limit_bytes"]["status"] == "unknown"
    assert result["memory"]["pools"][0]["available_bytes"]["status"] == "unknown"
    assert b"release" in calls
    assert b"recommendedMaxWorkingSetSize" not in calls and b"maxBufferLength" not in calls


@pytest.mark.parametrize("unified", [False, None, 1, "true"])
def test_metal_requires_boolean_positive_evidence(checked, unified):
    result = report("apple-m5-max-macos")
    enrich_gpu(result, run=wire({"devices": [{"vendor": "apple", "name": "Apple M5 Max", "unified": unified,
                                             "recommendedMaxWorkingSetSize": 123, "maxBufferLength": 456}]}), timeout=3)
    checked(result)
    assert result["memory"]["pools"][0]["kind"] == "system_ram"
    assert result["gpu_inventory"]["devices"][0]["memory_pool_ids"] == []


@pytest.mark.parametrize("side", ["fastfetch", "probe", "unnamed"])
def test_duplicates_and_inaccessible_handles_never_match_by_position(monkeypatch, checked, side):
    payload = inventory()
    if side == "fastfetch":
        gpus = next(m["result"] for m in payload if m["type"] == "GPU")
        gpus.append(deepcopy(gpus[0]))
    result = normalize(payload)
    names = ["NVIDIA GeForce RTX 4090"]
    if side == "probe":
        names.append(names[0])
    elif side == "unnamed":
        names.append(None)
    module, _ = nvml(names)
    enrich_gpu(result, run=api_run(monkeypatch, {"pynvml": module}), timeout=3)
    checked(result)
    assert len(result["memory"]["pools"]) == 1
    assert all(d["memory_pool_ids"] == [] for d in result["gpu_inventory"]["devices"])


@pytest.mark.parametrize("bad", [-1, True, "4096", 1.5, 2**64 - 1, 2**64])
@pytest.mark.parametrize("field", ["total", "free"])
def test_malformed_byte_fields_preserve_independent_valid_observation(checked, bad, field):
    result = report()
    row = {"vendor": "nvidia", "name": "NVIDIA GeForce RTX 4090", "total": 4096, "free": 1024}
    row[field] = bad
    enrich_gpu(result, run=wire({"devices": [row]}), timeout=3)
    checked(result)
    pool = result["memory"]["pools"][1]
    key = "total_bytes" if field == "total" else "available_bytes"
    other = "available_bytes" if field == "total" else "total_bytes"
    assert pool[key]["reason"] == "parse_error"
    assert pool[other]["status"] == "observed"


def test_free_larger_than_total_is_unknown_not_clamped(checked):
    result = report()
    enrich_gpu(result, run=wire({"devices": [{"vendor": "nvidia", "name": "NVIDIA GeForce RTX 4090",
                                             "total": 100, "free": 101}]}), timeout=3)
    checked(result)
    pool = result["memory"]["pools"][1]
    assert pool["total_bytes"]["value"] == 100
    assert pool["available_bytes"]["reason"] == "parse_error"


@pytest.mark.parametrize("error,reason", [(FileNotFoundError("/private/path"), "command_unavailable"),
                                         (PermissionError("PRIVATE-UUID"), "permission_denied"),
                                         (subprocess.TimeoutExpired("private", 3), "timeout")])
def test_subprocess_failures_are_scoped_and_redacted(checked, error, reason):
    result = report()
    original_memory = deepcopy(result["memory"])
    enrich_gpu(result, run=raising(error), timeout=3)
    checked(result)
    assert result["memory"] == original_memory
    assert result["gpu_inventory"]["devices"][0]["device_kind"]["reason"] == reason
    assert "private" not in json.dumps(result).lower()


@pytest.mark.parametrize("text", ["not JSON", '{"devices": [NaN]}', "null", '{"devices": {}}'])
def test_invalid_child_json_stays_unknown(checked, text):
    result = report()
    enrich_gpu(result, run=lambda *args: subprocess.CompletedProcess([], 0, text, "/private/stderr"), timeout=3)
    checked(result)
    assert result["gpu_inventory"]["devices"][0]["device_kind"]["reason"] == "parse_error"
    assert len(result["memory"]["pools"]) == 1


@pytest.mark.parametrize("error,reason", [(ModuleNotFoundError("private path"), "command_unavailable"),
                                         (PermissionError("private path"), "permission_denied"),
                                         (TimeoutError("private path"), "timeout")])
def test_native_initialization_failures_are_public_reasons(monkeypatch, checked, error, reason):
    module, _ = nvml(["NVIDIA GeForce RTX 4090"])
    module.nvmlInit = raising(error)
    result = report()
    enrich_gpu(result, run=api_run(monkeypatch, {"pynvml": module}), timeout=3)
    checked(result)
    assert result["gpu_inventory"]["devices"][0]["device_kind"]["reason"] == reason
    assert "private path" not in json.dumps(result)


@pytest.mark.parametrize("fixture", ["linux-intel-gpu", "cpu-only-empty-gpu"])
def test_unrelated_or_unknown_inventory_runs_no_probe(checked, fixture):
    result = report(fixture)
    enrich_gpu(result, run=raising(AssertionError("must not probe")), timeout=3)
    checked(result)


def test_successful_empty_probe_is_not_exhaustive_absence(checked):
    result = report()
    enrich_gpu(result, run=wire({"devices": []}), timeout=3)
    checked(result)
    assert len(result["gpu_inventory"]["devices"]) == 1
    assert result["gpu_inventory"]["status"] == "partial"


def test_unique_devices_match_names_not_enumeration_order(checked):
    payload = inventory()
    entries = next(m["result"] for m in payload if m["type"] == "GPU")
    entries.append(dict(name="NVIDIA GeForce RTX 4080", vendor="NVIDIA"))
    result = normalize(payload)
    enrich_gpu(result, run=wire({"devices": [
        {"vendor": "nvidia", "name": "NVIDIA GeForce RTX 4080", "total": 16, "free": 8},
        {"vendor": "nvidia", "name": "NVIDIA GeForce RTX 4090", "total": 24, "free": 12},
    ]}), timeout=3)
    checked(result)
    assert [p["total_bytes"]["value"] for p in result["memory"]["pools"][1:]] == [24, 16]


def test_partial_vendor_failure_keeps_other_vendor_data(monkeypatch, checked):
    payload = inventory()
    entries = next(m["result"] for m in payload if m["type"] == "GPU")
    entries.append(dict(name="AMD Radeon RX 7900 XTX", vendor="AMD"))
    result = normalize(payload)
    nvidia, _ = nvml(["NVIDIA GeForce RTX 4090"])
    nvidia.nvmlInit = raising(PermissionError("private"))
    amdsmi, _ = amd("AMD Radeon RX 7900 XTX")
    enrich_gpu(result, run=api_run(monkeypatch, {"pynvml": nvidia, "amdsmi": amdsmi}), timeout=3)
    checked(result)
    first, second = result["gpu_inventory"]["devices"]
    assert first["memory_pool_ids"] == []
    assert second["memory_pool_ids"] == ["gpu-1-api-memory"]
    assert result["memory"]["pools"][1]["total_bytes"]["value"] == 24 * 1024**3


def test_amd_numeric_permission_status_is_classified(monkeypatch, checked):
    class AmdSmiLibraryException(Exception):
        err_code = 10
    module, _ = amd("AMD Radeon RX 7900 XTX")
    module.AmdSmiStatus = SimpleNamespace(NO_PERM=10)
    module.amdsmi_init = raising(AmdSmiLibraryException("/private/serial"))
    result = report("linux-amd-dgpu")
    enrich_gpu(result, run=api_run(monkeypatch, {"amdsmi": module}), timeout=3)
    checked(result)
    assert result["gpu_inventory"]["devices"][0]["device_kind"]["reason"] == "permission_denied"
    assert "/private" not in json.dumps(result)


def test_metal_never_links_virtual_host_ram(checked):
    result = normalize(inventory("apple-m5-max-macos"), context_signals=("vm",))
    enrich_gpu(result, run=wire({"devices": [
        {"vendor": "apple", "name": "Apple M5 Max", "unified": True},
    ]}), timeout=3)
    checked(result)
    assert result["memory"]["pools"][0]["kind"] == "system_ram"
    assert result["gpu_inventory"]["devices"][0]["memory_pool_ids"] == []


def test_names_must_match_exactly_not_by_vendor_or_substring(checked):
    result = report()
    enrich_gpu(result, run=wire({"devices": [
        {"vendor": "nvidia", "name": "GeForce RTX 4090", "total": 24, "free": 12},
    ]}), timeout=3)
    checked(result)
    assert result["gpu_inventory"]["devices"][0]["memory_pool_ids"] == []


def test_missing_optional_package_is_unknown_not_absent(monkeypatch, checked):
    result = report()
    enrich_gpu(result, run=api_run(monkeypatch, {"pynvml": None}), timeout=3)
    checked(result)
    assert result["gpu_inventory"]["devices"][0]["device_kind"]["reason"] == "command_unavailable"
    assert result["gpu_inventory"]["status"] == "partial"


def test_native_amd_apu_does_not_infer_shared_pool_from_ddr(monkeypatch, checked):
    payload = inventory("wsl-x86-amd-igpu")
    next(m["result"] for m in payload if m["type"] == "Kernel")["release"] = "6.10.5"
    result = normalize(payload)
    module, _ = amd("AMD Radeon 780M", total=512 * 1024**2, technology=13)
    enrich_gpu(result, run=api_run(monkeypatch, {"amdsmi": module}), timeout=3)
    checked(result)
    gpu = result["gpu_inventory"]["devices"][0]
    assert gpu["device_kind"]["status"] == "unknown"
    assert "environment-ram" not in gpu["memory_pool_ids"]
    assert result["memory"]["pools"][1]["kind"] == "unknown"


def test_native_nvml_memory_permission_preserves_driver(monkeypatch, checked):
    module, state = nvml(["NVIDIA GeForce RTX 4090"], memory_error=PermissionError("/private/id"))
    result = report()
    enrich_gpu(result, run=api_run(monkeypatch, {"pynvml": module}), timeout=3)
    checked(result)
    gpu = result["gpu_inventory"]["devices"][0]
    assert gpu["driver_version"]["value"] == "570.124.06"
    assert gpu["addressable_memory_limit_bytes"]["reason"] == "permission_denied"
    assert gpu["memory_pool_ids"] == []
    assert state == ["init", "shutdown"]


# nvidia-smi --query-gpu=index,name,driver_version,memory.total,memory.free --format=csv,noheader,nounits
# answers (synthetic values in the driver's output shape; MiB without unit suffix).
RTX = "0, NVIDIA GeForce RTX 4090, 580.95.05, 24564, 23012\n"
GB10 = "0, NVIDIA GB10, 580.95.05, [N/A], [N/A]\n"
MIB = 1024 ** 2


@pytest.mark.parametrize("addressing", ["0, HMM\n", "0, None\n", None])
def test_nvidia_smi_discrete_gpu_gets_a_dedicated_vram_pool(checked, addressing):
    calls = []
    result = report()
    enrich_gpu(result, run=smi(RTX, addressing, calls=calls), timeout=3)
    checked(result)
    assert calls == [("nvidia-smi", args) for args in (
        gpu_probe.NVIDIA_SMI_MEMORY, gpu_probe.NVIDIA_SMI_ADDRESSING, gpu_probe.NVIDIA_SMI_CAPABILITY)]
    pool = result["memory"]["pools"][1]
    assert (pool["id"], pool["kind"], pool["scope"]) == ("gpu-0-vram", "dedicated_vram", "device")
    assert pool["total_bytes"]["value"] == 24564 * MIB and pool["total_bytes"]["status"] == "observed"
    assert pool["available_bytes"]["value"] == 23012 * MIB
    assert pool["evidence_ids"] == ["gpu-probe-nvidia-smi"]
    gpu = result["gpu_inventory"]["devices"][0]
    assert gpu["memory_pool_ids"] == ["gpu-0-vram"]
    assert gpu["driver_version"]["value"] == "580.95.05"
    assert gpu["device_kind"]["status"] == "unknown"
    assert result["cpu"]["memory_pool_ids"] == ["environment-ram"]
    assert "gpu-probe-nvidia-smi" in result["gpu_inventory"]["evidence_ids"]


@pytest.mark.parametrize("memory", [GB10, "0, NVIDIA GB10, 580.95.05, [Not Supported], [Not Supported]\n"])
def test_gb10_without_framebuffer_and_ats_links_the_shared_system_pool(checked, memory):
    result = report("linux-arm64-gb10-spark")
    enrich_gpu(result, run=smi(memory, "0, ATS\n"), timeout=3)
    checked(result)
    assert len(result["memory"]["pools"]) == 1
    pool = result["memory"]["pools"][0]
    assert (pool["id"], pool["kind"], pool["scope"]) == ("environment-ram", "shared_system", "execution_environment")
    assert "gpu-probe-nvidia-smi" in pool["evidence_ids"]
    gpu = result["gpu_inventory"]["devices"][0]
    assert gpu["memory_pool_ids"] == ["environment-ram"]
    assert gpu["driver_version"]["value"] == "580.95.05"
    assert result["cpu"]["memory_pool_ids"] == ["environment-ram"]


@pytest.mark.parametrize("addressing", ["0, HMM\n", "0, None\n", "0, [N/A]\n", None])
def test_missing_framebuffer_without_ats_evidence_stays_unknown(checked, addressing):
    result = report("linux-arm64-gb10-spark")
    enrich_gpu(result, run=smi(GB10, addressing), timeout=3)
    checked(result)
    assert len(result["memory"]["pools"]) == 1 and result["memory"]["pools"][0]["kind"] == "system_ram"
    gpu = result["gpu_inventory"]["devices"][0]
    assert gpu["memory_pool_ids"] == [] and gpu["addressable_memory_limit_bytes"]["reason"] == "not_measured"


def test_gb10_across_a_virtualization_boundary_is_not_linked(checked):
    result = normalize(inventory("linux-arm64-gb10-spark"), context_signals=("container",))
    enrich_gpu(result, run=smi(GB10, "0, ATS\n"), timeout=3)
    checked(result)
    assert all(p["kind"] != "shared_system" for p in result["memory"]["pools"])
    assert result["gpu_inventory"]["devices"][0]["memory_pool_ids"] == []


def test_framebuffer_reported_under_ats_is_not_claimed_dedicated(checked):
    # Grace Hopper class: coherent CPU/GPU addressing, so the topology of the figure is unproven.
    result = report()
    enrich_gpu(result, run=smi(RTX, "0, ATS\n"), timeout=3)
    checked(result)
    pool = result["memory"]["pools"][1]
    assert (pool["id"], pool["kind"]) == ("gpu-0-api-memory", "unknown")
    assert all(p["kind"] != "dedicated_vram" for p in result["memory"]["pools"])


def test_nvidia_compute_capability_contains_no_stable_identifier(checked):
    result = report()
    row = "3, NVIDIA GeForce RTX 4090, 8.9\n"
    enrich_gpu(result, run=smi(RTX.replace("0,", "3,", 1), "3, HMM\n", capability=row), timeout=3)
    checked(result)
    device = result["gpu_inventory"]["devices"][0]
    evidence = next(x for x in result["evidence"] if x["id"] == device["architecture"]["evidence_id"])
    assert device["id"] == "gpu-0" and device["architecture"]["value"] == "sm_89"
    assert evidence["scope"] == "device" and evidence["source"] == "nvidia-smi compute_cap; matched unique GPU model"


@pytest.mark.parametrize("memory", [
    "0, NVIDIA GeForce RTX 4090, 580.95.05, 24 GiB, 23012\n",
    "0, NVIDIA GeForce RTX 4090, 580.95.05, 24564\n",
    "x, NVIDIA GeForce RTX 4090, 580.95.05, 24564, 23012\n",
    RTX + RTX,
])
def test_unexpected_nvidia_smi_output_is_a_parse_error(checked, memory):
    result = report()
    enrich_gpu(result, run=smi(memory), timeout=3)
    checked(result)
    assert len(result["memory"]["pools"]) == 1
    assert result["gpu_inventory"]["devices"][0]["device_kind"]["reason"] == "parse_error"


def test_unparsable_addressing_answer_keeps_memory_rows():
    rows = parse_nvidia_smi(RTX)
    assert rows == [{"vendor": "nvidia", "name": "NVIDIA GeForce RTX 4090", "driver": "580.95.05",
                     "addressing": None, "total": 24564 * MIB, "free": 23012 * MIB, "memory_unsupported": False}]
    run = smi(RTX, "garbage without index\n")
    assert gpu_probe.query_nvidia_smi(run, 3) == (rows, None)


@pytest.mark.parametrize("error,reason", [(PermissionError("/private"), "permission_denied"),
                                         (subprocess.TimeoutExpired("nvidia-smi", 3), "timeout")])
def test_nvidia_smi_failure_is_reported_without_nvml_fallback(checked, error, reason):
    calls = []

    def run(executable, arguments, timeout):
        calls.append(executable)
        raise error
    result = report()
    enrich_gpu(result, run=run, timeout=3)
    checked(result)
    assert calls == ["nvidia-smi"]
    assert result["gpu_inventory"]["devices"][0]["device_kind"]["reason"] == reason
    assert "/private" not in json.dumps(result)


def test_wsl_driver_nvidia_smi_is_used_when_not_on_path(monkeypatch, checked, tmp_path):
    wsl = tmp_path / "wsl-nvidia-smi"
    wsl.write_bytes(b"")
    monkeypatch.setattr(gpu_probe, "WSL_NVIDIA_SMI", str(wsl))
    calls = []
    result = normalize(inventory("linux-x86-nvidia"))
    enrich_gpu(result, run=smi(RTX, executable=str(wsl), calls=calls), timeout=3)
    checked(result)
    assert [name for name, _ in calls] == ["nvidia-smi", str(wsl), str(wsl), str(wsl)]
    assert result["memory"]["pools"][1]["kind"] == "dedicated_vram"
