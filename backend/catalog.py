"""BE-03 catalog persistence behind a fail-closed, server-verified identity boundary."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import re
from typing import Annotated
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.exceptions import HTTPException

import database
import models as m
from validation import validate_payload

router = APIRouter(prefix="/api/v1", include_in_schema=False)
KINDS = {"models": ("model", m.Model, m.ModelRecord), "datasets": ("dataset", m.Dataset, m.DatasetRecord)}


@dataclass(frozen=True)
class Principal:
    """Identity and resource scope established by a trusted verifier."""
    user_id: str
    role: str = "user"
    permissions: frozenset[str] = frozenset()
    runner_id: str | None = None
    host_id: str | None = None
    credential_hash: str | None = None


RUNNER_TOKEN_PREFIX = "lc_runner_"
# D1 local single-user mode: one owner, authenticated by the operator's LOCAL_OWNER_TOKEN.
LOCAL_OWNER_ID = "local-owner"


def local_owner_token():
    """The configured owner token, or None when local single-user mode is off."""
    value = os.environ.get("LOCAL_OWNER_TOKEN")
    if value is None:
        return None
    if re.fullmatch(r"[A-Za-z0-9_-]{32,256}", value) is None or value.startswith(RUNNER_TOKEN_PREFIX):
        raise HTTPException(503, "Local owner token is misconfigured")
    return value


def secret_digest(value):
    return "sha256:" + hashlib.sha256(value.encode("ascii")).hexdigest()


def unauthenticated(message="Invalid or expired credential"):
    return HTTPException(401, message, headers={"WWW-Authenticate": "Bearer"})


def verified_principal(request: Request) -> Principal:
    parts = request.headers.get("Authorization", "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise unauthenticated("Bearer token required")
    token = parts[1]
    if token.startswith(RUNNER_TOKEN_PREFIX):
        if re.fullmatch(RUNNER_TOKEN_PREFIX + r"[A-Za-z0-9_-]{43}", token) is None:
            raise unauthenticated()
        digest = secret_digest(token)
        with db_transaction() as connection:
            identity = execute(connection, """SELECT r.id AS runner_id,r.host_id,r.kind,h.owner_id
                FROM credentials c JOIN runners r ON r.id=c.runner_id
                JOIN hosts h ON h.id=r.host_id JOIN users u ON u.id=h.owner_id
                WHERE c.secret_hash=:digest AND c.purpose='access'
                  AND c.revoked_at IS NULL AND c.expires_at>clock_timestamp()
                  AND r.state IN ('active','offline') AND u.deactivated_at IS NULL""",
                digest=digest).mappings().first()
            if identity is None:
                raise unauthenticated()
            return Principal(identity["owner_id"], identity["kind"], runner_id=identity["runner_id"],
                             host_id=identity["host_id"], credential_hash=digest)
    owner_token = local_owner_token()
    if owner_token is not None:
        if not hmac.compare_digest(token.encode("utf-8"), owner_token.encode("utf-8")):
            raise unauthenticated()
        with db_transaction() as connection:
            # Created on first use; a deactivated owner stays locked out by transaction().
            execute(connection, "INSERT INTO users(id) VALUES (:id) ON CONFLICT (id) DO NOTHING",
                    id=LOCAL_OWNER_ID)
        return Principal(LOCAL_OWNER_ID, permissions=frozenset({"catalog:write"}))
    raise HTTPException(501, "Trusted identity verifier is not configured")


Actor = Annotated[Principal, Depends(verified_principal)]


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def data_keys():
    """Secrets come from the process environment; no generated/default production key."""
    try:
        active = os.environ["CATALOG_ACTIVE_KEY_VERSION"]
        raw = json.loads(os.environ["CATALOG_DATA_KEYS"])
        if not isinstance(raw, dict) or not raw or any(not isinstance(k, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", k) is None for k in raw):
            raise ValueError
        keys = {version: Fernet(value.encode("ascii")) for version, value in raw.items()}
        return active, keys, keys[active]
    except (KeyError, ValueError, TypeError, AttributeError, UnicodeError):
        raise HTTPException(503, "Catalog encryption keys are unavailable") from None


@contextmanager
def db_transaction():
    engine = None
    try:
        engine = database.engine()
        with engine.begin() as connection:
            yield connection
    except IntegrityError:
        raise HTTPException(409, "Resource conflicts with an existing record or state") from None
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "Backend database is unavailable") from None
    finally:
        if engine is not None:
            engine.dispose()


def execute(connection, statement, **values):
    return connection.execute(text(statement), values)


def lock_active_user(connection, user_id):
    # Match the user → runner → credential order used by account deactivation.
    return execute(connection, "SELECT id FROM users WHERE id=:id AND deactivated_at IS NULL FOR SHARE",
                   id=user_id).first()


@contextmanager
def transaction(actor, *, roles=("user",), heartbeat=False, write_runner=False):
    if actor.role not in roles:
        raise HTTPException(403, "Caller role is not allowed")
    with db_transaction() as connection:
        if not lock_active_user(connection, actor.user_id):
            raise unauthenticated("Active user required")
        if actor.role != "user":
            # Heartbeats and job claims write the runner tuple (claims via the lease
            # trigger), so take the write lock directly instead of upgrading a share lock.
            runner_lock = "FOR NO KEY UPDATE OF r" if heartbeat or write_runner else "FOR SHARE OF r"
            found = execute(connection, """SELECT r.id FROM runners r JOIN hosts h ON h.id=r.host_id
                WHERE r.id=:runner AND r.host_id=:host AND h.owner_id=:owner
                  AND r.kind=:role AND (r.state='active' OR (:heartbeat AND r.state='offline'))
                """ + runner_lock, runner=actor.runner_id, host=actor.host_id, owner=actor.user_id,
                role=actor.role, heartbeat=heartbeat).first()
            if not found:
                if actor.credential_hash is not None:
                    raise unauthenticated()
                raise HTTPException(403, "Active bound runner required")
            if actor.credential_hash is not None:
                # Recheck after taking the runner lock. Revocation may have won
                # after the initial bearer lookup, or the credential may now be expired.
                valid = execute(connection, """SELECT id FROM credentials
                    WHERE runner_id=:runner AND secret_hash=:digest AND purpose='access'
                      AND revoked_at IS NULL AND expires_at>clock_timestamp() FOR SHARE""",
                    runner=actor.runner_id, digest=actor.credential_hash).first()
                if not valid:
                    raise unauthenticated()
        yield connection


def check_write(actor, kind):
    if actor.role != "user" or (kind == "models" and "catalog:write" not in actor.permissions):
        raise HTTPException(403, "Catalog write permission required")


async def body(request, schema):
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > 1024 * 1024:
            raise HTTPException(400, "Catalog payload exceeds the metadata size limit")
    try:
        payload = json.loads(content)
    except (ValueError, UnicodeError):
        raise HTTPException(400, "Invalid JSON body") from None
    details = validate_payload(schema.__name__, payload)
    if details:
        # The common HTTP error handler preserves safe field/code details only.
        raise HTTPException(400, {"message": "Invalid catalog payload", "details": details})
    try:
        result = schema.model_validate(payload).model_dump()
        if schema is m.Model:
            for evidence in result["support_evidence"]:
                evidence["checked_at"] = datetime.fromisoformat(evidence["checked_at"].replace("Z", "+00:00")).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        canonical(result)
    except (ValueError, OverflowError):
        raise HTTPException(400, "Invalid catalog value or text encoding") from None
    return result


async def catalog_body(request: Request, actor: Actor):
    kind = request.url.path.split("/")[3]
    check_write(actor, kind)
    return await body(request, m.Empty if request.url.path.endswith("/deactivate") else KINDS[kind][1])


Payload = Annotated[dict, Depends(catalog_body)]


def dataset_access(connection, dataset_id, actor, *, write=False):
    # Ownership/visibility are immutable under the DB constraints. Registration locks
    # the parent separately; shared locks here would deadlock concurrent upgrades.
    record = execute(connection, "SELECT owner_id,visibility FROM datasets WHERE id=:id", id=dataset_id).mappings().first()
    if record is not None and (record["owner_id"] == actor.user_id or (not write and record["visibility"] == "public_example")):
        return record
    raise HTTPException(404, "Catalog revision not found")


def select_records(kind):
    singular = KINDS[kind][0]
    fields = ("format,quantization,size_bytes,gated,access_conditions,origin,architecture,hf,files,generation_defaults"
              if kind == "models" else "format,split")
    columns = f"r.{singular}_id,r.revision,r.license_id AS license,r.source,r.checksum,r.active,"
    columns += ",".join("r." + field for field in fields.split(","))
    if kind == "models":
        columns += """,(SELECT coalesce(jsonb_agg(jsonb_build_object(
          'source',e.source,'checked_at',e.checked_at,'workload',e.workload,
          'verdict',e.verdict,'explanation',e.explanation) ORDER BY e.id),'[]'::jsonb)
          FROM support_evidence e WHERE e.model_id=r.model_id AND e.model_revision=r.revision) AS support_evidence"""
    return f"SELECT {columns} FROM {singular}_revisions r"


def serialize_record(kind, row):
    value = dict(row)
    if kind == "models":
        for evidence in value["support_evidence"]:
            evidence["checked_at"] = datetime.fromisoformat(evidence["checked_at"].replace("Z", "+00:00")).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return KINDS[kind][2].model_validate(value).model_dump()


def record(connection, kind, identifier, revision):
    singular = KINDS[kind][0]
    row = execute(connection, select_records(kind) + f" WHERE r.{singular}_id=:id AND r.revision=:rev", id=identifier, rev=revision).mappings().first()
    if row is None:
        raise HTTPException(404, "Catalog revision not found")
    return serialize_record(kind, row)


def register(connection, kind, payload, *, owner_id=None, reuse_existing_artifact=False):
    """Register immutably; discovery may reuse an identical artifact after acquiring the model lock."""
    singular, _, _ = KINDS[kind]
    identifier, revision = payload[singular + "_id"], payload["revision"]
    if kind == "models":
        # Optional C6 fields take their defaults so stored and supplied metadata compare exactly.
        payload = m.Model.model_validate(payload).model_dump()
        execute(connection, "INSERT INTO models(id) VALUES (:id) ON CONFLICT DO NOTHING", id=identifier)
        execute(connection, "SELECT id FROM models WHERE id=:id FOR UPDATE", id=identifier)
    else:
        visibility = "private" if owner_id is not None else "public_example"
        execute(connection, "INSERT INTO datasets(id,owner_id,visibility) VALUES (:id,:owner,:visibility) ON CONFLICT DO NOTHING", id=identifier, owner=owner_id, visibility=visibility)
        current = execute(connection, "SELECT owner_id,visibility FROM datasets WHERE id=:id FOR UPDATE", id=identifier).mappings().one()
        if current["owner_id"] != owner_id or current["visibility"] != visibility:
            raise HTTPException(404, "Catalog revision not found")
    exists = execute(connection, f"SELECT 1 FROM {singular}_revisions WHERE {singular}_id=:id AND revision=:rev", id=identifier, rev=revision).first()
    if exists:
        current = record(connection, kind, identifier, revision)
        if reuse_existing_artifact and kind == "models" and all(
                current[field] == payload[field] for field in ("checksum", "size_bytes", "source")):
            # Another discovery may have won while INSERT waited. Preserve its metadata and
            # inactive state rather than comparing mutable HF counters/timestamps or replacing it.
            return current
        if {key: value for key, value in current.items() if key != "active"} != payload:
            raise HTTPException(409, "Immutable catalog metadata differs")
        return current  # Never reactivate a previously deactivated revision.
    # The license source is the supplied metadata origin, not a legal verification claim.
    execute(connection, "INSERT INTO licenses(id,source) VALUES (:license,:source) ON CONFLICT DO NOTHING", **payload)
    fields = [singular + "_id", "revision", "format", "checksum", "source"]
    fields += ["quantization", "size_bytes", "gated", "access_conditions", "origin"] if kind == "models" else ["split"]
    values = [":" + field for field in fields]
    documents = {}
    if kind == "models":
        # C6 metadata (absent on curated records without it): jsonb, immutable with the revision.
        documents = {field: None if payload.get(field) is None else json.dumps(payload[field])
                     for field in ("architecture", "hf", "files", "generation_defaults")}
        fields += list(documents)
        values += [f"CAST(:{field} AS jsonb)" for field in documents]
    execute(connection, f"INSERT INTO {singular}_revisions({','.join(fields)},license_id) VALUES ({','.join(values)},:license)",
            **(payload | documents))
    for index, evidence in enumerate(payload.get("support_evidence", [])):
        execute(connection, "INSERT INTO support_evidence(id,model_id,model_revision,source,checked_at,workload,verdict,explanation) VALUES (:id,:model_id,:rev,:source,:checked_at,:workload,:verdict,:explanation)",
                id=f"e{index:08d}_{uuid4().hex}", model_id=identifier, rev=revision, **evidence)
    return record(connection, kind, identifier, revision)


def mutate(connection, request, actor, kind, payload, identifier=None, revision=None):
    def operation():
        if identifier is None:
            return register(connection, kind, payload, owner_id=actor.user_id if kind == "datasets" else None)
        singular = KINDS[kind][0]
        result = record(connection, kind, identifier, revision)
        execute(connection, f"UPDATE {singular}_revisions SET active=false WHERE {singular}_id=:id AND revision=:rev", id=identifier, rev=revision)
        return result | {"active": False}
    return replayable(connection, request, actor, payload, 201 if identifier is None else 200, operation, catalog_scope=True)


def replayable(connection, request, actor, payload, status, operation, *, catalog_scope=False, replay_guard=None):
    """Reserve, mutate and save an encrypted response in the caller's transaction."""
    key = request.headers.get("Idempotency-Key", "")
    if re.fullmatch(r"[A-Za-z0-9_-]{16,128}", key) is None:
        raise HTTPException(400, "Valid Idempotency-Key required")
    path = request.url.path
    principal_kind = "user" if actor.role == "user" else "runner"
    principal_id = actor.user_id if actor.role == "user" else actor.runner_id
    scope = (["catalog-replay-v1", actor.user_id, "POST", path, key] if catalog_scope else
             ["backend-replay-v1", principal_kind, principal_id, actor.user_id, "POST", path, key])
    digest = "sha256:" + hashlib.sha256(canonical(payload)).hexdigest()
    locked = execute(connection, "SELECT pg_try_advisory_xact_lock(hashtextextended(:scope,0))", scope=canonical(scope).decode()).scalar_one()
    if not locked:
        raise HTTPException(409, "Request is in progress; retry with the same key", headers={"Retry-After": "1"})
    parameters = dict(kind=principal_kind, principal=principal_id, path=path, key=key)
    existing = execute(connection, "SELECT *,expires_at<=clock_timestamp() AS expired FROM idempotency_records WHERE principal_kind=:kind AND principal_id=:principal AND method='POST' AND path=:path AND key=:key FOR UPDATE", **parameters).mappings().first()
    version, keys, cipher = data_keys()
    if existing:
        if existing["expired"] or existing["payload_hash"] != digest:
            raise HTTPException(409, "Idempotency key is expired or has a different payload")
        if existing["state"] != "complete":
            raise HTTPException(409, "Request is in progress; retry with the same key", headers={"Retry-After": "1"})
        try:
            saved = json.loads(keys[existing["key_version"]].decrypt(bytes(existing["response_ciphertext"])))
            if saved["scope"] != scope or saved["payload_hash"] != digest:
                raise ValueError
        except (KeyError, ValueError, TypeError, InvalidToken):
            raise HTTPException(503, "Saved catalog response is unavailable") from None
        if replay_guard is not None:
            replay_guard(saved["body"])
        return JSONResponse(status_code=existing["http_status"], content=saved["body"])
    execute(connection, "INSERT INTO idempotency_records(principal_kind,principal_id,method,path,key,payload_hash,expires_at) VALUES (:kind,:principal,'POST',:path,:key,:digest,clock_timestamp()+interval '24 hours')", **parameters, digest=digest)
    result = operation()
    encrypted = cipher.encrypt(canonical({"scope": scope, "payload_hash": digest, "body": result}))
    execute(connection, "UPDATE idempotency_records SET state='complete',http_status=:status,response_ciphertext=:encrypted,key_version=:version WHERE principal_kind=:kind AND principal_id=:principal AND method='POST' AND path=:path AND key=:key", **parameters, status=status, encrypted=encrypted, version=version)
    return JSONResponse(status_code=status, content=result)


