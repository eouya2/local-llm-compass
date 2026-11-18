"""Manual hardware snapshots: user-reported, immutable, never executable.

A snapshot only feeds a recommendation PREVIEW. Its values become `reported` HW-01 facts
(never `observed`); null stays unknown. Plans and jobs need a host-bound observation, so a
snapshot recommendation (host_id/report_id NULL) cannot reach them.
"""
import json
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from starlette.exceptions import HTTPException

import catalog as c
import models as m

router = APIRouter(prefix="/api/v1", include_in_schema=False)
PREVIEW_KIND = "user_report"
EVIDENCE = "manual-input"
POOL = "manual-ram"
# Without these REC-08 has no platform or memory budget; they are asked for, never guessed.
REQUIRED = ("os", "architecture", "ram_total_bytes")
NOTICE = ("수동 입력(사용자 보고) 사양으로 계산한 미리보기입니다. 실제 진단 결과가 아니므로 설치 계획·동의·실행을 "
          "만들 수 없습니다. 실행하려면 에이전트를 연결하고 하드웨어 진단을 마친 뒤 다시 추천을 받으세요.")
MEMORY_NOTICE = "가용 메모리는 입력한 총 RAM으로 가정했습니다. 실제 가용 메모리는 더 적을 수 있어 진단 후 결과가 달라질 수 있습니다."
GPU_NOTICE = ("GPU 메모리(VRAM)는 수동 입력 항목이 아니어서 입력한 GPU는 미리보기에서 평가하지 않았습니다. "
              "GPU 후보는 진단으로 장치와 메모리를 확인해야 계산됩니다.")
WINDOWS_NOTICE = "Windows에서는 WSL(Linux) 안에서 실행합니다. WSL 기준으로 보려면 운영체제를 Linux로 입력하세요."


async def request_body(request: Request, actor: c.Actor):
    if actor.role != "user":
        raise HTTPException(403, "Caller role is not allowed")
    return await c.body(request, m.SnapshotCreate)


Payload = Annotated[dict, Depends(request_body)]


def view(identifier, owner_id, manual):
    return m.Snapshot.model_validate({"snapshot_id": identifier, "owner_id": owner_id, "manual": manual,
                                      "executable": False}).model_dump()


def owned(connection, snapshot_id, actor):
    """The caller's snapshot, else 404 (another owner's snapshot is never disclosed)."""
    row = c.execute(connection, "SELECT manual,created_at FROM hardware_snapshots WHERE id=:id AND owner_id=:owner",
                    id=snapshot_id, owner=actor.user_id).mappings().first()
    if row is None:
        raise HTTPException(404, "Hardware snapshot not found")
    return row


@router.post("/hardware-snapshots")
def create(request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor) as connection:
        def insert():
            identifier = "snap_" + uuid4().hex
            c.execute(connection, """INSERT INTO hardware_snapshots(id,owner_id,manual)
                VALUES (:id,:owner,CAST(:manual AS jsonb))""",
                id=identifier, owner=actor.user_id, manual=json.dumps(value["manual"]))
            return view(identifier, actor.user_id, value["manual"])

        return c.replayable(connection, request, actor, value, 201, insert)


@router.get("/hardware-snapshots/{snapshot_id}")
def get(snapshot_id: m.ID, actor: c.Actor):
    with c.transaction(actor) as connection:
        return view(snapshot_id, actor.user_id, owned(connection, snapshot_id, actor)["manual"])


def fact(value):
    if value is None:
        return {"value": None, "status": "unknown", "evidence_id": None, "confidence": "unknown",
                "reason": "not_collected"}
    return {"value": value, "status": "reported", "evidence_id": EVIDENCE, "confidence": "low", "reason": None}


def preview_report(snapshot_id, row):
    """HW-01-shaped view of one snapshot for the REC-08 path; every value is `reported`."""
    manual = row["manual"]
    # Every macOS aarch64 Mac has an Apple Silicon GPU sharing unified memory with the CPU.
    apple = (manual["os"], manual["architecture"]) == ("macos", "aarch64")
    pool = {"id": POOL, "kind": "shared_system" if apple else "system_ram", "scope": "execution_environment",
            "total_bytes": fact(manual["ram_total_bytes"]),
            # No available-memory input: the preview budgets against the reported total (MEMORY_NOTICE).
            "available_bytes": fact(manual["ram_total_bytes"]), "evidence_ids": [EVIDENCE]}
    devices = [{"id": "manual-gpu", "model": fact(manual["gpu_name"]), "vendor": fact("apple"),
                "device_kind": fact(None), "architecture": fact(None), "driver_version": fact(None),
                "memory_pool_ids": [POOL], "addressable_memory_limit_bytes": fact(None)}] if apple else []
    return {"report_id": snapshot_id, "report_kind": PREVIEW_KIND, "created_at": row["created_at"].isoformat(),
            "manual": manual,
            "system": {"os": fact(manual["os"]), "architecture": fact(manual["architecture"]),
                       "execution_context": fact(None)},
            "cpu": {"model": fact(None), "memory_pool_ids": [POOL]},
            "memory": {"pools": [pool]},
            "gpu_inventory": {"status": "partial" if devices else "unknown", "evidence_ids": [EVIDENCE],
                              "devices": devices}}


def is_preview(report):
    return isinstance(report, dict) and report.get("report_kind") == PREVIEW_KIND


def missing_fields(report):
    return [field for field in REQUIRED if report["manual"][field] is None] if is_preview(report) else []


def engine_view(report):
    """Runtime selection and REC-08 read `observed` facts only. For a preview they read the reported
    values as the hypothetical host; the stored preview report keeps `reported`."""
    if not is_preview(report):
        return report

    def project(node):
        if isinstance(node, list):
            return [project(item) for item in node]
        if not isinstance(node, dict):
            return node
        value = {key: project(item) for key, item in node.items()}
        if value.get("status") == "reported":
            value["status"] = "observed"
        return value

    return project(report)


def notices(report):
    manual = report["manual"]
    found = [NOTICE]
    if not missing_fields(report):
        found.append(MEMORY_NOTICE)
    if manual["gpu_name"] is not None and (manual["os"], manual["architecture"]) != ("macos", "aarch64"):
        found.append(GPU_NOTICE)
    if manual["os"] == "windows":
        found.append(WINDOWS_NOTICE)
    return found
