"""Synthetic Fastfetch inputs test HW-01 behavior, never real hardware support."""

import importlib.util
import json
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker, ValidationError

from compass_agent.normalize import normalize


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).with_name("fixtures")
STAMP = "2026-11-07T00:00:00Z"
SPEC = importlib.util.spec_from_file_location(
    "normalizer_test_semantics", ROOT / "tools/check_hardware_semantics.py"
)
SEMANTICS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SEMANTICS)

PLATFORMS = [
    ("apple-m5-max-macos", "macos", "aarch64", "Apple M5 Max", 18, 18,
     137438953472, "apple", "Apple M5 Max"),
    ("linux-x86-nvidia", "linux", "x86_64", "AMD Ryzen 9 7950X", 16, 32,
     68719476736, "nvidia", "NVIDIA GeForce RTX 4090"),
    ("windows-nvidia-dxgi", "windows", "x86_64", "Intel Core i7-14700K", 20, 28,
     34359738368, "nvidia", "NVIDIA GeForce RTX 4080"),
    ("linux-arm64-gb10-spark", "linux", "aarch64", "NVIDIA GB10", 20, 20,
     128000000000, "nvidia", "NVIDIA GB10"),
    ("wsl-x86-amd-igpu", "linux", "x86_64", "AMD Ryzen 7 7840U", 8, 16,
     17179869184, "amd", "AMD Radeon 780M"),
    ("linux-amd-dgpu", "linux", "x86_64", "AMD Ryzen 9 7900X", 12, 24,
     68719476736, "amd", "AMD Radeon RX 7900 XTX"),
    ("linux-intel-gpu", "linux", "x86_64", "Intel Core Ultra 7 155H", 16, 22,
     34359738368, "intel", "Intel Arc Graphics"),
    ("cpu-only-empty-gpu", "linux", "x86_64", "AMD EPYC 9354P", 32, 64,
     274877906944, None, None),
]
NAMES = [case[0] for case in PLATFORMS]
# Expected disk medium per synthetic fixture: (value, unknown reason).
MEDIA = {
    "apple-m5-max-macos": ("ssd", None), "linux-x86-nvidia": ("ssd", None),
    "windows-nvidia-dxgi": ("ssd", None), "linux-arm64-gb10-spark": ("ssd", None),
    "wsl-x86-amd-igpu": (None, "virtualization_boundary"),  # virtual disk under WSL
    "linux-amd-dgpu": (None, "not_measured"),  # one SSD and one HDD: no volume mapping
    "linux-intel-gpu": ("ssd", None),  # the removable HDD is ignored
    "cpu-only-empty-gpu": ("hdd", None),
}
LIST_MODULES = ("GPU", "PhysicalDisk")
MODULE_FACTS = [
    ("OS", ("system", "distribution")),
    ("Kernel", ("system", "architecture")),
    ("CPU", ("cpu", "model")),
    ("Memory", ("memory", "environment_total_bytes")),
    ("GPU", None),
    ("PhysicalDisk", ("storage", "volumes", 0, "medium")),
]


def payload(name="linux-x86-nvidia"):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def module(data, name):
    return next(item for item in data if item["type"] == name)


def at(node, path):
    for part in path:
        node = node[part]
    return node


def assert_unknown(fact, reason=None):
    assert fact["value"] is None
    assert fact["status"] == "unknown"
    assert fact["confidence"] == "unknown"
    assert fact["reason"] if reason is None else fact["reason"] == reason


def stable_content(report):
    """Only IDs and collection timestamps may vary across repeat observations."""
    result = deepcopy(report)
    del result["report_id"]
    del result["created_at"]
    for source in result["evidence"]:
        del source["recorded_at"]
        del source["observed_at"]
    return result


