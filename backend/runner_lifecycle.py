"""Owned host registration and the database-backed runner credential lifecycle."""
import os
import re
import secrets
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field, ValidationError
from starlette.exceptions import HTTPException

import catalog as c
import models as m

router = APIRouter(prefix="/api/v1", include_in_schema=False)
ENROLLMENT_PREFIX = "lc_enroll_"
Seconds = Annotated[int, Field(gt=0, le=2**31 - 1)]


class RunnerPolicy(m.Contract):
    enrollment_ttl_seconds: Seconds
    access_ttl_seconds: Seconds
    offline_after_seconds: Seconds


def runner_policy():
    raw = os.environ.get("RUNNER_LIFECYCLE_POLICY")
    if raw is None:
        raise HTTPException(501, "Runner lifecycle policy is not configured")
    try:
        return RunnerPolicy.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(503, "Runner lifecycle policy is unavailable") from None


Policy = Annotated[RunnerPolicy, Depends(runner_policy)]


def host_rows(connection, owner_id, offline_after, *, host_id=None, after_id="", limit=50):
    return c.execute(connection, """SELECT h.id AS host_id,h.owner_id,h.name,
        CASE
          WHEN EXISTS (SELECT 1 FROM runners r JOIN credentials c ON c.runner_id=r.id
              WHERE r.host_id=h.id AND r.kind='agent' AND r.state='active'
                AND r.last_seen_at>statement_timestamp()-make_interval(secs=>:offline_after)
                AND c.purpose='access' AND c.revoked_at IS NULL
                AND c.expires_at>statement_timestamp()) THEN 'online'
          WHEN EXISTS (SELECT 1 FROM runners r
              WHERE r.host_id=h.id AND r.kind='agent' AND r.last_seen_at IS NOT NULL)
              THEN 'offline'
          ELSE 'never_connected'
        END AS connection,
        (SELECT report.id FROM capability_reports report WHERE report.host_id=h.id
            ORDER BY report.received_at DESC,report.id DESC LIMIT 1) AS latest_report_id
        FROM hosts h WHERE h.owner_id=:owner AND h.id>:after_id
            AND (CAST(:host_id AS text) IS NULL OR h.id=:host_id)
        ORDER BY h.id LIMIT :limit""", owner=owner_id, offline_after=offline_after,
        host_id=host_id, after_id=after_id, limit=limit).mappings()


def owned_runner(connection, runner_id, owner_id):
    return c.execute(connection, """SELECT r.id AS runner_id,r.host_id,r.kind,r.state
        FROM runners r JOIN hosts h ON h.id=r.host_id
        WHERE r.id=:id AND h.owner_id=:owner FOR NO KEY UPDATE OF r""",
        id=runner_id, owner=owner_id).mappings().first()


def issue_credential(connection, runner_id, purpose, prefix, ttl):
    secret = prefix + secrets.token_urlsafe(32)
    expires_at = c.execute(connection, """WITH issued_at AS MATERIALIZED (SELECT clock_timestamp() AS at)
        INSERT INTO credentials(id,runner_id,purpose,secret_hash,created_at,expires_at)
        SELECT :id,:runner,:purpose,:digest,at,at+make_interval(secs=>:ttl) FROM issued_at
        RETURNING expires_at""", id=uuid4().hex, runner=runner_id, purpose=purpose,
        digest=c.secret_digest(secret), ttl=ttl).scalar_one()
    return secret, expires_at.isoformat()


async def owner_payload(request: Request, actor: c.Actor):
    if actor.role != "user":
        raise HTTPException(403, "Caller role is not allowed")
    schema = {"runners": m.RunnerCreate, "revoke": m.Empty}.get(
        request.url.path.rsplit("/", 1)[-1], m.HostCreate)
    value = await c.body(request, schema)
    if "\x00" in value.get("name", ""):
        raise HTTPException(400, "Invalid resource name")
    return value


OwnerPayload = Annotated[dict, Depends(owner_payload)]


async def enrollment_payload(request: Request, policy: Policy):
    return await c.body(request, m.Enrollment)


EnrollmentPayload = Annotated[dict, Depends(enrollment_payload)]


async def heartbeat_payload(request: Request, actor: c.Actor):
    if actor.role not in ("agent", "worker"):
        raise HTTPException(403, "Caller role is not allowed")
    return await c.body(request, m.Heartbeat)


HeartbeatPayload = Annotated[dict, Depends(heartbeat_payload)]


@router.get("/me")
def me(actor: c.Actor):
    with c.transaction(actor):
        return {"user_id": actor.user_id}


@router.post("/hosts")
def create_host(request: Request, actor: c.Actor, value: OwnerPayload):
    with c.transaction(actor) as connection:
        def create():
            host_id = "host_" + uuid4().hex
            c.execute(connection, "INSERT INTO hosts(id,owner_id,name) VALUES (:id,:owner,:name)",
                      id=host_id, owner=actor.user_id, name=value["name"])
            return {"host_id": host_id, "owner_id": actor.user_id, "name": value["name"],
                    "connection": "never_connected", "latest_report_id": None}
        return c.replayable(connection, request, actor, value, 201, create)


@router.get("/hosts")
def list_hosts(actor: c.Actor, policy: Policy, limit: int = Query(50, ge=1, le=100),
               after_id: m.ID | None = None):
    with c.transaction(actor) as connection:
        return [dict(row) for row in host_rows(connection, actor.user_id, policy.offline_after_seconds,
                                               after_id=after_id or "", limit=limit)]