def listing(connection, kind, actor, response, limit, cursor):
    singular = KINDS[kind][0]
    after = ("", "")
    scope = ["catalog-cursor-v1", actor.user_id, kind, "active-visible"]
    if cursor is not None:
        _, keys, _ = data_keys()
        try:
            version, token = cursor.split(".", 1)
            saved = json.loads(keys[version].decrypt(token.encode("ascii")))
            after = tuple(saved["after"])
            if saved["scope"] != scope or len(after) != 2 or not all(isinstance(value, str) for value in after):
                raise ValueError
        except (KeyError, ValueError, TypeError, UnicodeError, InvalidToken):
            raise HTTPException(400, "Invalid catalog cursor") from None
    visibility = "AND (d.owner_id=:owner OR d.visibility='public_example')" if kind == "datasets" else ""
    join = "JOIN datasets d ON d.id=r.dataset_id" if kind == "datasets" else ""
    # Active filtering, metadata and evidence are read from one statement snapshot.
    rows = execute(connection, select_records(kind) + f" {join} WHERE r.active {visibility} AND (r.{singular}_id::text,r.revision::text)>(:after_id,:after_rev) ORDER BY r.{singular}_id,r.revision LIMIT :limit", owner=actor.user_id, after_id=after[0], after_rev=after[1], limit=limit + 1).mappings().all()
    if len(rows) > limit:
        version, _, cipher = data_keys()
        token = cipher.encrypt(canonical({"scope": scope, "after": [rows[limit - 1][singular + "_id"], rows[limit - 1]["revision"]]})).decode("ascii")
        response.headers["X-Next-Cursor"] = version + "." + token
    return [serialize_record(kind, row) for row in rows[:limit]]


