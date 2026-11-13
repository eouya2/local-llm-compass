"""The vendored HW-01 copy must equal the repository contract it was taken from."""
import json
from pathlib import Path

import pytest

from contract import ROOT
from hardware import validate_hardware

REPO = Path(ROOT).parent
SOURCES = {
    "schema.json": "contracts/hardware-capability.schema.json",
    "semantics.py": "tools/check_hardware_semantics.py",
    "examples/apple-m5-max.json": "contracts/examples/hardware/apple-m5-max.json",
    "examples/dgx-spark.json": "contracts/examples/hardware/dgx-spark.json",
    "examples/wsl-x86-64-amd-igpu.json": "contracts/examples/hardware/wsl-x86-64-amd-igpu.json",
}
OBSERVATION = REPO / "contracts/examples/hardware/apple-m5-max-v0.2.0.json"
needs_repository = pytest.mark.skipif(not (REPO / "contracts").is_dir(),
                                      reason="contracts/ is outside the backend-only build context")


@needs_repository
@pytest.mark.parametrize("vendored,source", SOURCES.items())
def test_vendored_contract_matches_the_repository(vendored, source):
    # The vendored copy is checked out byte-exact (-text); the source is ordinary text, so a
    # Windows checkout with core.autocrlf=true turns its LF into CRLF. Compare Git's LF form.
    original = (REPO / source).read_bytes().replace(b"\r\n", b"\n")
    assert (Path(ROOT) / "vendor/hw01" / vendored).read_bytes() == original


@needs_repository
def test_real_v0_2_0_observation_is_accepted_and_v0_1_0_stays_valid():
    report = json.loads(OBSERVATION.read_text(encoding="utf-8"))
    assert (report["schema_version"], report["report_kind"]) == ("0.2.0", "observation")
    assert validate_hardware(report) == []
    legacy = json.loads((Path(ROOT) / "vendor/hw01/examples/apple-m5-max.json").read_text(encoding="utf-8"))
    assert legacy["schema_version"] == "0.1.0"
    assert validate_hardware(legacy, allow_example=True) == []
