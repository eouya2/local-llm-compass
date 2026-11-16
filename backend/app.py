"""Catalog, capability, consent and runner lifecycle API."""
from contextlib import asynccontextmanager
import json
import math
import os
from threading import Event, Thread, TIMEOUT_MAX
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.concurrency import run_in_threadpool

import database
from catalog import router as catalog_router
from capabilities import router as capabilities_router
from runner_lifecycle import router as runner_lifecycle_router
from job_control import lease_sweep_loop, router as job_control_router
from chat import router as chat_router
from recommendations_api import router as recommendation_router
from model_discovery import router as discovery_router
from datasets import router as dataset_router
from agent_install import router as agent_install_router
from hardware_snapshots import router as snapshot_router
from artifact_store import router as artifact_router

from contract import ERRORS, OPERATIONS, ROOT, authorization_markdown, openapi_contract
from models import Dataset as Dataset, TrainingRow as TrainingRow


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Own the expiry worker; no database configuration means no background connections."""
    worker = None
    stop = Event()
    if os.environ.get("DATABASE_URL"):
        interval = float(os.environ.get("LEASE_SWEEP_INTERVAL_SECONDS", "5"))
        if not math.isfinite(interval) or not 0 <= interval <= TIMEOUT_MAX:
            raise ValueError("LEASE_SWEEP_INTERVAL_SECONDS must be between 0 and threading.TIMEOUT_MAX")
        if interval:
            worker = Thread(target=lease_sweep_loop, args=(stop, interval),
                            name="lease-expiry-sweeper", daemon=False)
            worker.start()
    try:
        yield
    finally:
        stop.set()
        if worker is not None:
            # Do not abandon an in-flight transaction or block the API event loop while joining.
            await run_in_threadpool(worker.join)


app = FastAPI(title="Local LLM Compass backend draft", version="0.1.0", lifespan=lifespan)
app.openapi = openapi_contract


@app.middleware("http")
async def request_id(request: Request, call_next):
    request.state.request_id = str(uuid4())
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail), "details": []}
    return JSONResponse(status_code=exc.status_code, headers=exc.headers,
                        content={"code": ERRORS.get(exc.status_code, "INVALID_REQUEST"),
                                 "message": detail["message"], "request_id": request.state.request_id, "details": detail.get("details", [])})


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    details = [{"field": "/" + "/".join(str(part).replace("~", "~0").replace("/", "~1") for part in error["loc"][1:]),
                "code": "REQUIRED" if error["type"] == "missing" else "INVALID_VALUE"} for error in exc.errors()]
    return await http_error(request, HTTPException(400, {"message": "Invalid request parameters", "details": details}))


@app.get("/health")
def health():
    return {"status": "ok", "mode": "contract-draft"}


@app.get("/health/ready")
def ready():
    available = database.is_ready()
    return JSONResponse(status_code=200 if available else 503,
                        content={"status": "ready" if available else "not_ready"})


async def contract_only(request: Request):
    parts = request.headers.get("Authorization", "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"})
    raise HTTPException(501, "Contract only: token verification and persistence are not implemented")


routers = (catalog_router, capabilities_router, runner_lifecycle_router, job_control_router, chat_router,
           recommendation_router, discovery_router, dataset_router, agent_install_router, snapshot_router,
           artifact_router)
for router in routers:
    app.include_router(router)
implemented = {(method.lower(), route.path) for router in routers for route in router.routes for method in route.methods}
for method, path, _, _, _, _, _ in OPERATIONS:
    if (method, "/api/v1" + path) in implemented:
        continue
    app.add_api_route("/api/v1" + path, contract_only,
                      methods=[method.upper()], include_in_schema=False)


if __name__ == "__main__":
    (ROOT / "openapi.json").write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (ROOT / "AUTHORIZATION.md").write_text(authorization_markdown(), encoding="utf-8")