@router.get("/models")
def models(response: Response, actor: Actor, limit: int = Query(50, ge=1, le=100), cursor: str | None = Query(None, max_length=4096)):
    with transaction(actor) as connection:
        return listing(connection, "models", actor, response, limit, cursor)


@router.post("/models")
def create_model(request: Request, actor: Actor, payload: Payload):
    with transaction(actor) as connection:
        return mutate(connection, request, actor, "models", payload)


@router.get("/models/{model_id}/revisions/{revision}")
def get_model(model_id: m.ID, revision: m.Revision, actor: Actor):
    with transaction(actor) as connection:
        return record(connection, "models", model_id, revision)


@router.post("/models/{model_id}/revisions/{revision}/deactivate")
def deactivate_model(model_id: m.ID, revision: m.Revision, request: Request, actor: Actor, payload: Payload):
    with transaction(actor) as connection:
        record(connection, "models", model_id, revision)  # Current resource check precedes replay.
        return mutate(connection, request, actor, "models", payload, model_id, revision)


@router.get("/datasets")
def datasets(response: Response, actor: Actor, limit: int = Query(50, ge=1, le=100), cursor: str | None = Query(None, max_length=4096)):
    with transaction(actor) as connection:
        return listing(connection, "datasets", actor, response, limit, cursor)


@router.post("/datasets")
def create_dataset(request: Request, actor: Actor, payload: Payload):
    with transaction(actor) as connection:
        present = execute(connection, "SELECT 1 FROM datasets WHERE id=:id", id=payload["dataset_id"]).first()
        if present:
            dataset_access(connection, payload["dataset_id"], actor, write=True)
        return mutate(connection, request, actor, "datasets", payload)


@router.get("/datasets/{dataset_id}/revisions/{revision}")
def get_dataset(dataset_id: m.ID, revision: m.Revision, actor: Actor):
    with transaction(actor) as connection:
        dataset_access(connection, dataset_id, actor)
        return record(connection, "datasets", dataset_id, revision)


@router.post("/datasets/{dataset_id}/revisions/{revision}/deactivate")
def deactivate_dataset(dataset_id: m.ID, revision: m.Revision, request: Request, actor: Actor, payload: Payload):
    with transaction(actor) as connection:
        dataset_access(connection, dataset_id, actor, write=True)
        record(connection, "datasets", dataset_id, revision)
        return mutate(connection, request, actor, "datasets", payload, dataset_id, revision)
