"""Storage capacity probe and the inventory fallback used when Fastfetch cannot run."""
import importlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from compass_agent.collect import _run
from compass_agent.normalize import normalize, now
from compass_agent.platform_probe import PLATFORM_SCRIPT, fallback_inventory
from compass_agent.storage_probe import STORAGE_SCRIPT, enrich_storage

collector = importlib.import_module("compass_agent.collect")
ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).with_name("fixtures")
SPEC = importlib.util.spec_from_file_location("storage_semantics", ROOT / "tools/check_hardware_semantics.py")
SEMANTICS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SEMANTICS)
VALIDATOR = Draft202012Validator(
    json.loads((ROOT / "contracts/hardware-capability.schema.json").read_text()),
    format_checker=FormatChecker())
THIS_OS = {"linux": "linux", "darwin": "macos", "win32": "windows"}[sys.platform]
GIB = 1024**3


def valid(report):
    VALIDATOR.validate(report)
    assert SEMANTICS.validate_report_semantics(report) == []
    assert json.loads(json.dumps(report, allow_nan=False)) == report
    return report


def finish(report):
    """The collector stamps the report after its last probe; standalone probes must too."""
    report["created_at"] = now()
    return valid(report)


def inventory(name="linux-x86-nvidia"):
    return normalize(json.loads((FIXTURES / f"{name}.json").read_text()), version="2.61.0")


def answer(value):
    text = value if isinstance(value, str) else json.dumps(value)
    return lambda *args, **kwargs: subprocess.CompletedProcess([], 0, text, "")


def capacity(total=500 * GIB, available=120 * GIB, medium="ssd"):
    return {"total": total, "available": available, "medium": medium}


def probe(report, value):
    enrich_storage(report, run=answer(value), timeout=1)
    return finish(report)


def storage_helpers():
    namespace = {"__name__": "storage_helpers"}
    exec(STORAGE_SCRIPT, namespace)  # defines helpers only; the probe runs under __main__
    return namespace


@pytest.mark.parametrize("medium", ["ssd", "hdd"])
def test_volume_capacity_and_medium_come_from_the_same_device(medium):
    report = probe(inventory(), dict(platform="linux", user_data=capacity(medium=medium), system=None))
    [volume] = report["storage"]["volumes"]
    assert (volume["total_bytes"]["value"], volume["total_bytes"]["confidence"]) == (500 * GIB, "high")
    # Free space can change before a download starts; it is never a reservation.
    assert (volume["available_bytes"]["value"], volume["available_bytes"]["confidence"]) == (120 * GIB, "medium")
    assert (volume["medium"]["value"], volume["medium"]["confidence"]) == (medium, "medium")
    assert volume["medium"]["evidence_id"] == volume["evidence_ids"][0] == "storage-probe"
    assert report["storage"]["evidence_ids"] == ["storage-probe"]
    assert report["errors"] == []


def test_unmapped_volume_keeps_capacity_but_not_a_medium():
    report = probe(inventory(), dict(platform="linux", user_data=capacity(medium=None), system=None))
    volume = report["storage"]["volumes"][0]
    assert volume["available_bytes"]["value"] == 120 * GIB
    assert (volume["medium"]["value"], volume["medium"]["status"], volume["medium"]["reason"]) == (
        None, "unknown", "not_measured")
    assert report["errors"] == []


@pytest.mark.parametrize("name,signals", [
    ("wsl-x86-amd-igpu", ()), ("linux-x86-nvidia", ("vm",)), ("linux-x86-nvidia", ("container",))])
def test_virtual_disk_flags_never_become_the_host_medium(name, signals):
    report = normalize(json.loads((FIXTURES / f"{name}.json").read_text()), version="2.61.0",
                       context_signals=signals)
    probe(report, dict(platform="linux", user_data=capacity(medium="hdd"), system=None))
    volume = report["storage"]["volumes"][0]
    assert volume["total_bytes"]["value"] == 500 * GIB
    assert (volume["medium"]["value"], volume["medium"]["reason"]) == (None, "virtualization_boundary")


