"""Draft API: catalog persistence is implemented; identity verification fails closed."""
import json
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException

import database
from catalog import router as catalog_router
from capabilities import router as capabilities_router

from contract import ERRORS, OPERATIONS, ROOT, authorization_markdown, openapi_contract
from models import Dataset, TrainingRow  # compatibility with initial contract tests

app = FastAPI(title="Local LLM Compass backend draft", version="0.1.0")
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


async def enrollment_only(request: Request):
    raise HTTPException(501, "Contract only: enrollment verifier is not implemented")


app.include_router(catalog_router)
app.include_router(capabilities_router)
implemented = {(method.lower(), route.path) for router in (catalog_router, capabilities_router) for route in router.routes for method in route.methods}
for method, path, _, _, _, roles, _ in OPERATIONS:
    if (method, "/api/v1" + path) in implemented:
        continue
    app.add_api_route("/api/v1" + path, contract_only if roles else enrollment_only,
                      methods=[method.upper()], include_in_schema=False)


if __name__ == "__main__":
    (ROOT / "openapi.json").write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (ROOT / "AUTHORIZATION.md").write_text(authorization_markdown(), encoding="utf-8")
