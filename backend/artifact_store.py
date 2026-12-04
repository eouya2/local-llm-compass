"""Adapter files: streamed runner uploads under a live lease, verified owner downloads.

Bytes live under ARTIFACT_DIR/<job_id>/<artifact_id> (ids are pattern-checked, never paths from
the body). Uploads are written to a private temp file, hashed while streaming, fsynced and renamed
into place; a row in artifact_uploads records the verified checksum and size.
"""
import hashlib
import os
from pathlib import Path
import re
import shutil
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

import catalog as c
from capabilities import utc
import models as m

router = APIRouter(prefix="/api/v1", include_in_schema=False)
MAX_FILE_BYTES = 512 * 2**20
MAX_JOB_BYTES = 2 * 2**30
MAX_JOB_FILES = 16
# Room left on the volume for other writers after an accepted upload.
FREE_MARGIN_BYTES = 64 * 2**20
MEDIA_TYPE = "application/octet-stream"
CHUNK_BYTES = 1024 * 1024
DIGEST = re.compile(m.Digest.__metadata__[0].pattern)
ROW = "artifact_id,job_id,file_name,checksum,size_bytes,media_type,uploaded_at"


def artifact_dir():
    value = os.environ.get("ARTIFACT_DIR")
    if not value:
        raise HTTPException(503, "Artifact storage is not configured")
    return Path(value)


def rejected(status, message, code, field=""):
    return HTTPException(status, {"message": message, "details": [{"field": field, "code": code}]})


def receipt(row):
    return dict(row) | {"uploaded_at": utc(row["uploaded_at"])}


def upload_headers(request):
    """(X-Checksum, Content-Length) of a fixed-length octet-stream body, size-bounded before reading."""
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != MEDIA_TYPE:
        raise rejected(400, "Artifact body must be application/octet-stream", "INVALID_VALUE", "/content-type")
    expected = request.headers.get("x-checksum", "")
    if not DIGEST.fullmatch(expected):
        raise rejected(400, "X-Checksum sha256 digest required", "REQUIRED", "/x-checksum")
    length = request.headers.get("content-length", "")
    if "transfer-encoding" in request.headers or not re.fullmatch(r"[0-9]{1,20}", length):
        raise rejected(400, "Content-Length required", "REQUIRED", "/content-length")
    if int(length) > MAX_FILE_BYTES:
        raise rejected(400, "Artifact exceeds the per-file size limit", "ARTIFACT_TOO_LARGE", "/content-length")
    return expected, int(length)


def leased_training_job(connection, actor, job_id, lease_id):
    from job_control import assigned_job, require_live_lease

    job, lease = assigned_job(connection, actor, job_id, lease_id)
    require_live_lease(connection, lease)
    if (job["configuration"]["workload"] == "inference" or job["status"] not in ("queued", "running")
            or job["cancel_requested"]):
        raise rejected(409, "Job does not accept artifact uploads", "ARTIFACT_NOT_ACCEPTED")
    return job


def check_upload(connection, job_id, artifact_id, name, expected, size):
    """(existing identical row or None); conflicts and per-job quota are refused."""
    existing = c.execute(connection, f"SELECT {ROW} FROM artifact_uploads WHERE artifact_id=:id",
                         id=artifact_id).mappings().first()
    if existing is not None:
        if (existing["job_id"], existing["file_name"], existing["checksum"], existing["size_bytes"]) != (
                job_id, name, expected, size):
            raise rejected(409, "Artifact id already holds different bytes", "ARTIFACT_CONFLICT")
        return existing
    used = c.execute(connection, """SELECT count(*) AS files,coalesce(sum(size_bytes),0) AS bytes,
        bool_or(file_name=:name) AS taken FROM artifact_uploads WHERE job_id=:job""",
        job=job_id, name=name).mappings().one()
    if used["taken"]:
        raise rejected(409, "File name already uploaded under another artifact id", "ARTIFACT_CONFLICT", "/name")
    if used["files"] >= MAX_JOB_FILES or used["bytes"] + size > MAX_JOB_BYTES:
        raise rejected(400, "Job artifact quota exceeded", "ARTIFACT_QUOTA_EXCEEDED")
    return None


def admit(actor, job_id, artifact_id, lease_id, name, expected, size, root):
    with c.transaction(actor, roles=("agent", "worker")) as connection:
        leased_training_job(connection, actor, job_id, lease_id)
        if check_upload(connection, job_id, artifact_id, name, expected, size) is None:
            try:
                root.mkdir(mode=0o700, exist_ok=True)
                free = shutil.disk_usage(root).free
            except OSError:
                raise HTTPException(503, "Artifact storage is unavailable") from None
            if free < size + FREE_MARGIN_BYTES:
                raise HTTPException(503, "Artifact storage is full")


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def commit(actor, job_id, artifact_id, lease_id, name, expected, size, temp, folder):
    """Recheck the lease, then rename the verified temp file into place and record it once."""
    with c.transaction(actor, roles=("agent", "worker")) as connection:
        leased_training_job(connection, actor, job_id, lease_id)
        existing = check_upload(connection, job_id, artifact_id, name, expected, size)
        final = folder / artifact_id
        if existing is not None and final.is_file() and not final.is_symlink():
            return receipt(existing), False
        # Identical bytes (just verified) also repair a stored file that went missing.
        os.replace(temp, final)
        sync_directory(folder)
        if existing is not None:
            return receipt(existing), False
        row = c.execute(connection, f"""INSERT INTO artifact_uploads(artifact_id,job_id,lease_id,file_name,checksum,
            size_bytes,media_type) VALUES (:id,:job,:lease,:name,:checksum,:size,:media) RETURNING {ROW}""",
            id=artifact_id, job=job_id, lease=lease_id, name=name, checksum=expected, size=size,
            media=MEDIA_TYPE).mappings().one()
        return receipt(row), True


