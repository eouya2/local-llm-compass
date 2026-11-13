"""Runnable documentation server. Business endpoints always fail closed."""
import json
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

import database

from contract import ERRORS, OPERATIONS, ROOT, authorization_markdown, openapi_contract
from models import Dataset, TrainingRow  # compatibility with initial contract tests

app = FastAPI(title="BE-01 contract preview", version="0.1.0")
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
    return JSONResponse(status_code=exc.status_code, headers=exc.headers,
                        content={"code": ERRORS.get(exc.status_code, "INVALID_REQUEST"),
                                 "message": str(exc.detail), "request_id": request.state.request_id, "details": []})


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


async def enrollment_only(request: Request):
    raise HTTPException(501, "Contract only: enrollment verifier is not implemented")


for method, path, _, _, _, roles, _ in OPERATIONS:
    app.add_api_route("/api/v1" + path, contract_only if roles else enrollment_only,
                      methods=[method.upper()], include_in_schema=False)


if __name__ == "__main__":
    (ROOT / "openapi.json").write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (ROOT / "AUTHORIZATION.md").write_text(authorization_markdown(), encoding="utf-8")
