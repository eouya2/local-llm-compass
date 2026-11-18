"""Owner-scoped one-time installation; no credentials in URLs or command arguments."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
from typing import Annotated
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, Response
from starlette.exceptions import HTTPException

import catalog as c
import models as m
import runner_lifecycle as lifecycle

router = APIRouter(include_in_schema=False)
ROOT = Path(__file__).parent
PREFIX = "lc_install_"
LIMITATIONS = [
    "브라우저는 셸을 실행할 수 없습니다. 파일을 내려받아 직접 실행하거나 명령을 복사하세요. 설치 코드는 터미널의 숨김 입력창에 입력합니다.",
    "macOS 다운로드 파일은 실행 권한 또는 Gatekeeper 승인이 필요할 수 있습니다. Windows는 WSL 안에서 실행하세요.",
    "macOS/Linux glibc arm64·x86_64만 지원합니다. 인터넷, curl, tar가 필요하며 관리자 권한·드라이버·시스템 패키지는 설치하지 않습니다.",
    "사용자 서비스는 로그인 세션에서 실행합니다. systemd가 없으면 현재 세션의 백그라운드 실행만 지원합니다.",
    "연결 중에는 heartbeat가 자격 증명을 갱신합니다(기본 유효기간 1시간). 만료·폐기 후에는 소유자가 새 설치 코드로 다시 연결해야 합니다.",
]


def origin():
    value = os.environ.get("AGENT_INSTALL_ORIGIN", "http://127.0.0.1:8080")
    try:
        parsed = urlsplit(value)
        if (re.search(r"[^A-Za-z0-9:/.[\]-]", value) or parsed.scheme not in {"http", "https"}
                or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError
        if parsed.scheme == "http" and not ipaddress.ip_address(parsed.hostname).is_loopback:
            raise ValueError
    except ValueError:
        raise HTTPException(503, "Trusted agent install origin is unavailable") from None
    return value.rstrip("/")


def assets():
    return Path(os.environ.get("AGENT_INSTALL_ASSETS", str(ROOT / "artifacts/agent-install")))


def manifest():
    try:
        value = json.loads((assets() / "manifest.json").read_text())
        for files in value.values():
            for item in files:
                path = assets() / item["path"]
                if (not re.fullmatch(r"[A-Za-z0-9_./-]+\.whl", item["path"])
                        or ".." in item["path"].split("/") or path.is_symlink()
                        or "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest() != item["checksum"]):
                    raise ValueError
        return value
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(503, "Agent installation wheel bundle is unavailable") from None


async def owner_body(request: Request, actor: c.Actor):
    if actor.role != "user":
        raise HTTPException(403, "Caller role is not allowed")
    return await c.body(request, m.Empty)


OwnerBody = Annotated[dict, Depends(owner_body)]


@router.post("/api/v1/hosts/{host_id}/install-command")
def install_command(host_id: m.ID, request: Request, actor: c.Actor, value: OwnerBody,
                    policy: lifecycle.Policy):
    server = origin()
    manifest()
    with c.transaction(actor) as connection:
        if not c.execute(connection, "SELECT id FROM hosts WHERE id=:id AND owner_id=:owner",
                         id=host_id, owner=actor.user_id).first():
            raise HTTPException(404, "Host not found")

        def create():
            runner = "runner_" + uuid4().hex
            c.execute(connection, "INSERT INTO runners(id,host_id,kind,name) VALUES (:id,:host,'agent','Installed agent')",
                      id=runner, host=host_id)
            code, expires = lifecycle.issue_credential(connection, runner, "enrollment", PREFIX, 600)
            command = ("(umask 077; f=$(mktemp); trap 'rm -f \"$f\"' EXIT HUP INT TERM; "
                       f"curl -qfsS --max-redirs 0 {shlex.quote(server + '/agent/install.sh')} -o \"$f\" && sh \"$f\")")
            return {"install_code": code, "expires_at": expires,
                    "commands": dict.fromkeys(("macos", "linux", "wsl"), command),
                    "downloads": {"macos": "/agent/install.command", "linux": "/agent/install.sh", "wsl": "/agent/install.sh"},
                    "limitations": LIMITATIONS}

        def unused(saved):
            if not c.execute(connection, """SELECT c.id FROM credentials c JOIN runners r ON r.id=c.runner_id
                    WHERE c.secret_hash=:digest AND c.consumed_at IS NULL AND c.revoked_at IS NULL
                    AND c.expires_at>clock_timestamp() AND r.state='pending' FOR SHARE OF c""",
                    digest=c.secret_digest(saved["install_code"])).first():
                raise HTTPException(409, "Installation code is no longer available; issue a new code")

        return c.replayable(connection, request, actor, value, 201, create, replay_guard=unused)


async def exchange_body(request: Request):
    return await c.body(request, m.InstallExchange)


@router.post("/api/v1/agent/install-exchange")
def exchange(value: Annotated[dict, Depends(exchange_body)], policy: lifecycle.Policy):
    code = value["install_code"]
    if not re.fullmatch(PREFIX + r"[A-Za-z0-9_-]{43}", code):
        raise c.unauthenticated()
    with c.db_transaction() as connection:
        row = c.execute(connection, """SELECT r.id,r.host_id,h.owner_id FROM credentials c
            JOIN runners r ON r.id=c.runner_id JOIN hosts h ON h.id=r.host_id
            WHERE c.secret_hash=:digest AND c.purpose='enrollment'""", digest=c.secret_digest(code)).mappings().first()
        if row is None or not c.lock_active_user(connection, row["owner_id"]):
            raise c.unauthenticated()
        runner = lifecycle.owned_runner(connection, row["id"], row["owner_id"])
        if runner is None or runner["state"] != "pending":
            raise c.unauthenticated()
        if not c.execute(connection, """UPDATE credentials SET consumed_at=clock_timestamp()
                WHERE secret_hash=:digest AND consumed_at IS NULL AND revoked_at IS NULL
                AND expires_at>clock_timestamp() RETURNING id""", digest=c.secret_digest(code)).first():
            raise c.unauthenticated()
        secret, _ = lifecycle.issue_credential(connection, row["id"], "enrollment", lifecycle.ENROLLMENT_PREFIX,
                                               policy.enrollment_ttl_seconds)
        return {"server_url": origin(), "host_id": row["host_id"], "runner_id": row["id"],
                "enrollment_secret": secret, "heartbeat_interval": min(20, max(1, policy.offline_after_seconds // 3))}


@router.get("/agent/wheels/{filename:path}")
def wheel(filename: str):
    listed = {item["path"] for files in manifest().values() for item in files}
    if filename not in listed:
        raise HTTPException(404, "Agent wheel not found")
    return FileResponse(assets() / filename, media_type="application/octet-stream")


@router.get("/agent/install.command")
@router.get("/agent/install.sh")
@router.get("/agent/app.sh")
def installer(request: Request):
    if request.query_params:
        raise HTTPException(400, "Install codes belong only in the exchange request body")
    script = (ROOT / "agent-install.sh").read_text()
    # app.sh: the terminal app asks this server for the one-time code itself (same local owner as the
    # browser UI) and opens after installing; install.sh/.command keep the hidden code prompt.
    script = script.replace("@@MODE@@", "app" if request.url.path.endswith("/app.sh") else "install")
    pins = json.loads((ROOT / "agent-runtime-pins.json").read_text())
    cases = []
    bundle = manifest()
    for target, runtime in pins.items():
        downloads = []
        if target not in bundle:
            continue
        for item in bundle[target]:
            filename = item["path"].split("/")[-1]
            downloads.append(f"fetch '{origin()}/agent/wheels/{item['path']}' \"$stage/{filename}\" '{item['checksum'][7:]}'")
        cases.append(f"{target}) runtime_url='{runtime['source']}'; runtime_hash='{runtime['checksum'][7:]}';; ")
        script = script.replace(f"@@WHEELS_{target}@@", "\n".join(downloads))
    for target in pins:
        script = script.replace(f"@@WHEELS_{target}@@", "echo 'Platform wheels unavailable' >&2; exit 1")
    script = script.replace("@@ORIGIN@@", origin()).replace("@@RUNTIMES@@", "\n".join(cases))
    script = script.replace("@@INSTALLER@@", (ROOT / "agent-install.py").read_text())
    return Response(script, media_type="text/x-shellscript", headers={
        "Content-Disposition": 'attachment; filename="' + request.url.path.rsplit("/", 1)[-1] + '"',
        "X-Content-Type-Options": "nosniff"})
