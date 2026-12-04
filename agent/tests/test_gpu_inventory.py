"""Fastfetch-free GPU enumeration with captured tool outputs (DGX Spark nvidia-smi verbatim)."""
import json
import os
import subprocess
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from compass_agent import gpu_probe
from compass_agent.gpu_inventory import NVIDIA_SMI_INVENTORY, discover_gpus, pci_bus
from compass_agent.gpu_probe import enrich_gpu
from compass_agent.normalize import normalize, now
from test_gpu_probe import SEMANTICS

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).with_name("fixtures")
posix = pytest.mark.skipif(os.name != "posix", reason="sysfs symlink layout is POSIX-only")

# Real DGX Spark answers (uuid column not queried).
SPARK_INVENTORY = "0, NVIDIA GB10, 615.71.09, [N/A], [N/A], 0000000F:01:00.0\n"
SPARK_MEMORY = "0, NVIDIA GB10, 615.71.09, [N/A], [N/A]\n"
SPARK_ADDRESSING = "0, ATS\n"
RTX_INVENTORY = "0, NVIDIA GeForce RTX 4090, 580.95.05, 24564, 23012, 00000000:01:00.0\n"
RTX_MEMORY = "0, NVIDIA GeForce RTX 4090, 580.95.05, 24564, 23012\n"
SYSTEM_PROFILER = {"SPDisplaysDataType": [{
    "_name": "Apple M5 Max", "spdisplays_mtlgpufamilysupport": "spdisplays_metal4",
    "spdisplays_ndrvs": [{"_name": "DELL U2724D", "_spdisplays_display-serial-number": "PRIVATE-SERIAL"}],
    "spdisplays_vendor": "sppci_vendor_Apple", "sppci_bus": "spdisplays_builtin", "sppci_cores": "40",
    "sppci_device_type": "spdisplays_gpu", "sppci_model": "Apple M5 Max"}]}


@pytest.fixture(autouse=True)
def no_wsl_nvidia_smi(monkeypatch, tmp_path):
    monkeypatch.setattr(gpu_probe, "WSL_NVIDIA_SMI", str(tmp_path / "absent-nvidia-smi"))
    monkeypatch.setattr("compass_agent.gpu_inventory.WSL_NVIDIA_SMI", str(tmp_path / "absent-nvidia-smi"))


def without_gpu_module(name):
    """The fixture's inventory as if Fastfetch produced no GPU module (e.g. not installed)."""
    payload = json.loads((FIXTURES / (name + ".json")).read_text())
    return normalize([module for module in payload if module["type"] != "GPU"])


def checked(report):
    report["created_at"] = now()
    Draft202012Validator(json.loads((ROOT / "contracts/hardware-capability.schema.json").read_text()),
                         format_checker=FormatChecker()).validate(report)
    assert SEMANTICS.validate_report_semantics(report) == []
    return report


def done(stdout, returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, "")


def tools(*, inventory=None, memory=None, addressing="0, HMM\n", lspci=None, profiler=None, calls=None):
    def run(executable, arguments, timeout):
        if calls is not None:
            calls.append(executable)
        if executable == "nvidia-smi" and inventory is not None:
            if arguments == NVIDIA_SMI_INVENTORY:
                return done(inventory)
            if arguments == gpu_probe.NVIDIA_SMI_MEMORY:
                return done(memory)
            if arguments == gpu_probe.NVIDIA_SMI_CAPABILITY:
                return done("", 2)
            assert arguments == gpu_probe.NVIDIA_SMI_ADDRESSING
            return done(addressing)
        if executable == "lspci" and lspci is not None:
            return done(lspci[arguments[-1]])
        if executable == "/usr/sbin/system_profiler" and profiler is not None:
            assert arguments == ["SPDisplaysDataType", "-json"]
            return done(json.dumps(profiler))
        raise FileNotFoundError(executable)
    return run


def drm(root, cards):
    """Fake /sys/class/drm: card<N>/device -> ../../devices/pci/<bus> with vendor/class files."""
    base = root / "sys/class/drm"
    base.mkdir(parents=True)
    for name, bus, vendor, klass in cards:
        device = root / "sys/devices/pci" / bus
        device.mkdir(parents=True)
        (device / "vendor").write_text(vendor + "\n")
        (device / "class").write_text(klass + "\n")
        (base / name).mkdir()
        (base / name / "device").symlink_to(device)
    (base / "card0-DP-1").mkdir()  # connector entries are not devices
    return root


def test_pci_bus_addresses_compare_across_tools():
    assert pci_bus("0000000F:01:00.0") == pci_bus("000f:01:00.0") == (15, 1, 0, 0)
    assert pci_bus("[N/A]") is None and pci_bus(None) is None


@posix
def test_dgx_spark_without_fastfetch_gets_its_gb10_and_the_shared_pool(tmp_path):
    report = without_gpu_module("linux-arm64-gb10-spark")
    assert report["gpu_inventory"]["devices"] == []
    root = drm(tmp_path / "root", [("card0", "000f:01:00.0", "0x10de", "0x030200")])
    run = tools(inventory=SPARK_INVENTORY, memory=SPARK_MEMORY, addressing=SPARK_ADDRESSING)
    discover_gpus(report, run=run, timeout=3, root=root)
    [gpu] = report["gpu_inventory"]["devices"]  # the DRM card is the same GPU (bus id)
    assert gpu["id"] == "gpu-0"
    assert (gpu["model"]["value"], gpu["vendor"]["value"], gpu["driver_version"]["value"]) == (
        "NVIDIA GB10", "nvidia", "615.71.09")
    assert gpu["model"]["evidence_id"] == "gpu-inventory-nvidia-smi"
    assert report["gpu_inventory"]["status"] == "partial"
    enrich_gpu(report, run=run, timeout=3)
    checked(report)
    assert gpu["memory_pool_ids"] == ["environment-ram"]
    assert report["memory"]["pools"][0]["kind"] == "shared_system"


