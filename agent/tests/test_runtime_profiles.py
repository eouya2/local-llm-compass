"""D4 runtime table: schema, runner pin parity, cited evidence and exact platform selection."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from compass_agent.planning_validation import StrictValidator, load_json, validate
from compass_agent.runner_contract import SOURCE_REVISION, request_schema, validate_request

ROOT = Path(__file__).resolve().parents[2]
TABLE = ROOT / "contracts/runtime-profiles.json"
SCHEMA = ROOT / "contracts/runtime-profiles.schema.json"


def table():
    return load_json(TABLE)


def schema_errors(document):
    schema = load_json(SCHEMA)
    Draft202012Validator.check_schema(schema)
    return list(StrictValidator(schema, format_checker=FormatChecker()).iter_errors(document))


def hw01_enum(definition):
    hardware = load_json(ROOT / "contracts/hardware-capability.schema.json")
    return set(hardware["$defs"][definition]["allOf"][1]["properties"]["value"]["enum"])


def select(profiles, report):
    """Reference selection: exact HW-01 values; no wildcard, nearest-match or default profile."""
    key = {"os": report["system"]["os"]["value"],
           "architecture": report["system"]["architecture"]["value"]}
    matches = [profile for profile in profiles if profile["platform"] == key]
    return matches[0] if matches else None


def plan_change(profile):
    """Reference projection of one profile into a backend PlanChange item."""
    return {"kind": profile["runtime"]["kind"], "name": profile["runtime"]["name"],
            "version": profile["runtime"]["version"],
            "download_bytes": profile["artifact"]["download_bytes"],
            "privilege": profile["privilege"], "description": profile["description"]}


def resolve(document, pointer):
    node = document
    for part in pointer.split("/")[1:]:
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def objects(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from objects(value)
    elif isinstance(node, list):
        for value in node:
            yield from objects(value)


def test_table_is_schema_valid_with_format_checking():
    checker = FormatChecker()
    assert {"uri", "date-time", "json-pointer"} <= checker.checkers.keys()
    assert not checker.conforms("not a uri", "uri")
    assert not checker.conforms("hosts/x", "json-pointer")
    assert schema_errors(table()) == []


@pytest.mark.parametrize("path, value", [
    (("artifact", "source"),
     "http://github.com/ggml-org/llama.cpp/releases/download/b12110/x.tar.gz"),
    (("artifact", "source"), "https://example.com/llama-b12110-bin-macos-arm64.tar.gz"),
    (("artifact", "checksum"), "sha256:" + "A" * 64),
    (("artifact", "download_bytes"), 1.0),
    (("artifact", "installed_bytes"), 0),
    (("platform", "os"), "windows"),
    (("platform", "os"), None),
    (("platform", "architecture"), "any"),
    (("runtime", "backend"), "metal"),
    (("privilege",), "administrator"),
    (("entrypoint",), "/llama-b12110/llama-completion"),
    (("entrypoint",), "llama-b12110/../llama-completion"),
    (("description",), " "),
    (("license", "url"), "not a uri"),
    (("verified", 0, "pointer"), "hosts/dgx_spark_linux_aarch64"),
    (("verified", 0, "recorded_at"), "2026-11-13T03:31:22"),
    (("verified", 0, "evidence"), "/tmp/evidence.json"),
    (("unexpected",), True),
])
def test_schema_rejects_invalid_profiles(path, value):
    document = deepcopy(table())
    node = document["profiles"][2]
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value
    assert schema_errors(document)


def test_ids_and_platforms_are_unique_hw01_values():
    profiles = table()["profiles"]
    assert len({profile["id"] for profile in profiles}) == len(profiles)
    platforms = [(p["platform"]["os"], p["platform"]["architecture"]) for p in profiles]
    assert len(set(platforms)) == len(platforms)
    assert {os_name for os_name, _ in platforms} <= hw01_enum("osFact")
    assert {arch for _, arch in platforms} <= hw01_enum("archFact")
    contexts = {item["execution_context"] for p in profiles for item in p["verified"]}
    assert contexts <= hw01_enum("contextFact")


def test_profiles_and_runner_pins_agree():
    runtime_rules = request_schema()["properties"]["runtime_artifact"]["allOf"][1]["properties"]
    examples = {}
    for path in sorted((ROOT / "agent/examples").glob("cpu-smoke-*.json")):
        request = load_json(path)
        validate_request(request)
        runtime = request["runtime_artifact"]
        assert (runtime["os"], runtime["architecture"]) not in examples
        examples[(runtime["os"], runtime["architecture"])] = path, request
    profiles = {(p["platform"]["os"], p["platform"]["architecture"]): p
                for p in table()["profiles"]}
    assert profiles.keys() == examples.keys()
    for key, profile in profiles.items():
        path, request = examples[key]
        runtime = request["runtime_artifact"]
        assert profile["runtime"]["kind"] == runtime["kind"] == runtime_rules["kind"]["const"]
        assert profile["runtime"]["name"] == runtime["name"] == runtime_rules["name"]["const"]
        assert profile["runtime"]["version"] == runtime["version"] == runtime_rules["version"]["const"]
        assert profile["runtime"]["source_revision"] == SOURCE_REVISION
        assert request["build"]["source_revision"] == SOURCE_REVISION
        for field in ("source", "checksum", "download_bytes", "installed_bytes"):
            assert profile["artifact"][field] == runtime[field], (key, field)
        assert runtime["format"] == "archive"
        assert profile["entrypoint"] == request["runtime_environment"]["entrypoint"]
        assert request["runtime_environment"]["prebuilt"] is True
        assert profile["license"]["spdx_id"] == runtime["license"]
        assert profile["license"]["url"].endswith("/blob/" + runtime["version"] + "/LICENSE")
        cited = {item["request"] for item in profile["verified"]}
        assert cited <= {path.relative_to(ROOT).as_posix()}


def test_verified_entries_cite_matching_repository_evidence():
    for profile in table()["profiles"]:
        platform = profile["platform"]
        for item in profile["verified"]:
            request = load_json(ROOT / item["request"])
            assert request["runtime_artifact"]["checksum"] == profile["artifact"]["checksum"]
            document = load_json(ROOT / item["evidence"])
            assert document["recorded_at"] == item["recorded_at"]
            record = resolve(document, item["pointer"])
            nodes = list(objects(record))
            values = {json.dumps(value) for node in nodes for value in node.values()}
            assert json.dumps(item["request"]) in values
            assert json.dumps(profile["artifact"]["checksum"]) in values
            assert any(node.get("os") == platform["os"]
                       and node.get("architecture") == platform["architecture"] for node in nodes)
            assert any(node.get("state") == "succeeded" and node.get("returncode") == 0
                       for node in nodes)
            contexts = {node["execution_context"] for node in nodes if "execution_context" in node}
            if item["execution_context"] is None:
                assert contexts == set()
            else:
                assert contexts == {item["execution_context"]}


def test_each_profile_projects_to_a_backend_plan_change():
    for profile in table()["profiles"]:
        change = plan_change(profile)
        validate(change, "backend", "PlanChange")
        assert profile["runtime"]["name"] in change["description"]
        assert profile["runtime"]["version"] in change["description"]


@pytest.mark.parametrize("report, expected", [
    ("apple-m5-max", "llama-cpp-b12110-cpu-macos-aarch64"),
    ("wsl-x86-64-amd-igpu", "llama-cpp-b12110-cpu-linux-x86-64"),
    ("dgx-spark", None),
])
def test_hw01_examples_select_exact_profile_or_none(report, expected):
    document = load_json(ROOT / "contracts/examples/hardware" / (report + ".json"))
    profile = select(table()["profiles"], document)
    assert (profile and profile["id"]) == expected


@pytest.mark.parametrize("os_name, architecture", [
    (None, "aarch64"), ("linux", None), (None, None), ("windows", "x86_64"),
    ("other", "aarch64"), ("macos", "x86_64"), ("linux", "x86"), ("linux", "armv7l"),
    ("linux", "other"), ("Linux", "x86_64"), ("linux", "arm64"),
])
def test_unknown_or_unlisted_platform_has_no_profile(os_name, architecture):
    document = load_json(ROOT / "contracts/examples/hardware/apple-m5-max.json")
    document["system"]["os"]["value"] = os_name
    document["system"]["architecture"]["value"] = architecture
    assert select(table()["profiles"], document) is None