def test_separate_system_volume_keeps_its_own_capacity_and_medium():
    report = probe(inventory(), dict(platform="linux", user_data=capacity(medium="hdd"),
                                     system=capacity(64 * GIB, 8 * GIB, "ssd")))
    user_data, system = report["storage"]["volumes"]
    assert (system["id"], system["role"]) == ("system", "system")
    assert (system["total_bytes"]["value"], system["available_bytes"]["value"]) == (64 * GIB, 8 * GIB)
    assert (user_data["medium"]["value"], system["medium"]["value"]) == ("hdd", "ssd")


@pytest.mark.parametrize("value,code", [
    ({"reason": "permission_denied"}, "permission_denied"),
    ({"reason": "not_collected"}, "not_collected"),
    ({"reason": "probe_not_implemented"}, "probe_not_implemented"),
    ({"reason": "/home/private-sentinel"}, "parse_error"),
    ({"reason": "not_collected", "path": "/home/private-sentinel"}, "parse_error"),
    ("private-sentinel", "parse_error"),
    ("[]", "parse_error"),
    ('{"platform":"linux","user_data":{"total":NaN,"available":1,"medium":null},"system":null}', "parse_error"),
    (dict(platform="linux", user_data=capacity(10, 11), system=None), "parse_error"),
    (dict(platform="linux", user_data=capacity(0, 0), system=None), "parse_error"),
    (dict(platform="linux", user_data=capacity(-2, -3), system=None), "parse_error"),
    (dict(platform="linux", user_data=capacity(True, False), system=None), "parse_error"),
    (dict(platform="linux", user_data=capacity(10.0, 1.0), system=None), "parse_error"),
    (dict(platform="linux", user_data=capacity(medium="nvme"), system=None), "parse_error"),
    (dict(platform="linux", user_data=capacity(medium="private-sentinel"), system=None), "parse_error"),
    (dict(platform="linux", user_data={"total": 10, "available": 1}, system=None), "parse_error"),
    (dict(platform="linux", user_data=capacity(), system=capacity(1, 2)), "parse_error"),
    (dict(platform="linux", user_data=dict(capacity(), path="/home/private-sentinel"), system=None), "parse_error"),
    (dict(platform="linux", user_data=capacity(), system=None, path="/home/private-sentinel"), "parse_error"),
    (dict(platform="linux", user_data=capacity()), "parse_error"),
    # Capacity reported for another operating system is not this report's volume.
    (dict(platform="windows", user_data=capacity(), system=None), "parse_error"),
    (dict(platform="private-sentinel", user_data=capacity(), system=None), "parse_error"),
])
def test_unusable_probe_output_stays_unknown_and_is_not_echoed(value, code):
    report = probe(inventory(), value)
    [volume] = report["storage"]["volumes"]
    for field in ("total_bytes", "available_bytes", "medium"):
        assert (volume[field]["value"], volume[field]["status"], volume[field]["reason"]) == (None, "unknown", code)
    assert [(error["code"], error["field_paths"]) for error in report["errors"]] == [
        (code, ["/storage/volumes/0/total_bytes", "/storage/volumes/0/available_bytes",
                "/storage/volumes/0/medium"])]
    assert "private-sentinel" not in json.dumps(report)


@pytest.mark.parametrize("failure,code", [
    (FileNotFoundError("/private-sentinel"), "command_unavailable"),
    (PermissionError("/private-sentinel"), "permission_denied"),
    (subprocess.TimeoutExpired("/private-sentinel", 1), "timeout"),
    (OSError("/private-sentinel"), "not_collected"),
])
def test_process_failure_is_a_sanitized_unknown(failure, code):
    def run(*args, **kwargs):
        raise failure
    report = inventory()
    enrich_storage(report, run=run, timeout=1)
    volume = finish(report)["storage"]["volumes"][0]
    assert volume["available_bytes"]["reason"] == volume["medium"]["reason"] == code
    assert "private-sentinel" not in json.dumps(report)


def sysfs(root, relative, rotational=None, partition=False):
    node = root / relative
    node.mkdir(parents=True)
    if rotational is not None:
        (node / "queue").mkdir()
        (node / "queue" / "rotational").write_text(f"{rotational}\n")
    if partition:
        (node / "partition").write_text("1\n")
    return node


POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="sysfs layout uses POSIX paths and symlinks")


