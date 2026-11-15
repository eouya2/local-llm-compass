"""Pre-run GPU re-check against the agent's own detection; synthetic probe answers only."""
import json
import subprocess
from types import SimpleNamespace

import pytest

from compass_agent import accelerator_check, gpu_probe
from compass_agent.accelerator_check import accelerator_available, driver_at_least, execution_context
from compass_agent.collect import host_signal

CUDA = {"backend": "cuda", "vendors": ["nvidia"], "execution_contexts": ["native_host", "wsl"],
        "min_driver_version": "580.65.06", "device": "CUDA0"}
METAL = {"backend": "metal", "vendors": ["apple"], "execution_contexts": ["native_host"],
         "min_driver_version": None, "device": "MTL0"}
VULKAN = {"backend": "vulkan", "vendors": ["amd", "intel"], "execution_contexts": ["native_host"],
          "min_driver_version": None, "device": "Vulkan0"}


def done(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


@pytest.fixture
def linux(monkeypatch, tmp_path):
    monkeypatch.setattr(accelerator_check, "sys", SimpleNamespace(platform="linux", executable="python"))
    monkeypatch.setattr(gpu_probe, "WSL_NVIDIA_SMI", str(tmp_path / "absent"))
    root = tmp_path / "root"
    (root / "proc/sys/kernel").mkdir(parents=True)
    (root / "proc/sys/kernel/osrelease").write_text("6.8.0-generic\n")
    return root


def machine(*, virt="none", driver="580.95.05", smi_error=None):
    def run(executable, arguments, timeout):
        if executable == "systemd-detect-virt":
            return done(virt + "\n", 1 if virt == "none" else 0)
        if executable == "nvidia-smi":
            if smi_error is not None:
                raise smi_error
            if arguments == gpu_probe.NVIDIA_SMI_MEMORY:
                return done(f"0, NVIDIA GeForce RTX 4090, {driver}, 24564, 23012\n")
            return done("0, HMM\n")
        raise FileNotFoundError(executable)
    return run


@pytest.mark.parametrize("observed,minimum,expected", [
    ("580.95.05", "580.65.06", True), ("580.65.06", "580.65.06", True), ("580.65", "580.65.06", False),
    ("580.65.6", "580.65.06", True), ("575.57.08", "580.65.06", False), ("615.71.09", "580.65.06", True),
    ("570.26", "570.26", True), ("570.124.06", "570.26", True), ("570.9", "570.26", False),
    ("nvidia (open source) 580.95.05", "580.65.06", False), ("580.95.05 beta", "580.65.06", True),
    (None, "570.26", False), ("anything", None, True), ("580.95.05", "latest", False),
])
def test_driver_versions_compare_numerically(observed, minimum, expected):
    assert driver_at_least(observed, minimum) is expected


@pytest.mark.parametrize("virt,release,marker,expected", [
    ("none", "6.8.0-generic", None, "native_host"),
    ("kvm", "6.8.0-generic", None, "vm"),
    ("docker", "6.8.0-generic", None, "container"),
    ("none", "6.8.0-generic", ".dockerenv", "container"),
    ("wsl", "5.15.167.4-microsoft-standard-WSL2", None, "wsl"),
    ("microsoft", "5.15.167.4-microsoft-standard-WSL2", None, "wsl"),
    ("", "6.8.0-generic", None, None),
])
def test_execution_context_uses_the_report_rules(linux, virt, release, marker, expected):
    (linux / "proc/sys/kernel/osrelease").write_text(release)
    if marker:
        (linux / marker).touch()
    assert execution_context(run=machine(virt=virt), timeout=3, root=linux) == expected


def test_missing_systemd_detect_virt_is_unknown_not_native(linux):
    def run(executable, arguments, timeout):
        raise FileNotFoundError(executable)
    assert execution_context(run=run, timeout=3, root=linux) is None


@pytest.mark.parametrize("answer,expected", [("container-other", "container"), ("vm-other", "vm")])
def test_systemd_generic_virtualization_identifiers_are_boundaries(answer, expected):
    assert host_signal(lambda *args: done(answer + "\n", 0), 3, platform="linux") == expected


def test_nvidia_profile_requires_driver_floor_and_allowed_context(linux):
    platform = ("linux", "x86_64")
    assert accelerator_available(CUDA, platform, run=machine(), timeout=3, root=linux)
    assert not accelerator_available(CUDA, platform, run=machine(driver="575.57.08"), timeout=3, root=linux)
    assert not accelerator_available(CUDA, platform, run=machine(virt="kvm"), timeout=3, root=linux)
    assert not accelerator_available(CUDA, platform, run=machine(virt=""), timeout=3, root=linux)
    assert not accelerator_available(CUDA, platform, run=machine(smi_error=FileNotFoundError("x")),
                                     timeout=3, root=linux)
    (linux / "proc/sys/kernel/osrelease").write_text("5.15.167.4-microsoft-standard-WSL2")
    assert accelerator_available(CUDA, platform, run=machine(virt="wsl"), timeout=3, root=linux)
    assert not accelerator_available(VULKAN, platform, run=machine(virt="wsl"), timeout=3, root=linux)
    assert not accelerator_available(CUDA, None, run=machine(), timeout=3, root=linux)


def test_vulkan_profile_needs_an_amd_or_intel_drm_device(linux):
    platform = ("linux", "x86_64")
    assert not accelerator_available(VULKAN, platform, run=machine(), timeout=3, root=linux)
    card = linux / "sys/class/drm/card0/device"
    card.mkdir(parents=True)
    (card / "vendor").write_text("0x10de\n")
    assert not accelerator_available(VULKAN, platform, run=machine(), timeout=3, root=linux)
    other = linux / "sys/class/drm/card1/device"
    other.mkdir(parents=True)
    (other / "vendor").write_text("0x1002\n")
    assert accelerator_available(VULKAN, platform, run=machine(), timeout=3, root=linux)


@pytest.mark.parametrize("hv_vmm_present", ["0", None])  # None: sysctl absent, unknown context
def test_metal_profile_needs_an_apple_unified_gpu(monkeypatch, tmp_path, hv_vmm_present):
    monkeypatch.setattr(accelerator_check, "sys", SimpleNamespace(platform="darwin", executable="python"))
    rows = {"devices": [{"vendor": "apple", "name": "Apple M5 Max", "unified": True}]}

    def run(executable, arguments, timeout):
        if executable == "/usr/sbin/sysctl":
            assert arguments == ["-n", "kern.hv_vmm_present"]
            if hv_vmm_present is None:
                raise FileNotFoundError(executable)
            return done(hv_vmm_present + "\n")
        assert executable == "python" and arguments[:2] == ["-I", "-c"]
        assert arguments[2] == gpu_probe._SCRIPTS["apple"]
        return done(json.dumps(rows))
    platform = ("macos", "aarch64")
    assert accelerator_available(METAL, platform, run=run, timeout=3, root=tmp_path)
    rows["devices"][0]["unified"] = False
    assert not accelerator_available(METAL, platform, run=run, timeout=3, root=tmp_path)
    rows["devices"][0].update(unified=True, vendor="other")
    assert not accelerator_available(METAL, platform, run=run, timeout=3, root=tmp_path)
    assert not accelerator_available(METAL, ("linux", "aarch64"), run=run, timeout=3, root=tmp_path)


def test_metal_profile_is_refused_inside_a_macos_vm(monkeypatch, tmp_path):
    monkeypatch.setattr(accelerator_check, "sys", SimpleNamespace(platform="darwin", executable="python"))

    def run(executable, arguments, timeout):
        if executable == "/usr/sbin/sysctl":
            return done("1\n")
        return done(json.dumps({"devices": [{"vendor": "apple", "name": "Apple M5 Max", "unified": True}]}))
    assert execution_context(run=run, timeout=3, root=tmp_path) == "vm"
    assert not accelerator_available(METAL, ("macos", "aarch64"), run=run, timeout=3, root=tmp_path)