@router.get("/hosts/{host_id}")
def get_host(host_id: m.ID, actor: c.Actor, policy: Policy):
    with c.transaction(actor) as connection:
        row = host_rows(connection, actor.user_id, policy.offline_after_seconds, host_id=host_id).first()
        if row is None:
            raise HTTPException(404, "Host not found")
        return dict(row)


@router.post("/hosts/{host_id}/runners")
def register_runner(host_id: m.ID, request: Request, actor: c.Actor, value: OwnerPayload, policy: Policy):
    with c.transaction(actor) as connection:
        if not c.execute(connection, "SELECT id FROM hosts WHERE id=:id AND owner_id=:owner",
                         id=host_id, owner=actor.user_id).first():
            raise HTTPException(404, "Host not found")

        def register():
            runner_id = "runner_" + uuid4().hex
            c.execute(connection, """INSERT INTO runners(id,host_id,kind,name)
                VALUES (:id,:host,:kind,:name)""", id=runner_id, host=host_id, **value)
            secret, expiry = issue_credential(connection, runner_id, "enrollment",
                                              ENROLLMENT_PREFIX, policy.enrollment_ttl_seconds)
            return {"runner": {"runner_id": runner_id, "host_id": host_id, "kind": value["kind"], "state": "pending"},
                    "enrollment_secret": secret, "expires_at": expiry}

        def require_unused_registration(saved):
            runner = owned_runner(connection, saved["runner"]["runner_id"], actor.user_id)
            if runner is None or runner["state"] != "pending" or not c.execute(connection, """
                    SELECT id FROM credentials WHERE runner_id=:runner AND secret_hash=:digest
                      AND purpose='enrollment' AND consumed_at IS NULL AND revoked_at IS NULL
                      AND expires_at>clock_timestamp() FOR SHARE""", runner=runner["runner_id"],
                    digest=c.secret_digest(saved["enrollment_secret"])).first():
                raise HTTPException(409, "Enrollment is no longer available; register again if needed")

        return c.replayable(connection, request, actor, value, 201, register, replay_guard=require_unused_registration)


@router.post("/runners/{runner_id}/enrollment")
def enroll(runner_id: m.ID, value: EnrollmentPayload, policy: Policy):
    secret = value["enrollment_secret"]
    if re.fullmatch(ENROLLMENT_PREFIX + r"[A-Za-z0-9_-]{43}", secret) is None:
        raise c.unauthenticated()
    digest = c.secret_digest(secret)
    with c.db_transaction() as connection:
        owner_id = c.execute(connection, """SELECT h.owner_id FROM credentials c
            JOIN runners r ON r.id=c.runner_id JOIN hosts h ON h.id=r.host_id
            WHERE c.runner_id=:runner AND c.secret_hash=:digest AND c.purpose='enrollment'""",
            runner=runner_id, digest=digest).scalar()
        if owner_id is None or not c.lock_active_user(connection, owner_id):
            raise c.unauthenticated()
        runner = owned_runner(connection, runner_id, owner_id)
        if runner is None or runner["state"] != "pending":
            raise c.unauthenticated()
        consumed = c.execute(connection, """UPDATE credentials SET consumed_at=clock_timestamp()
            WHERE runner_id=:runner AND secret_hash=:digest AND purpose='enrollment'
              AND consumed_at IS NULL AND revoked_at IS NULL AND expires_at>clock_timestamp()
            RETURNING id""", runner=runner_id, digest=digest).first()
        if consumed is None:
            raise c.unauthenticated()
        c.execute(connection, "UPDATE runners SET state='active' WHERE id=:id", id=runner_id)
        token, expiry = issue_credential(connection, runner_id, "access", c.RUNNER_TOKEN_PREFIX,
                                         policy.access_ttl_seconds)
        return {"access_token": token, "token_type": "Bearer", "expires_at": expiry}


@router.post("/runners/{runner_id}/heartbeat")
def heartbeat(runner_id: m.ID, request: Request, actor: c.Actor, value: HeartbeatPayload, policy: Policy):
    if actor.runner_id != runner_id:
        raise HTTPException(403, "Runner scope mismatch")
    with c.transaction(actor, roles=("agent", "worker"), heartbeat=True) as connection:
        def update():
            expiry = c.execute(connection, """UPDATE credentials
                SET expires_at=GREATEST(expires_at,clock_timestamp()+make_interval(secs=>:ttl))
                WHERE runner_id=:runner AND secret_hash=:digest AND purpose='access'
                  AND revoked_at IS NULL AND expires_at>clock_timestamp()
                RETURNING expires_at""", runner=runner_id, digest=actor.credential_hash,
                ttl=policy.access_ttl_seconds).scalar_one_or_none()
            if expiry is None:
                raise c.unauthenticated()
            row = c.execute(connection, """UPDATE runners SET last_seen_at=clock_timestamp(),state='active'
                WHERE id=:id RETURNING id AS runner_id,host_id,kind,state""", id=runner_id).mappings().one()
            return dict(row) | {"credential_expires_at": expiry.isoformat()}
        return c.replayable(connection, request, actor, value, 200, update)


@router.post("/runners/{runner_id}/revoke")
def revoke(runner_id: m.ID, request: Request, actor: c.Actor, value: OwnerPayload):
    with c.transaction(actor) as connection:
        runner = owned_runner(connection, runner_id, actor.user_id)
        if runner is None:
            raise HTTPException(404, "Runner not found")

        def update():
            if runner["state"] != "revoked":
                c.execute(connection, "UPDATE runners SET state='revoked' WHERE id=:id", id=runner_id)
            return {"accepted": True}

        return c.replayable(connection, request, actor, value, 200, update)