@POSIX_ONLY
def test_linux_medium_follows_the_home_partition_not_other_disks(tmp_path):
    """Fixed SSD + removable HDD: the home's own device decides, whichever it is."""
    flags = storage_helpers()["block_flags"]
    sysfs(tmp_path, "devices/pci0/nvme0n1", rotational=0)
    ssd_part = sysfs(tmp_path, "devices/pci0/nvme0n1/nvme0n1p2", partition=True)
    sysfs(tmp_path, "devices/usb0/sdb", rotational=1)
    usb_part = sysfs(tmp_path, "devices/usb0/sdb/sdb1", partition=True)
    assert flags(str(ssd_part)) == {"0"}
    assert flags(str(usb_part)) == {"1"}


@POSIX_ONLY
def test_linux_medium_walks_device_mapper_and_rejects_mixed_or_virtual_backing(tmp_path):
    flags = storage_helpers()["block_flags"]
    sysfs(tmp_path, "devices/pci0/nvme0n1", rotational=0)
    ssd_part = sysfs(tmp_path, "devices/pci0/nvme0n1/nvme0n1p3", partition=True)
    sysfs(tmp_path, "devices/pci0/sda", rotational=1)
    hdd_part = sysfs(tmp_path, "devices/pci0/sda/sda1", partition=True)
    crypt = sysfs(tmp_path, "devices/virtual/block/dm-0", rotational=1)  # dm's own flag is ignored
    (crypt / "slaves").mkdir()
    (crypt / "slaves" / "nvme0n1p3").symlink_to(ssd_part)
    assert flags(str(crypt)) == {"0"}
    (crypt / "slaves" / "sda1").symlink_to(hdd_part)
    assert flags(str(crypt)) == {"0", "1"}  # spans an SSD and an HDD: no single medium
    loop = sysfs(tmp_path, "devices/virtual/block/loop0", rotational=1)
    assert flags(str(loop)) == {None}
    assert flags(str(sysfs(tmp_path, "devices/pci0/nvme1n1"))) == {None}  # unreadable flag


MOUNTINFO = "\n".join([
    "22 1 259:2 / / rw,relatime - ext4 /dev/nvme0n1p2 rw",
    "30 22 0:31 /@home /home rw,relatime - btrfs /dev/nvme0n1p3 rw,subvol=/@home",
    "31 22 0:32 / /mnt/my\\040disk rw - btrfs /dev/sdb1 rw",
    "32 22 0:33 / /net rw - nfs4 server:/export rw",
    "33 22 0:34 / /overlay rw - overlay overlay rw",
    "34 30 0:35 / /home/alice/tmp rw - tmpfs tmpfs rw",
    "35 22 0:36 /@data /home rw - btrfs /dev/sdc1 rw",  # mounted over the earlier /home
])


@pytest.mark.parametrize("path,source", [
    ("/home/alice", "/dev/sdc1"), ("/mnt/my disk/alice", "/dev/sdb1"), ("/", "/dev/nvme0n1p2"),
    ("/homework", "/dev/nvme0n1p2"), ("/net/alice", None), ("/overlay/x", None),
    ("/home/alice/tmp/x", None),
])
def test_anonymous_device_numbers_resolve_through_the_innermost_mount(path, source):
    assert storage_helpers()["mount_source"](path, MOUNTINFO) == source


@pytest.mark.parametrize("df,plist,expected", [
    ("/dev/disk3s5 3896808080 2795733784 1101074296 72% /System/Volumes/Data", {"SolidState": True}, "ssd"),
    ("/dev/disk4s1 1953514552 3215760 1950298792 1% /Volumes/Backup", {"SolidState": False}, "hdd"),
    ("/dev/disk3s5 3896808080 2795733784 1101074296 72% /System/Volumes/Data", {}, None),
    ("/dev/disk3s5 3896808080 2795733784 1101074296 72% /System/Volumes/Data", {"SolidState": 1}, None),
    ("//alice@server/home 976490576 3906 976486670 1% /Users/alice", {"SolidState": True}, None),
    ("map auto_home 0 0 0 100% /System/Volumes/Data/home", {"SolidState": True}, None),
])
def test_macos_medium_is_the_flag_of_the_home_volume_device(df, plist, expected):
    import plistlib
    helpers = storage_helpers()
    calls = []

    def run(arguments, **kwargs):
        calls.append(arguments[0])
        if arguments[0] == "/bin/df":
            return subprocess.CompletedProcess(arguments, 0, "Filesystem 512-blocks Used Available Capacity "
                                               "Mounted on\n" + df + "\n", "")
        assert arguments[-1] == df.split()[0]  # diskutil reads that device, never the home path
        return subprocess.CompletedProcess(arguments, 0, plistlib.dumps(plist), b"")

    helpers["subprocess"] = type("Fake", (), {"run": staticmethod(run), "DEVNULL": subprocess.DEVNULL})
    assert helpers["macos_medium"]("/Users/alice") == expected
    assert calls[0] == "/bin/df"


