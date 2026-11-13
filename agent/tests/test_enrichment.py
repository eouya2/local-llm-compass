"""End-to-end report semantics across inventory and optional probe stages."""
import importlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from compass_agent.memory_probe import MEMORY_SCRIPT
from compass_agent.runtime_probe import _METADATA_SCRIPT

collector = importlib.import_module("compass_agent.collect")
ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("enrichment_semantics", ROOT / "tools/check_hardware_semantics.py")
SEMANTICS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SEMANTICS)


def test_combined_report_preserves_scope_unknown_and_observation_order(monkeypatch):
    inventory = (Path(__file__).with_name("fixtures") / "linux-intel-gpu.json").read_text()
    stamps = iter(["2026-01-01T00:00:00Z", "2026-01-01T00:00:02Z"])
    monkeypatch.setattr(collector, "now", lambda: next(stamps))
    monkeypatch.setattr("compass_agent.probe.now", lambda: "2026-01-01T00:00:01Z")
    monkeypatch.setattr(collector, "context_signals", lambda: ())

    def run(executable, arguments, timeout, *, config=None):
        if executable == "fastfetch":
            text = "2.61.0" if arguments == ["--version-raw"] else inventory
        elif executable == sys.executable and MEMORY_SCRIPT in arguments:
            text = json.dumps(dict(platform="linux", version="7.2.2", scope_safe=True,
                                   total=16 * 1024**3, available=4 * 1024**3,
                                   source="kernel_memavailable"))
        elif executable == sys.executable and _METADATA_SCRIPT in arguments:
            text = json.dumps({name: {"installed": False} for name in json.loads(arguments[-1])})
        else:
            raise FileNotFoundError("/private/missing")
        return subprocess.CompletedProcess([], 0, text, "")

    monkeypatch.setattr(collector, "_run", run)
    report = collector.collect()
    schema = json.loads((ROOT / "contracts/hardware-capability.schema.json").read_text())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(report)
    assert SEMANTICS.validate_report_semantics(report) == []
    assert report["memory"]["environment_available_bytes"]["value"] == 4 * 1024**3
    assert report["system"]["physical_host_os"]["status"] == "unknown"
    assert report["gpu_inventory"]["status"] == "partial"
    assert report["gpu_inventory"]["devices"][0]["memory_pool_ids"] == []
    assert report["runtimes"]
    for runtime in report["runtimes"]:
        for execution in runtime["execution"].values():
            assert execution["status"] == "NOT_TESTED"
            assert execution["evidence_id"] is None
    assert "/private" not in json.dumps(report)