def open_temp(folder):
    folder.mkdir(mode=0o700, exist_ok=True)
    temp = folder / (".upload-" + uuid4().hex)
    return os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600), temp


def finish_temp(descriptor):
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@router.put("/jobs/{job_id}/artifacts/{artifact_id}")
async def upload_artifact(job_id: m.ID, artifact_id: m.ID, lease_id: m.ID, name: m.ArtifactFileName,
                          request: Request, actor: c.Actor):
    if actor.role not in ("agent", "worker"):
        raise HTTPException(403, "Caller role is not allowed")
    expected, size = upload_headers(request)
    root = artifact_dir()
    await run_in_threadpool(admit, actor, job_id, artifact_id, lease_id, name, expected, size, root)
    folder = root / job_id
    descriptor = temp = None
    try:
        try:
            descriptor, temp = await run_in_threadpool(open_temp, folder)
        except OSError:
            raise HTTPException(503, "Artifact storage is unavailable") from None
        digest, received = hashlib.sha256(), 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > size:
                raise rejected(400, "Body is longer than Content-Length", "INVALID_VALUE", "/content-length")
            digest.update(chunk)
            view = memoryview(chunk)
            while view:
                view = view[os.write(descriptor, view):]
        current, descriptor = descriptor, None
        await run_in_threadpool(finish_temp, current)
        if received != size:
            raise rejected(400, "Body is shorter than Content-Length", "INVALID_VALUE", "/content-length")
        if "sha256:" + digest.hexdigest() != expected:
            raise rejected(400, "Body does not match X-Checksum", "ARTIFACT_CHECKSUM_MISMATCH", "/x-checksum")
        record, created = await run_in_threadpool(commit, actor, job_id, artifact_id, lease_id, name,
                                                  expected, size, temp, folder)
    except OSError:
        raise HTTPException(503, "Artifact storage is unavailable") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if temp is not None:
            temp.unlink(missing_ok=True)
    return JSONResponse(status_code=201 if created else 200, content=record)


def stream(handle):
    try:
        while chunk := handle.read(CHUNK_BYTES):
            yield chunk
    finally:
        handle.close()


def verified_stream(job_id, artifact_id, row, headers=None):
    """Stream a stored file only after re-hashing it against its upload record."""
    try:
        handle = open(artifact_dir() / job_id / artifact_id, "rb", opener=lambda path, flags: os.open(
            path, flags | getattr(os, "O_NOFOLLOW", 0)))
    except OSError:
        raise rejected(409, "Stored artifact is unavailable", "ARTIFACT_UNAVAILABLE") from None
    try:
        digest = hashlib.sha256()
        while chunk := handle.read(CHUNK_BYTES):
            digest.update(chunk)
        if handle.tell() != row["size_bytes"] or "sha256:" + digest.hexdigest() != row["checksum"]:
            raise rejected(409, "Stored artifact has changed", "ARTIFACT_UNAVAILABLE")
        handle.seek(0)
    except BaseException:
        handle.close()
        raise
    return StreamingResponse(stream(handle), media_type=MEDIA_TYPE, headers={
        "Content-Length": str(row["size_bytes"]), "X-Checksum": row["checksum"],
        "X-Content-Type-Options": "nosniff", **(headers or {})})


@router.get("/jobs/{job_id}/artifacts/{artifact_id}")
def download_artifact(job_id: m.ID, artifact_id: m.ID, actor: c.Actor):
    from job_control import owned_job

    with c.transaction(actor) as connection:
        owned_job(connection, job_id, actor.user_id)
        # Only artifacts the terminal result references; an orphan upload is not a result.
        row = c.execute(connection, """SELECT u.file_name,u.checksum,u.size_bytes FROM artifacts a
            JOIN artifact_uploads u ON u.artifact_id=a.id AND u.job_id=a.job_id
            WHERE a.id=:artifact AND a.job_id=:job""", artifact=artifact_id, job=job_id).mappings().first()
    if row is None:
        raise HTTPException(404, "Artifact not found")
    return verified_stream(job_id, artifact_id, row, {
        "Content-Disposition": f'attachment; filename="{row["file_name"]}"'})


@router.get("/jobs/{job_id}/adapter/files/{name}")
def adapter_file(job_id: m.ID, name: str, lease_id: m.ID, actor: c.Actor):
    """The adapter a chat job's input names, for the runner holding that chat job's live lease."""
    from job_control import RUNNER_ROLES, assigned_job, require_live_lease, stored_adapter

    with c.transaction(actor, roles=RUNNER_ROLES) as connection:
        job, lease = assigned_job(connection, actor, job_id, lease_id)
        require_live_lease(connection, lease)
        if job["status"] not in ("queued", "running") or job["cancel_requested"]:
            raise HTTPException(409, "Job does not accept adapter downloads")
        stored = stored_adapter(connection, job["owner_id"], job["host_id"], job["configuration"], job["input"])
        if stored is None:
            raise HTTPException(409, "Job does not load an adapter")
        source_id, rows = stored
        row = next((row for row in rows if row["name"] == name), None)
    if row is None:
        raise HTTPException(404, "Adapter file not found")
    return verified_stream(source_id, row["artifact_id"], row)