SYSTEM_GUID = "\\\\?\\Volume{11111111-1111-1111-1111-111111111111}\\"
DATA_GUID = "\\\\?\\Volume{22222222-2222-2222-2222-222222222222}\\"


class FakeKernel32:
    """Volume layout: C:\\ is the system SSD; an HDD is mounted at the folder C:\\Data\\."""

    def __init__(self, mounts, volumes, drive_types):
        self.mounts, self.volumes, self.drive_types = mounts, volumes, drive_types

    def GetVolumePathNameW(self, path, buffer, size):
        windows_path = path.rsplit("/", 1)[-1]  # abspath prefixes the cwd off Windows
        mount = next((m for prefix, m in self.mounts if prefix in windows_path), None)
        if mount is None:
            return 0
        buffer.value = mount
        return 1

    def GetVolumeNameForVolumeMountPointW(self, mount, buffer, size):
        if mount not in self.volumes:
            return 0
        buffer.value = self.volumes[mount]
        return 1

    def GetDriveTypeW(self, root):
        return self.drive_types.get(root, 0)


LAYOUT = dict(
    mounts=[("Data", "C:\\Data\\"), ("Users", "C:\\"), ("server", "\\\\server\\share\\")],
    volumes={"C:\\": SYSTEM_GUID, "C:\\Data\\": DATA_GUID},
    drive_types={SYSTEM_GUID: 3, DATA_GUID: 3},
)


@pytest.mark.parametrize("home,layout_changes,device", [
    ("C:\\Users\\alice", {}, "\\\\.\\Volume{11111111-1111-1111-1111-111111111111}"),
    # The home lives on the folder-mounted HDD: its own volume, not drive C:.
    ("C:\\Data\\alice", {}, "\\\\.\\Volume{22222222-2222-2222-2222-222222222222}"),
    ("\\\\server\\share\\alice", {}, None),  # network home has no local volume
    ("C:\\Data\\alice", {"drive_types": {DATA_GUID: 4}}, None),  # remote drive type
    ("C:\\Data\\alice", {"volumes": {"C:\\": SYSTEM_GUID, "C:\\Data\\": "C:\\Data\\"}}, None),
    ("Z:\\alice", {}, None),  # volume path cannot be resolved
])
def test_windows_medium_queries_the_volume_that_holds_the_home(home, layout_changes, device):
    resolve = storage_helpers()["windows_volume_device"]
    assert resolve(home, FakeKernel32(**{**LAYOUT, **layout_changes})) == device


def test_real_probes_report_this_machine_without_paths():
    """Runs both isolated children for real on whichever OS executes the suite."""
    modules = fallback_inventory(_run, 30)
    assert [entry["type"] for entry in modules] == ["OS", "Kernel", "CPU", "Memory"]
    report = normalize(modules, version="unknown", failure="command_unavailable", source="platform")
    enrich_storage(report, run=_run, timeout=30)
    finish(report)
    assert report["system"]["os"]["value"] == THIS_OS
    assert report["system"]["architecture"]["value"] in ("x86_64", "aarch64")
    assert report["cpu"]["logical_cores"]["value"] >= 1
    assert report["memory"]["environment_total_bytes"]["value"] > 0
    volume = report["storage"]["volumes"][0]
    assert 0 <= volume["available_bytes"]["value"] <= volume["total_bytes"]["value"]
    if report["system"]["execution_context"]["value"] in ("wsl", "vm", "container"):
        assert volume["medium"]["reason"] == "virtualization_boundary"  # e.g. WSL2's virtual disk
    else:
        assert volume["medium"]["value"] in ("ssd", "hdd") or volume["medium"]["reason"] == "not_measured"
    assert str(Path.home()) not in json.dumps(report)
    assert report["gpu_inventory"]["status"] == "unknown"