@pytest.fixture(scope="module")
def validator():
    schema = json.loads((ROOT / "contracts/hardware-capability.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    checker = FormatChecker()
    assert {"date-time", "uri"} <= checker.checkers.keys()
    assert not checker.conforms("2026-11-07T00:00:00", "date-time")
    assert not checker.conforms("not a URI", "uri")
    return Draft202012Validator(schema, format_checker=checker)


@pytest.fixture
def normalize_report(validator):
    def checked(data, **options):
        kwargs = {"version": "2.61.0", "observed_at": STAMP, **options}
        report = normalize(data, **kwargs)
        validator.validate(report)
        assert SEMANTICS.validate_report_semantics(report) == []
        # No non-JSON numeric values or Python-only objects may reach serialization.
        assert json.loads(json.dumps(report, allow_nan=False)) == report
        return report
    return checked


@pytest.mark.parametrize("path,value", [
    (("created_at",), "2026-11-07T00:00:00"),
    (("evidence", 0, "observed_at"), "not-a-date"),
    (("evidence", 0, "reference_url"), "not a URI"),
])
def test_contract_validation_actually_rejects_bad_formats(normalize_report, validator, path, value):
    report = normalize_report(payload())
    at(report, path[:-1])[path[-1]] = value
    with pytest.raises(ValidationError):
        validator.validate(report)


@pytest.mark.parametrize(
    "name,os_name,arch,cpu,physical,logical,total,vendor,gpu_name", PLATFORMS, ids=NAMES
)
def test_cross_platform_inventory_preserves_only_observed_facts(
    normalize_report, name, os_name, arch, cpu, physical, logical, total, vendor, gpu_name
):
    report = normalize_report(payload(name))
    assert report["schema_version"] == "0.2.0"
    assert report["report_kind"] == "observation"
    assert report["system"]["os"]["value"] == os_name
    assert report["system"]["architecture"]["value"] == arch
    assert report["cpu"]["model"]["value"] == cpu
    assert report["cpu"]["physical_cores"]["value"] == physical
    assert report["cpu"]["logical_cores"]["value"] == logical
    assert report["memory"]["environment_total_bytes"]["value"] == total
    assert report["memory"]["environment_total_bytes"]["status"] == "observed"
    inventory = report["gpu_inventory"]
    assert inventory["status"] == ("partial" if vendor else "unknown")
    assert [(gpu["vendor"]["value"], gpu["model"]["value"])
            for gpu in inventory["devices"]] == ([(vendor, gpu_name)] if vendor else [])
    for field in ("physical_host_os", "physical_host_os_version"):
        assert_unknown(report["system"][field], "virtualization_boundary")
    if os_name in {"macos", "windows"}:
        assert report["system"]["wsl_version"]["status"] == "not_applicable"
    [volume] = report["storage"]["volumes"]
    assert (volume["id"], volume["role"], volume["scope"]) == ("user-data", "user_data", "execution_environment")
    medium, reason = MEDIA[name]
    if medium:
        assert (volume["medium"]["value"], volume["medium"]["confidence"]) == (medium, "medium")
    else:
        assert_unknown(volume["medium"], reason)
    for field in ("total_bytes", "available_bytes"):
        assert_unknown(volume[field], "probe_not_implemented")


@pytest.mark.parametrize("kernel_name,expected_os", [
    ("WIN32_NT", "windows"), ("WIN32_NT-custom", None),
])
def test_windows_reported_kernel_with_amd_and_nvidia_devices(
    normalize_report, kernel_name, expected_os,
):
    # Reconstruct PR #37's reported fields, not a capture from that machine.
    data = payload("windows-nvidia-dxgi")
    module(data, "Kernel")["result"]["name"] = kernel_name
    module(data, "OS")["result"].update(id="Windows 11", idLike="Windows", name="Windows")
    module(data, "CPU")["result"] = {
        "cpu": "AMD Ryzen 7 7800X3D", "cores": {"physical": 8, "logical": 16},
    }
    module(data, "GPU")["result"] = [
        {"name": "AMD Radeon Graphics", "vendor": "AMD"},
        {"name": "NVIDIA GeForce RTX 4080 SUPER", "vendor": "NVIDIA"},
    ]
    report = normalize_report(data)
    if expected_os is None:
        assert_unknown(report["system"]["os"], "missing_field")
    else:
        assert report["system"]["os"]["value"] == expected_os
        assert report["system"]["os"]["status"] == "observed"
        assert report["system"]["os"]["evidence_id"] == "fastfetch-kernel"
        assert report["system"]["wsl_version"]["status"] == "not_applicable"
    assert report["cpu"]["model"]["value"] == "AMD Ryzen 7 7800X3D"
    assert [(gpu["vendor"]["value"], gpu["model"]["value"])
            for gpu in report["gpu_inventory"]["devices"]] == [
        ("amd", "AMD Radeon Graphics"), ("nvidia", "NVIDIA GeForce RTX 4080 SUPER"),
    ]
    assert report["gpu_inventory"]["status"] == "partial"
    for gpu in report["gpu_inventory"]["devices"]:
        assert_unknown(gpu["addressable_memory_limit_bytes"], "probe_not_implemented")
        assert gpu["memory_pool_ids"] == []


@pytest.mark.parametrize("name", NAMES)
def test_memory_topology_limits_and_model_support_require_separate_probes(normalize_report, name):
    report = normalize_report(payload(name))
    assert report["runtimes"] == []
    assert_unknown(report["memory"]["environment_available_bytes"], "probe_not_implemented")
    pools = report["memory"]["pools"]
    assert len(pools) == 1
    assert pools[0]["kind"] == "system_ram"
    assert pools[0]["scope"] == "execution_environment"
    assert pools[0]["total_bytes"] == report["memory"]["environment_total_bytes"]
    assert_unknown(pools[0]["available_bytes"], "probe_not_implemented")
    assert report["cpu"]["memory_pool_ids"] == [pools[0]["id"]]
    for gpu in report["gpu_inventory"]["devices"]:
        for field in ("architecture", "addressable_memory_limit_bytes"):
            assert_unknown(gpu[field], "probe_not_implemented")
        if name == "wsl-x86-amd-igpu":
            assert (gpu["device_kind"]["value"], gpu["device_kind"]["confidence"]) == ("integrated", "medium")
        else:
            assert_unknown(gpu["device_kind"], "probe_not_implemented")
        assert gpu["memory_pool_ids"] == []


@pytest.mark.parametrize("name,changes,signals,expected", [
    ("wsl-x86-amd-igpu", {"type": "Discrete"}, (), "discrete"),
    ("wsl-x86-amd-igpu", {"type": "Unknown"}, (), None),
    ("wsl-x86-amd-igpu", {"type": None}, (), None),
    ("wsl-x86-amd-igpu", {"platformApi": "DRM (card0)"}, (), None),
    ("wsl-x86-amd-igpu", {"platformApi": "WDDM 3.2 private-sentinel"}, (), None),
    ("wsl-x86-amd-igpu", {"platformApi": ["WDDM 3.2"]}, (), None),
    ("wsl-x86-amd-igpu", {}, ("container",), None),
    # A GB10 SoC is reported as Discrete by the Linux DRM path; never promote it.
    ("linux-arm64-gb10-spark", {"type": "Discrete", "platformApi": "DRM (card0)"}, (), None),
    ("linux-arm64-gb10-spark", {"type": "Discrete", "platformApi": "WDDM 3.2"}, (), None),
    ("windows-nvidia-dxgi", {"type": "Discrete", "platformApi": "WDDM 3.2"}, (), None),
])
def test_gpu_kind_is_observed_only_from_wsl_adapter_flags(
    normalize_report, name, changes, signals, expected
):
    data = payload(name)
    module(data, "GPU")["result"][0].update(changes)
    kind = normalize_report(data, context_signals=signals)["gpu_inventory"]["devices"][0]["device_kind"]
    if expected:
        assert (kind["value"], kind["status"], kind["confidence"]) == (expected, "observed", "medium")
    else:
        assert_unknown(kind, "probe_not_implemented")


def disk(kind="SSD", removable=False):
    return {"name": "private-sentinel", "devPath": "/dev/private-sentinel", "serial": "private-sentinel",
            "kind": kind, "removable": removable, "size": 1}


@pytest.mark.parametrize("disks,signals,value,reason", [
    ([disk("SSD"), disk("SSD")], (), "ssd", None),
    ([disk("HDD")], (), "hdd", None),
    ([disk("SSD"), disk("HDD")], (), None, "not_measured"),
    ([disk("SSD"), disk("Unknown")], (), None, "not_measured"),
    ([disk("HDD", removable=True)], (), None, "not_measured"),
    ([], (), None, "not_measured"),
    ([disk("ssd")], (), None, "not_measured"),
    ([disk(None)], (), None, "not_measured"),
    ([disk("SSD")], ("vm",), None, "virtualization_boundary"),
    ([disk("SSD")], ("container",), None, "virtualization_boundary"),
])
def test_disk_medium_requires_every_fixed_disk_to_agree(normalize_report, disks, signals, value, reason):
    data = payload()
    module(data, "PhysicalDisk")["result"] = disks
    report = normalize_report(data, context_signals=signals)
    medium = report["storage"]["volumes"][0]["medium"]
    if value:
        assert (medium["value"], medium["status"], medium["confidence"]) == (value, "observed", "medium")
    else:
        assert_unknown(medium, reason)
    assert "private-sentinel" not in json.dumps(report)


@pytest.mark.parametrize("entry", [None, "SSD", [], {"kind": "SSD"}, {"kind": "SSD", "removable": "false"},
                                   {"kind": "SSD", "removable": 0}])
def test_malformed_disk_entry_makes_the_medium_unverified(normalize_report, entry):
    data = payload()
    module(data, "PhysicalDisk")["result"] = [disk("SSD"), entry]
    report = normalize_report(data)
    assert_unknown(report["storage"]["volumes"][0]["medium"], "not_measured")
    assert {"code": "parse_error", "field_paths": ["/storage"]}.items() <= next(
        error for error in report["errors"] if error["field_paths"] == ["/storage"]).items()


def test_fallback_source_keeps_the_inventory_failure_for_what_it_cannot_provide(normalize_report):
    data = [entry for entry in payload() if entry["type"] in ("OS", "Kernel", "CPU", "Memory")]
    report = normalize_report(data, version="unknown", failure="command_unavailable", source="platform")
    assert report["cpu"]["model"]["value"] == "AMD Ryzen 9 7950X"
    assert report["cpu"]["model"]["evidence_id"] == "platform-cpu"
    assert report["memory"]["environment_total_bytes"]["value"] == 68719476736
    assert report["gpu_inventory"] == {"status": "unknown", "evidence_ids": ["platform-gpu"], "devices": []}
    assert_unknown(report["storage"]["volumes"][0]["medium"], "command_unavailable")
    assert sorted((error["code"], error["field_paths"]) for error in report["errors"]) == [
        ("command_unavailable", ["/gpu_inventory"]), ("command_unavailable", ["/storage"])]
    assert all(item["id"].startswith("platform-") and "fallback" in item["source"]
               for item in report["evidence"])
    with pytest.raises(ValueError):
        normalize(data, source="private-sentinel")


@pytest.mark.parametrize("used", [0, 1, 68719476736, 68719476737, -1, True, None])
def test_memory_used_is_never_subtracted_to_invent_available_memory(normalize_report, used):
    data = payload()
    baseline = normalize_report(data)
    module(data, "Memory")["result"]["used"] = used
    assert stable_content(normalize_report(data)) == stable_content(baseline)


def test_apple_shared_working_set_is_not_ram_available_memory_or_limit(normalize_report):
    data = payload("apple-m5-max-macos")
    baseline = normalize_report(data)
    module(data, "GPU")["result"][0]["memory"]["shared"]["total"] = 1
    report = normalize_report(data)
    assert stable_content(report) == stable_content(baseline)
    assert report["memory"]["environment_total_bytes"]["value"] == 137438953472
    del module(data, "Memory")["result"]["total"]
    report = normalize_report(data)
    assert_unknown(report["memory"]["environment_total_bytes"], "missing_field")
    assert_unknown(report["memory"]["pools"][0]["total_bytes"], "missing_field")


@pytest.mark.parametrize("data", [None, {}, "[]", 42, True])
def test_malformed_top_level_is_a_valid_unknown_report(normalize_report, data):
    report = normalize_report(data)
    assert_unknown(report["cpu"]["model"], "parse_error")
    assert_unknown(report["memory"]["environment_total_bytes"], "parse_error")
    assert report["gpu_inventory"]["status"] == "unknown"
    assert report["gpu_inventory"]["devices"] == []


@pytest.mark.parametrize("entry", [None, False, 7, "GPU", [], {}, {"type": None},
                                    {"type": []}, {"type": {}}])
def test_malformed_module_does_not_erase_other_observations(normalize_report, entry):
    report = normalize_report(payload() + [entry])
    assert report["cpu"]["model"]["value"] == "AMD Ryzen 9 7950X"
    assert report["gpu_inventory"]["devices"][0]["vendor"]["value"] == "nvidia"
    assert "parse_error" in {error["code"] for error in report["errors"]}


@pytest.mark.parametrize("name,path", MODULE_FACTS)
@pytest.mark.parametrize("bad_result", [False, 17, "wrong-shape"])
def test_wrong_module_result_type_is_unknown(normalize_report, name, path, bad_result):
    data = payload()
    module(data, name)["result"] = bad_result
    report = normalize_report(data)
    if path:
        assert_unknown(at(report, path), "parse_error")
    else:
        assert report["gpu_inventory"]["devices"] == []
        assert report["gpu_inventory"]["status"] == "unknown"
    assert "parse_error" in {error["code"] for error in report["errors"]}


@pytest.mark.parametrize("name,path", MODULE_FACTS)
def test_module_result_list_and_object_are_not_interchangeable(normalize_report, name, path):
    data = payload()
    module(data, name)["result"] = {} if name in LIST_MODULES else []
    report = normalize_report(data)
    if path:
        assert_unknown(at(report, path), "parse_error")
    else:
        assert report["gpu_inventory"]["status"] == "unknown"
    assert "parse_error" in {error["code"] for error in report["errors"]}


@pytest.mark.parametrize("name,path", MODULE_FACTS)
@pytest.mark.parametrize("absence", ["module", "result", "null"])
def test_missing_or_null_modules_preserve_other_module_results(
    normalize_report, name, path, absence
):
    data = payload()
    entry = module(data, name)
    if absence == "module":
        data.remove(entry)
    elif absence == "result":
        del entry["result"]
    else:
        entry["result"] = None
    report = normalize_report(data)
    if path:
        assert_unknown(at(report, path), "missing_field")
    else:
        assert report["gpu_inventory"]["devices"] == []
        assert report["gpu_inventory"]["status"] == "unknown"
    if name != "CPU":
        assert report["cpu"]["model"]["value"] == "AMD Ryzen 9 7950X"
    if name != "Memory":
        assert report["memory"]["environment_total_bytes"]["value"] == 68719476736


@pytest.mark.parametrize("name,path", MODULE_FACTS)
@pytest.mark.parametrize("duplicate_kind", ["identical", "conflicting", "error-then-valid"])
def test_duplicate_modules_cannot_select_or_merge_an_arbitrary_winner(
    normalize_report, name, path, duplicate_kind
):
    data = payload()
    duplicate = deepcopy(module(data, name))
    if duplicate_kind == "conflicting":
        duplicate["result"] = [] if name in LIST_MODULES else {}
    elif duplicate_kind == "error-then-valid":
        module(data, name).update(error="permission denied")
    data.extend([duplicate, deepcopy(duplicate)])
    report = normalize_report(data)
    if path:
        assert_unknown(at(report, path), "parse_error")
    else:
        assert report["gpu_inventory"]["devices"] == []
        assert report["gpu_inventory"]["status"] == "unknown"
    assert "parse_error" in {error["code"] for error in report["errors"]}


@pytest.mark.parametrize("name,source_path,target", [
    ("Memory", ("total",), ("memory", "environment_total_bytes")),
    ("CPU", ("cores", "physical"), ("cpu", "physical_cores")),
    ("CPU", ("cores", "logical"), ("cpu", "logical_cores")),
])
@pytest.mark.parametrize("bad_value", [-1, True, False, 1.5, "18", [], {}])
def test_numeric_facts_reject_negative_boolean_and_noninteger_values(
    normalize_report, name, source_path, target, bad_value
):
    data = payload()
    at(module(data, name)["result"], source_path[:-1])[source_path[-1]] = bad_value
    assert_unknown(at(normalize_report(data), target), "parse_error")


@pytest.mark.parametrize("cores", [None, [], "16", True, 16])
def test_invalid_cpu_core_structure_does_not_discard_model(normalize_report, cores):
    data = payload()
    module(data, "CPU")["result"]["cores"] = cores
    report = normalize_report(data)
    assert report["cpu"]["model"]["value"] == "AMD Ryzen 9 7950X"
    assert_unknown(report["cpu"]["physical_cores"])
    assert_unknown(report["cpu"]["logical_cores"])
    assert "parse_error" in {error["code"] for error in report["errors"]}


@pytest.mark.parametrize("name,source_path,target", [
    ("CPU", ("cpu",), ("cpu", "model")),
    ("CPU", ("cores", "physical"), ("cpu", "physical_cores")),
    ("CPU", ("cores", "logical"), ("cpu", "logical_cores")),
    ("Memory", ("total",), ("memory", "environment_total_bytes")),
    ("Kernel", ("architecture",), ("system", "architecture")),
    ("GPU", (0, "name"), ("gpu_inventory", "devices", 0, "model")),
    ("GPU", (0, "vendor"), ("gpu_inventory", "devices", 0, "vendor")),
    ("GPU", (0, "driver"), ("gpu_inventory", "devices", 0, "driver_version")),
])
@pytest.mark.parametrize("missing", [False, True], ids=["null", "absent"])
def test_missing_values_remain_null_not_zero_or_inferred(
    normalize_report, name, source_path, target, missing
):
    data = payload()
    source = at(module(data, name)["result"], source_path[:-1])
    if missing:
        del source[source_path[-1]]
    else:
        source[source_path[-1]] = None
    assert_unknown(at(normalize_report(data), target), "missing_field")


def test_cpu_model_uses_cpu_key_and_never_name_alias(normalize_report):
    data = payload()
    cpu = module(data, "CPU")["result"]
    cpu["name"] = "Wrong model from unrelated field"
    assert normalize_report(data)["cpu"]["model"]["value"] == "AMD Ryzen 9 7950X"
    del cpu["cpu"]
    assert_unknown(normalize_report(data)["cpu"]["model"], "missing_field")


@pytest.mark.parametrize("bad_gpu", [None, [], False, 7, "NVIDIA"])
def test_malformed_gpu_entries_do_not_hide_valid_sibling_devices(normalize_report, bad_gpu):
    data = payload()
    module(data, "GPU")["result"].insert(0, bad_gpu)
    report = normalize_report(data)
    assert report["gpu_inventory"]["status"] == "partial"
    assert [gpu["model"]["value"] for gpu in report["gpu_inventory"]["devices"]] == [
        "NVIDIA GeForce RTX 4090"
    ]
    assert "parse_error" in {error["code"] for error in report["errors"]}


@pytest.mark.parametrize("gpu_list", [
    [], [None, False, "bad", []], [{}],
    [{"name": None, "vendor": None}],
    [{"name": [], "vendor": False}],
    [{"driver": "580.00.01", "memory": {"dedicated": {"total": 25769803776}}}],
])
def test_empty_or_entirely_malformed_gpu_list_does_not_prove_absence(normalize_report, gpu_list):
    data = payload()
    module(data, "GPU")["result"] = gpu_list
    report = normalize_report(data)
    assert report["gpu_inventory"]["status"] == "unknown"
    assert report["gpu_inventory"]["devices"] == []
    assert report["runtimes"] == []
    assert "missing_field" in {error["code"] for error in report["errors"]}


def test_same_model_and_mixed_vendor_gpus_keep_separate_stable_ids(normalize_report):
    data = payload()
    gpus = module(data, "GPU")["result"]
    gpus.append(deepcopy(gpus[0]))
    gpus.append(module(payload("linux-amd-dgpu"), "GPU")["result"][0])
    first, second = normalize_report(data), normalize_report(data)
    devices = first["gpu_inventory"]["devices"]
    assert len(devices) == 3
    assert len({gpu["id"] for gpu in devices}) == 3
    assert [gpu["vendor"]["value"] for gpu in devices] == ["nvidia", "nvidia", "amd"]
    assert [gpu["id"] for gpu in devices] == [
        gpu["id"] for gpu in second["gpu_inventory"]["devices"]
    ]
    assert all(gpu["memory_pool_ids"] == [] for gpu in devices)
    assert len(first["memory"]["pools"]) == 1


def test_extra_fields_and_unknown_modules_cannot_leak_private_or_inferred_data(normalize_report):
    data = payload()
    baseline = normalize_report(data)
    private = {
        "serial": "SYNTHETIC-PRIVATE-SERIAL",
        "deviceId": "SYNTHETIC-PRIVATE-DEVICE",
        "path": "/Users/synthetic-private/project",
        "user": "synthetic-private-user",
    }
    for entry in data:
        entry.update(private)
        results = entry["result"] if isinstance(entry["result"], list) else [entry["result"]]
        for result in results:
            result.update(private)
    module(data, "Kernel")["result"]["version"] = "private kernel build /home/private"
    module(data, "GPU")["result"][0].update(
        architecture="Blackwell", cuda=True, rocm=True, supported=True
    )
    data.extend([
        {"type": "Host", "result": private},
        {"type": "Runtime", "result": {"cuda": True, "inference": "PASSED"}},
    ])
    report = normalize_report(data)
    assert stable_content(report) == stable_content(baseline)
    for value in private.values():
        assert value not in json.dumps(report)
    assert "private kernel build" not in json.dumps(report)


def test_kernel_version_is_not_a_release_fallback(normalize_report):
    data = payload()
    kernel = module(data, "Kernel")["result"]
    del kernel["release"]
    kernel["version"] = "private-build-user"
    report = normalize_report(data)
    assert_unknown(report["system"]["kernel_version"], "missing_field")
    assert "private-build-user" not in json.dumps(report)


@pytest.mark.parametrize("name", ["Debian GNU/Linux", "Example OS/Linux (Community)"])
def test_os_display_name_preserves_interior_slash(normalize_report, name):
    data = payload()
    module(data, "OS")["result"]["name"] = name
    report = normalize_report(data)
    assert report["system"]["distribution"]["value"] == name
    assert report["system"]["distribution"]["status"] == "observed"
    assert report["errors"] == []


def test_slash_allowance_does_not_extend_to_other_facts(normalize_report):
    data = payload()
    module(data, "CPU")["result"]["cpu"] = "private-sentinel/device"
    report = normalize_report(data)
    assert_unknown(report["cpu"]["model"], "parse_error")
    assert "private-sentinel" not in json.dumps(report)


@pytest.mark.parametrize("name,source_path,target", [
    ("OS", ("name",), ("system", "distribution")),
    ("CPU", ("cpu",), ("cpu", "model")),
    ("Kernel", ("release",), ("system", "kernel_version")),
    ("GPU", (0, "name"), ("gpu_inventory", "devices", 0, "model")),
    ("GPU", (0, "vendor"), ("gpu_inventory", "devices", 0, "vendor")),
    ("GPU", (0, "driver"), ("gpu_inventory", "devices", 0, "driver_version")),
])
@pytest.mark.parametrize("value", [
    "/Users/private-sentinel/device", "C:\\Users\\private-sentinel\\device",
    "/home/alice/private-sentinel", "../private-sentinel", "./private-sentinel",
    "~/private-sentinel", "~alice/private-sentinel", "//server/private-sentinel",
    "private-sentinel/", "OS /private-sentinel",
    "OS (/home/alice/private-sentinel)", "OS ../private-sentinel",
    "relative/private-sentinel/device", "https://private-sentinel.example",
    "relative/private-sentinel dir/device",
    "private-sentinel@example.com", "private-sentinel\x85forged",
    "private-sentinel\nforged", "\x1b[31mprivate-sentinel", "x" * 257, 123, True, [], {},
])
def test_invalid_text_fields_are_unknown_and_not_echoed(
    normalize_report, name, source_path, target, value
):
    data = payload()
    at(module(data, name)["result"], source_path[:-1])[source_path[-1]] = value
    report = normalize_report(data)
    assert_unknown(at(report, target), "parse_error")
    assert "private-sentinel" not in json.dumps(report)


@pytest.mark.parametrize("error,code", [
    ("Permission denied /home/private-sentinel", "permission_denied"),
    ("Access denied C:\\Users\\private-sentinel", "permission_denied"),
    ("Timed out reading /Users/private-sentinel", "timeout"),
    ("Unexpected private-sentinel diagnostic", "not_collected"),
    (None, "not_collected"),
    ({"private-sentinel": "secret"}, "not_collected"),
])
def test_module_errors_discard_raw_diagnostics_and_preserve_other_facts(
    normalize_report, error, code
):
    data = payload()
    module(data, "GPU")["error"] = error
    report = normalize_report(data)
    assert report["gpu_inventory"]["devices"] == []
    assert report["gpu_inventory"]["status"] == "unknown"
    assert report["cpu"]["model"]["value"] == "AMD Ryzen 9 7950X"
    assert code in {item["code"] for item in report["errors"]}
    assert "private-sentinel" not in json.dumps(report)


@pytest.mark.parametrize("release,generation", [
    ("6.6.87.2-microsoft-standard-WSL2", 2),
    ("6.6.87.2-MICROSOFT-standard-wsl2", 2),
    ("4.4.0-Microsoft", None),
])
def test_wsl_guest_observations_do_not_become_host_facts(normalize_report, release, generation):
    data = payload("wsl-x86-amd-igpu")
    module(data, "Kernel")["result"]["release"] = release
    report = normalize_report(data)
    assert report["system"]["execution_context"]["value"] == "wsl"
    assert report["system"]["wsl_version"]["value"] == generation
    if generation is None:
        assert_unknown(report["system"]["wsl_version"])
    assert report["memory"]["environment_total_bytes"]["value"] == 17179869184
    assert report["memory"]["environment_total_bytes"]["status"] == "observed"
    assert report["memory"]["pools"][0]["scope"] == "execution_environment"
    assert report["gpu_inventory"]["devices"][0]["memory_pool_ids"] == []
    assert_unknown(report["system"]["physical_host_os"], "virtualization_boundary")
    assert_unknown(report["system"]["physical_host_os_version"], "virtualization_boundary")


def test_wsl2_takes_precedence_over_generic_vm_signal(normalize_report):
    report = normalize_report(payload("wsl-x86-amd-igpu"), context_signals=("vm",))
    assert report["system"]["execution_context"]["value"] == "wsl"
    assert report["system"]["execution_context"]["status"] == "observed"
    assert report["system"]["wsl_version"]["value"] == 2
    assert report["system"]["wsl_version"]["status"] == "observed"
    assert report["memory"]["environment_total_bytes"]["value"] == 17179869184
    assert report["memory"]["environment_total_bytes"]["status"] == "observed"


def test_container_over_wsl2_and_vm_preserves_generation_but_not_ram_capacity(normalize_report):
    report = normalize_report(
        payload("wsl-x86-amd-igpu"), context_signals=("container", "vm")
    )
    assert report["system"]["execution_context"]["value"] == "container"
    assert report["system"]["execution_context"]["status"] == "observed"
    assert report["system"]["wsl_version"]["value"] == 2
    assert report["system"]["wsl_version"]["status"] == "observed"
    assert_unknown(report["memory"]["environment_total_bytes"], "virtualization_boundary")
    assert_unknown(report["memory"]["pools"][0]["total_bytes"], "virtualization_boundary")


def test_bare_microsoft_marker_takes_precedence_over_vm_without_guessing_generation(
    normalize_report,
):
    data = payload("wsl-x86-amd-igpu")
    module(data, "Kernel")["result"]["release"] = "4.4.0-Microsoft"
    report = normalize_report(data, context_signals=("vm",))
    assert report["system"]["execution_context"]["value"] == "wsl"
    assert report["system"]["execution_context"]["status"] == "observed"
    assert_unknown(report["system"]["wsl_version"])


@pytest.mark.parametrize("name", ["linux-x86-nvidia", "wsl-x86-amd-igpu"])
@pytest.mark.parametrize("signals", [("container",), ("container", "vm")])
def test_container_meminfo_total_cannot_be_promoted_to_usable_environment_capacity(
    normalize_report, name, signals
):
    report = normalize_report(payload(name), context_signals=signals)
    assert report["system"]["execution_context"]["value"] == "container"
    assert_unknown(report["memory"]["environment_total_bytes"], "virtualization_boundary")
    assert_unknown(report["memory"]["pools"][0]["total_bytes"], "virtualization_boundary")
    assert_unknown(report["memory"]["environment_available_bytes"])
    assert_unknown(report["system"]["physical_host_os"], "virtualization_boundary")
    assert_unknown(report["system"]["physical_host_os_version"], "virtualization_boundary")
    assert report["memory"]["pools"][0]["scope"] == "execution_environment"
    assert all(source["scope"] != "physical_host" for source in report["evidence"])


def test_vm_observations_stay_within_guest_scope(normalize_report):
    report = normalize_report(payload(), context_signals=("vm",))
    assert report["system"]["execution_context"]["value"] == "vm"
    assert report["memory"]["environment_total_bytes"]["value"] == 68719476736
    assert report["memory"]["pools"][0]["scope"] == "execution_environment"
    assert_unknown(report["system"]["physical_host_os"], "virtualization_boundary")
    assert_unknown(report["system"]["physical_host_os_version"], "virtualization_boundary")


@pytest.mark.parametrize("signals", [(), ("native_host",), ("private-sentinel",)])
def test_absence_of_positive_virtualization_signal_does_not_prove_native_host(
    normalize_report, signals
):
    report = normalize_report(payload(), context_signals=signals)
    assert_unknown(report["system"]["execution_context"], "virtualization_boundary")
    assert "private-sentinel" not in json.dumps(report)


@pytest.mark.parametrize("name", NAMES)
def test_repeat_collection_changes_only_identity_and_timestamps_without_mutating_input(
    normalize_report, name
):
    data = payload(name)
    original = deepcopy(data)
    first = normalize_report(data)
    second = normalize_report(data, observed_at="2026-11-07T00:01:00Z")
    assert data == original
    assert first["report_id"] != second["report_id"]
    assert first["created_at"] == STAMP
    assert second["created_at"] == "2026-11-07T00:01:00Z"
    assert all(source["observed_at"] == second["created_at"] for source in second["evidence"])
    assert stable_content(first) == stable_content(second)


@pytest.mark.parametrize("version", [None, 261, True, "/Users/private-sentinel/fastfetch",
                                     "2.61.0\nprivate-sentinel"])
def test_untrusted_version_metadata_cannot_leak_into_evidence(normalize_report, version):
    report = normalize_report(payload(), version=version)
    assert "private-sentinel" not in json.dumps(report)
    assert all("Fastfetch unknown" in item["source"] for item in report["evidence"])
