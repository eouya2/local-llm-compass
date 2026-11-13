"""Check HW-01 cross-field invariants using only the Python standard library.

This supplements, and does not replace, JSON Schema Draft 2020-12 validation.
It never detects hardware, installs software, or declares model compatibility.
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "contracts" / "examples" / "hardware"
FACT_KEYS = {"value", "status", "evidence_id", "confidence", "reason"}
SOURCE_KINDS = {
    "observed": "local_probe",
    "reported": "user_report",
    "reference": "vendor_documentation",
    "synthetic": "fixture",
}


def facts(node, path=""):
    if isinstance(node, dict):
        if FACT_KEYS <= node.keys():
            yield path, node
        else:
            for key, value in node.items():
                yield from facts(value, f"{path}/{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from facts(value, f"{path}/{index}")


def _timestamp(value):
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("timestamp must contain date, time and timezone")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return parsed


def referenced_pool_ids(report, device_ids):
    """Return identities, never add CPU RAM and GPU VRAM into a fit budget."""
    devices = {"cpu": report["cpu"]}
    devices.update({item["id"]: item for item in report["gpu_inventory"]["devices"]})
    return {pool for device_id in device_ids for pool in devices[device_id]["memory_pool_ids"]}


def validate_report_semantics(report):
    errors = []

    def fail(message):
        errors.append(message)

    def index(items, name):
        result = {}
        for item in items:
            key = item["id"]
            if key in result:
                fail(f"duplicate {name} id: {key}")
            result[key] = item
        return result

    try:
        created_at = _timestamp(report["created_at"])
        evidence = index(report["evidence"], "evidence")
        pools = index(report["memory"]["pools"], "memory pool")
        devices = index(report["gpu_inventory"]["devices"], "GPU")
        runtimes = index(report["runtimes"], "runtime")
        if "cpu" in devices:
            fail("GPU id 'cpu' is reserved")

        for item in evidence.values():
            recorded = _timestamp(item["recorded_at"])
            if recorded > created_at:
                fail(f"evidence {item['id']} was recorded after the report")
            if item["kind"] == "local_probe":
                if item["observed_at"] is None:
                    fail(f"local probe {item['id']} lacks observation time")
                elif _timestamp(item["observed_at"]) > recorded:
                    fail(f"probe {item['id']} observation follows its record")
                if item["scope"] == "reference":
                    fail(f"local probe {item['id']} cannot claim a reference scope")
            elif item["observed_at"] is not None:
                fail(f"non-probe evidence {item['id']} must not claim a live observation")
            if item["kind"] == "vendor_documentation" and not item["reference_url"]:
                fail(f"vendor evidence {item['id']} lacks a source URL")

        for path, item in facts(report):
            state = item["status"]
            if state in {"unknown", "not_applicable"}:
                if item["value"] is not None or not item["reason"]:
                    fail(f"{path}: unknown/not_applicable must be null with a reason")
                if state == "unknown" and item["confidence"] != "unknown":
                    fail(f"{path}: unknown value cannot claim confidence")
            else:
                if state not in SOURCE_KINDS:
                    fail(f"{path}: invalid fact status")
                    continue
                if item["value"] is None or item["reason"] is not None:
                    fail(f"{path}: known value must be non-null without a failure reason")
                source = evidence.get(item["evidence_id"])
                if source is None or source["kind"] != SOURCE_KINDS[state]:
                    fail(f"{path}: fact status and evidence kind disagree")
                if state == "observed" and source is not None:
                    if source["scope"] == "reference":
                        fail(f"{path}: observation requires an actual observation scope")
                    if path.startswith("/system/physical_host_") and source["scope"] != "physical_host":
                        fail(f"{path}: physical host fact requires physical_host evidence")
                    environment_fact = path.startswith("/memory/environment_") or (
                        path.startswith("/runtimes/") and path.rsplit("/", 1)[-1] in {"installed", "version"}
                    ) or (
                        path.startswith("/system/")
                        and path.rsplit("/", 1)[-1] in {"os", "os_version", "kernel_version", "distribution", "architecture", "wsl_version"}
                    )
                    if environment_fact and source["scope"] != "execution_environment":
                        fail(f"{path}: environment fact requires execution_environment evidence")
                if report["report_kind"] == "observation" and state == "synthetic":
                    fail(f"{path}: observation report cannot contain synthetic measurements")
            if item["evidence_id"] is not None and item["evidence_id"] not in evidence:
                fail(f"{path}: dangling evidence reference")

        def check_capacity(total, available, path):
            for field, item in [("total", total), ("available", available)]:
                value = item["value"]
                if value is not None and (type(value) is not int or value < 0):
                    fail(f"{path}/{field}: bytes must be a non-negative integer")
            if type(total["value"]) is int and type(available["value"]) is int:
                if available["value"] > total["value"]:
                    fail(f"{path}: available bytes exceed total bytes")

        memory = report["memory"]
        check_capacity(memory["environment_total_bytes"], memory["environment_available_bytes"], "/memory/environment")
        for pool in pools.values():
            check_capacity(pool["total_bytes"], pool["available_bytes"], f"pool:{pool['id']}")
            if not set(pool["evidence_ids"]) <= evidence.keys():
                fail(f"pool {pool['id']}: dangling topology evidence")
            for field in ["total_bytes", "available_bytes"]:
                item = pool[field]
                source = evidence.get(item["evidence_id"])
                if item["status"] == "observed" and source is not None and pool["scope"] != source["scope"]:
                    fail(f"pool {pool['id']}/{field}: measurement and pool scopes disagree")
        for device_id, device in {"cpu": report["cpu"], **devices}.items():
            if not set(device["memory_pool_ids"]) <= pools.keys():
                fail(f"device {device_id}: dangling memory pool reference")
        for pool_id in report["cpu"]["memory_pool_ids"]:
            if pool_id in pools and pools[pool_id]["kind"] == "dedicated_vram":
                fail("CPU system-memory view must not identify dedicated VRAM as RAM")

        inventory = report["gpu_inventory"]
        if not set(inventory["evidence_ids"]) <= evidence.keys():
            fail("GPU inventory references missing evidence")
        if inventory["status"] == "complete":
            local_sources = [evidence[key] for key in inventory["evidence_ids"] if key in evidence]
            allowed_sources = {"local_probe", "fixture"} if report["report_kind"] == "example" else {"local_probe"}
            if not any(
                item["kind"] in allowed_sources
                and (item["kind"] != "local_probe" or item["scope"] != "reference")
                for item in local_sources
            ):
                fail("complete GPU inventory requires enumeration evidence with an actual observation scope")

        storage = report.get("storage")
        if report["schema_version"] == "0.1.0":
            if storage is not None:
                fail("storage requires schema_version 0.2.0")
        elif storage is None:
            fail("schema_version 0.2.0 requires storage")
        if storage is not None:
            volumes = index(storage["volumes"], "storage volume")
            if not set(storage["evidence_ids"]) <= evidence.keys():
                fail("storage references missing evidence")
            roles = [volume["role"] for volume in volumes.values()]
            if len(roles) != len(set(roles)):
                fail("storage volume roles must be unique")
            for volume in volumes.values():
                check_capacity(volume["total_bytes"], volume["available_bytes"], f"volume:{volume['id']}")
                if not set(volume["evidence_ids"]) <= evidence.keys():
                    fail(f"volume {volume['id']}: dangling evidence")
                for field in ["total_bytes", "available_bytes"]:
                    item = volume[field]
                    source = evidence.get(item["evidence_id"])
                    if item["status"] == "observed" and source is not None and volume["scope"] != source["scope"]:
                        fail(f"volume {volume['id']}/{field}: measurement and volume scopes disagree")

        all_device_ids = {"cpu", *devices.keys()}
        for runtime in runtimes.values():
            if not set(runtime["device_ids"]) <= all_device_ids:
                fail(f"runtime {runtime['id']}: dangling device reference")
            for workload, result in runtime["execution"].items():
                state = result["status"]
                if state == "NOT_TESTED":
                    if result["tested_at"] is not None or result["evidence_ref"] is not None or result["evidence_id"] is not None or not result["reason"]:
                        fail(f"{runtime['id']}/{workload}: NOT_TESTED cannot have run evidence")
                elif state in {"PASSED", "FAILED"}:
                    if not result["evidence_ref"] or not result["configuration_id"]:
                        fail(f"{runtime['id']}/{workload}: execution claim lacks evidence/configuration")
                    source = evidence.get(result["evidence_id"])
                    fixture_source = report["report_kind"] == "example" and source is not None and source["kind"] == "fixture"
                    if source is None:
                        fail(f"{runtime['id']}/{workload}: missing execution evidence record")
                    elif not fixture_source:
                        if source["kind"] != "local_probe" or source["scope"] != "execution_environment":
                            fail(f"{runtime['id']}/{workload}: execution requires a probe in the execution environment")
                        if _timestamp(source["observed_at"]) != _timestamp(result["tested_at"]):
                            fail(f"{runtime['id']}/{workload}: execution time and evidence observation disagree")
                    if _timestamp(result["tested_at"]) > created_at:
                        fail(f"{runtime['id']}/{workload}: execution is in the future")
                    if workload != "device_access" and not result["model_revision"]:
                        fail(f"{runtime['id']}/{workload}: model workload lacks model revision")
                    elif workload != "device_access" and not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", result["model_revision"]):
                        fail(f"{runtime['id']}/{workload}: model revision must be an immutable 40/64-character lowercase hex digest")
                    if state == "PASSED" and runtime["installed"]["value"] is not True:
                        fail(f"{runtime['id']}/{workload}: success requires an installed runtime")
                else:
                    fail(f"{runtime['id']}/{workload}: invalid execution status")

        for entry in report["errors"]:
            for pointer in entry["field_paths"]:
                node = report
                for part in pointer[1:].split("/"):
                    part = part.replace("~1", "/").replace("~0", "~")
                    if isinstance(node, list):
                        if not part.isascii() or not part.isdecimal() or (len(part) > 1 and part[0] == "0"):
                            raise ValueError("invalid JSON Pointer array index")
                        node = node[int(part)]
                    else:
                        node = node[part]
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        fail(f"invalid structure, reference, or timestamp: {exc}")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_args()
    files = args.files or sorted(EXAMPLES.glob("*.json"))
    if not files:
        parser.error("no example reports found")
    failed = False
    for path in files:
        errors = validate_report_semantics(json.loads(path.read_text()))
        for error in errors:
            print(f"FAIL {path.name}: {error}")
        if not errors:
            print(f"PASS semantic checks: {path.name}")
        failed |= bool(errors)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