@pytest.mark.parametrize("value", [
    {"reason": "command_unavailable"}, {"reason": "not_collected"}, "private-sentinel", "[]",
    {"modules": "private-sentinel"}, {"modules": [], "extra": 1}, {},
])
def test_unusable_fallback_is_no_inventory(value):
    assert fallback_inventory(answer(value), 1) is None


def test_fallback_process_failure_is_no_inventory():
    def run(*args, **kwargs):
        raise FileNotFoundError("/private-sentinel")
    assert fallback_inventory(run, 1) is None


def fake_machine(monkeypatch, *, fastfetch):
    """Route every child the collector starts; fastfetch is a callable or exception."""
    modules = [entry for entry in json.loads((FIXTURES / "linux-x86-nvidia.json").read_text())
               if entry["type"] in ("OS", "Kernel", "CPU", "Memory")]
    calls = []

    def run(executable, arguments, timeout, *, config=None):
        if executable == "fastfetch":
            calls.append("fastfetch")
            if isinstance(fastfetch, BaseException):
                raise fastfetch
            return fastfetch(arguments)
        if executable == sys.executable and PLATFORM_SCRIPT in arguments:
            calls.append("platform")
            return answer({"modules": modules})()
        if executable == sys.executable and STORAGE_SCRIPT in arguments:
            calls.append("storage")
            return answer(dict(platform="linux", user_data=capacity(), system=None))()
        raise FileNotFoundError("/private-sentinel")

    monkeypatch.setattr(collector, "_run", run)
    monkeypatch.setattr(collector, "context_signals", lambda: ())
    return calls


@pytest.mark.parametrize("failure,code", [
    (FileNotFoundError("/private-sentinel"), "command_unavailable"),
    (PermissionError("/private-sentinel"), "permission_denied"),
    (subprocess.TimeoutExpired("/private-sentinel", 1), "timeout"),
])
def test_missing_fastfetch_still_yields_a_cpu_usable_report(monkeypatch, failure, code):
    calls = fake_machine(monkeypatch, fastfetch=failure)
    report = valid(collector.collect())
    assert "platform" in calls
    assert (report["system"]["os"]["value"], report["system"]["architecture"]["value"]) == ("linux", "x86_64")
    assert report["cpu"]["model"]["value"] == "AMD Ryzen 9 7950X"
    assert report["cpu"]["logical_cores"]["value"] == 32
    assert report["memory"]["environment_total_bytes"]["value"] == 68719476736
    volume = report["storage"]["volumes"][0]
    assert volume["available_bytes"]["value"] == 120 * GIB
    # A GPU list needs Fastfetch; it stays unknown for the reason Fastfetch failed.
    assert report["gpu_inventory"] == {"status": "unknown", "evidence_ids": ["platform-gpu"], "devices": []}
    assert volume["medium"]["value"] == "ssd"
    codes = {(error["code"], tuple(error["field_paths"])) for error in report["errors"]}
    assert (code, ("/gpu_inventory",)) in codes
    assert "version_not_checked" not in {error["code"] for error in report["errors"]}
    assert "private-sentinel" not in json.dumps(report)


def test_inventory_only_never_starts_the_fallback(monkeypatch):
    calls = fake_machine(monkeypatch, fastfetch=FileNotFoundError("/private-sentinel"))
    report = valid(collector.collect(inventory_only=True))
    assert set(calls) == {"fastfetch"}
    assert report["cpu"]["model"]["value"] is None
    assert all(item["id"].startswith("fastfetch-") for item in report["evidence"])


def test_working_fastfetch_never_starts_the_fallback(monkeypatch):
    payload = (FIXTURES / "linux-x86-nvidia.json").read_text()
    calls = fake_machine(monkeypatch, fastfetch=lambda arguments: subprocess.CompletedProcess(
        [], 0, "2.61.0" if arguments == ["--version-raw"] else payload, ""))
    report = valid(collector.collect())
    assert "platform" not in calls and "storage" in calls
    volume = report["storage"]["volumes"][0]
    assert (volume["medium"]["value"], volume["total_bytes"]["value"]) == ("ssd", 500 * GIB)
    assert report["gpu_inventory"]["devices"][0]["vendor"]["value"] == "nvidia"