@posix
def test_discrete_nvidia_and_intel_igpu_are_both_listed_once(tmp_path):
    report = without_gpu_module("linux-x86-nvidia")
    root = drm(tmp_path / "root", [("card0", "0000:01:00.0", "0x10de", "0x030000"),
                                   ("card1", "0000:00:02.0", "0x8086", "0x030000")])
    lspci = {"0000:00:02.0": '0000:00:02.0 "VGA compatible controller" "Intel Corporation" '
                             '"Alder Lake-S GT1 [UHD Graphics 770]" -r0c -p00 "Dell" "Device 0ae8"\n'}
    run = tools(inventory=RTX_INVENTORY, memory=RTX_MEMORY, lspci=lspci)
    discover_gpus(report, run=run, timeout=3, root=root)
    nvidia, intel = report["gpu_inventory"]["devices"]
    assert (nvidia["id"], nvidia["model"]["value"]) == ("gpu-0", "NVIDIA GeForce RTX 4090")
    assert (intel["id"], intel["vendor"]["value"], intel["model"]["value"]) == (
        "gpu-1", "intel", "Alder Lake-S GT1 [UHD Graphics 770]")
    assert intel["model"]["evidence_id"] == "gpu-inventory-drm"
    enrich_gpu(report, run=run, timeout=3)
    checked(report)
    assert nvidia["memory_pool_ids"] == ["gpu-0-vram"]
    assert intel["memory_pool_ids"] == []


@posix
def test_amd_without_lspci_keeps_vendor_and_an_unknown_model(tmp_path):
    report = without_gpu_module("linux-amd-dgpu")
    root = drm(tmp_path / "root", [("card0", "0000:03:00.0", "0x1002", "0x030000"),
                                   ("card1", "0000:04:00.0", "0x1af4", "0x030000"),  # unknown vendor
                                   ("card2", "0000:05:00.0", "0x8086", "0x0b4000")])  # not display class
    discover_gpus(report, run=tools(), timeout=3, root=root)
    [gpu] = report["gpu_inventory"]["devices"]
    assert gpu["vendor"]["value"] == "amd"
    assert (gpu["model"]["status"], gpu["model"]["reason"]) == ("unknown", "not_collected")
    checked(report)


@posix
def test_nvidia_drm_card_without_nvidia_smi_is_still_listed(tmp_path):
    report = without_gpu_module("linux-x86-nvidia")
    root = drm(tmp_path / "root", [("card0", "0000:01:00.0", "0x10de", "0x030000")])
    discover_gpus(report, run=tools(), timeout=3, root=root)
    [gpu] = report["gpu_inventory"]["devices"]
    assert gpu["vendor"]["value"] == "nvidia" and gpu["model"]["status"] == "unknown"
    checked(report)


def test_apple_silicon_without_fastfetch_is_listed_and_linked():
    report = without_gpu_module("apple-m5-max-macos")
    discover_gpus(report, run=tools(profiler=SYSTEM_PROFILER), timeout=3, root=Path("/nonexistent"))
    [gpu] = report["gpu_inventory"]["devices"]
    assert (gpu["model"]["value"], gpu["vendor"]["value"]) == ("Apple M5 Max", "apple")
    assert "PRIVATE-SERIAL" not in json.dumps(report) and "DELL" not in json.dumps(report)

    def metal(executable, arguments, timeout):
        assert arguments[:2] == ["-I", "-c"]
        return done(json.dumps({"devices": [{"vendor": "apple", "name": "Apple M5 Max", "unified": True}]}))
    enrich_gpu(report, run=metal, timeout=3)
    checked(report)
    assert gpu["memory_pool_ids"] == ["environment-ram"]
    assert report["memory"]["pools"][0]["kind"] == "shared_system"


def test_fastfetch_devices_stay_primary_and_nothing_else_runs():
    report = normalize(json.loads((FIXTURES / "linux-x86-nvidia.json").read_text()))
    before = json.dumps(report["gpu_inventory"])
    discover_gpus(report, run=lambda *args: pytest.fail("must not probe"), timeout=3)
    assert json.dumps(report["gpu_inventory"]) == before


@pytest.mark.parametrize("inventory", [
    "0, NVIDIA GB10, 615.71.09, [N/A], [N/A]\n",  # missing bus id column
    "0, [N/A], 615.71.09, [N/A], [N/A], 0000000F:01:00.0\n",  # unnamed handle
    "garbage\n",
])
def test_unusable_nvidia_smi_output_lists_nothing(tmp_path, inventory):
    report = without_gpu_module("linux-arm64-gb10-spark")
    discover_gpus(report, run=tools(inventory=inventory), timeout=3, root=tmp_path)
    assert report["gpu_inventory"]["devices"] == [] and report["gpu_inventory"]["status"] == "unknown"
    checked(report)


def test_wsl_nvidia_smi_path_is_used(tmp_path, monkeypatch):
    wsl = tmp_path / "wsl-nvidia-smi"
    wsl.write_bytes(b"")
    monkeypatch.setattr("compass_agent.gpu_inventory.WSL_NVIDIA_SMI", str(wsl))
    report = without_gpu_module("wsl-x86-amd-igpu")

    def run(executable, arguments, timeout):
        if executable == str(wsl):
            return done(RTX_INVENTORY)
        raise FileNotFoundError(executable)
    discover_gpus(report, run=run, timeout=3, root=tmp_path)
    [gpu] = report["gpu_inventory"]["devices"]
    assert gpu["model"]["value"] == "NVIDIA GeForce RTX 4090"
