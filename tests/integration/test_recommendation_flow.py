"""Real reports through the compose stack reach the REC-08 selector and get machine-specific models.

The api image must carry the selector, the REC-06 catalog, the demo model seed and the
mounted REC08_CPU_INPUTS file (config/rec08-cpu-inputs.demo.json). Reports are the
committed HW-02 evidence with a fresh report_id/created_at; only the runner path is
exercised directly (the agent itself is covered by agent tests).
"""
import copy
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "docs/evidence/hw02"
INPUTS = json.loads((ROOT / "config/rec08-cpu-inputs.demo.json").read_text(encoding="utf-8"))
DEMO_MODELS = {m["model_id"] for m in json.loads(
    (ROOT / "backend/examples/demo-models.json").read_text(encoding="utf-8"))}


def key():
    return uuid.uuid4().hex


def post(client, path, body, token=None):
    headers = {"Idempotency-Key": key()}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    return client.post("/api/v1" + path, json=body, headers=headers)


def fresh(report):
    value = copy.deepcopy(report)
    value["report_id"] = "hw-" + uuid.uuid4().hex
    value["created_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return value


def recommend(client, report):
    host = post(client, "/hosts", {"name": "rec-flow"})
    assert host.status_code == 201, host.text
    host_id = host.json()["host_id"]
    runner = post(client, f"/hosts/{host_id}/runners", {"kind": "agent", "name": "rec-flow-agent"})
    assert runner.status_code == 201, runner.text
    runner_id, secret = runner.json()["runner"]["runner_id"], runner.json()["enrollment_secret"]
    enrolled = post(client, f"/runners/{runner_id}/enrollment", {"enrollment_secret": secret})
    assert enrolled.status_code == 200, enrolled.text
    token = enrolled.json()["access_token"]
    diagnostic = post(client, f"/hosts/{host_id}/diagnostics", {})
    assert diagnostic.status_code == 202, diagnostic.text
    diagnostic_id = diagnostic.json()["diagnostic_id"]
    started = post(client, f"/hosts/{host_id}/diagnostics/{diagnostic_id}/events",
                   {"status": "running", "error_code": None}, token)
    assert started.status_code == 200, started.text
    uploaded = post(client, f"/hosts/{host_id}/capabilities?response=receipt",
                    {"diagnostic_id": diagnostic_id, "report": report}, token)
    assert uploaded.status_code == 201, uploaded.text
    result = post(client, "/recommendations", {
        "host_id": host_id, "report_id": report["report_id"], "workload": "inference",
        "priority": "quality", "min_context_tokens": 2048})
    assert result.status_code == 201, result.text
    return result.json()


def available_bytes(report):
    pool_ids = set(report["cpu"]["memory_pool_ids"])
    pool, = [p for p in report["memory"]["pools"] if p["id"] in pool_ids]
    return pool["available_bytes"]["value"]


@pytest.fixture(scope="module")
def picks(client):
    values = {}
    for name in ("m5-max-enriched-report.json", "remote/wsl-enriched-report.json"):
        report = fresh(json.loads((EVIDENCE / name).read_text(encoding="utf-8")))
        values[name] = (report, recommend(client, report))
    return values


@pytest.mark.parametrize("name", ["m5-max-enriched-report.json", "remote/wsl-enriched-report.json"])
def test_real_report_gets_a_demo_model_within_its_memory(picks, name):
    report, result = picks[name]
    assert result["status"] == "ready", result
    top = result["candidates"][0]
    assert top["configuration"]["model_id"] in DEMO_MODELS
    assert top["configuration"]["context_length"] >= 2048
    assert top["execution_validation"] == "NOT_TESTED"
    assert top["estimated_memory_bytes"] <= available_bytes(report) - INPUTS["reserved_bytes"]


def test_machines_with_different_memory_get_different_models(picks):
    chosen = {name: result["candidates"][0]["configuration"]["model_id"]
              for name, (_, result) in picks.items()}
    assert len(set(chosen.values())) == 2, chosen