def test_previous_contract_version_stays_valid_and_storage_shape_is_closed():
    examples = sorted((ROOT / "contracts/examples/hardware").glob("*.json"))
    versions = set()
    for path in examples:
        report = json.loads(path.read_text())
        VALIDATOR.validate(report)
        versions.add(report["schema_version"])
    assert versions == {"0.1.0", "0.2.0"}

    def rejected(change):
        report = probe(inventory(), dict(platform="linux", user_data=capacity(),
                                         system=capacity(64 * GIB, 8 * GIB)))
        change(report["storage"])
        return not VALIDATOR.is_valid(report)

    assert rejected(lambda storage: storage["volumes"][0]["medium"].update(value="nvme"))
    assert rejected(lambda storage: storage["volumes"][0].update(path="/home/private-sentinel"))
    assert rejected(lambda storage: storage["volumes"][0].update(role="model_cache"))
    assert rejected(lambda storage: storage["volumes"].append(dict(storage["volumes"][1], id="extra")))
    assert rejected(lambda storage: storage["volumes"][0]["total_bytes"].update(value=-1))
    assert rejected(lambda storage: storage.update(filesystem="apfs"))


def fallback_helpers():
    namespace = {"__name__": "fallback_helpers"}
    exec(PLATFORM_SCRIPT, namespace)  # defines helpers only; the probe runs under __main__
    return namespace


@pytest.mark.parametrize("raw,expected", [
    # Labels as /proc/cpuinfo, sysctl and the Windows registry print them.
    ("AMD Ryzen 7 8745HS w/ Radeon 780M Graphics", "AMD Ryzen 7 8745HS"),
    ("AMD Ryzen 5 5600G with Radeon Graphics", "AMD Ryzen 5 5600G"),
    ("AMD Ryzen 9 7950X 16-Core Processor", "AMD Ryzen 9 7950X"),
    ("AMD EPYC 9354P 32-Core Processor               ", "AMD EPYC 9354P"),
    ("Intel(R) Core(TM) i7-8700 CPU @ 3.20GHz", "Intel Core i7-8700"),
    ("Intel(R) Core(TM) Ultra 7 155H", "Intel Core Ultra 7 155H"),
    ("Apple M5 Max\n", "Apple M5 Max"),
    ("   ", None), ("-", None), (None, None),
])
def test_fallback_cpu_label_matches_the_inventory_style(raw, expected):
    assert fallback_helpers()["brand"](raw) == expected


@pytest.mark.parametrize("returncode,stdout,expected", [
    (0, "Architecture: aarch64\nVendor ID: ARM\nModel name: Cortex-X925\nModel: 1\n"
        "Vendor ID: ARM\nModel name: Cortex-A725\nModel name: Cortex-X925\n", "Cortex-X925 + Cortex-A725"),
    (0, "Architecture: aarch64\nModel name: -\n", None),
    (0, "Architecture: aarch64\n", None),
    (1, "Model name: Cortex-X925\n", None),
])
def test_arm_model_comes_from_lscpu_clusters(returncode, stdout, expected):
    helpers = fallback_helpers()
    calls = []

    def run(arguments, **kwargs):
        calls.append((arguments, kwargs["env"]["LC_ALL"]))
        return subprocess.CompletedProcess(arguments, returncode, stdout, "")

    helpers["subprocess"] = type("Fake", (), {"run": staticmethod(run), "DEVNULL": subprocess.DEVNULL})
    assert helpers["lscpu_models"]() == expected
    assert calls == [(["lscpu"], "C")]


def test_cleaned_fallback_labels_pass_the_report_text_rules():
    helpers = fallback_helpers()
    for raw in ("AMD Ryzen 7 8745HS w/ Radeon 780M Graphics", "Intel(R) Core(TM) i7-8700 CPU @ 3.20GHz",
                "Cortex-X925 + Cortex-A725"):
        modules = [{"type": "CPU", "result": {"cpu": helpers["brand"](raw), "cores": {"physical": 8, "logical": 16}}}]
        model = normalize(modules, version="unknown", failure="command_unavailable", source="platform")["cpu"]["model"]
        assert model["status"] == "observed", raw
