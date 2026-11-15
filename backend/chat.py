"""Chat sessions on a chat-mode inference job: owner messages and the leased runner's replies.

The runner keeps the model loaded while it holds the job's lease. Claim, renewal, cancel and result
are unchanged: the owner ends a session with the job's cancel, the runner uploads a normal result.
Message content is owner data: it is stored only in chat_messages (never in logs, events or audit).
"""
import json
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Request, Response
from starlette.exceptions import HTTPException

import catalog as c
from capabilities import utc
import job_control as jc
import models as m

router = APIRouter(prefix="/api/v1", include_in_schema=False)
PAGE = 200
COLUMNS = "id AS message_id,job_id,role,content,status,reply_to,max_tokens,performance,created_at"


def payload(schema, roles):
    async def checked(request: Request, actor: c.Actor):
        if actor.role not in roles:
            raise HTTPException(403, "Caller role is not allowed")
        return await c.body(request, schema)
    return Annotated[dict, Depends(checked)]


OwnerMessage = payload(m.ChatMessageCreate, ("user",))
RunnerPoll = payload(m.ChatPoll, jc.RUNNER_ROLES)
RunnerReply = payload(m.ChatReply, jc.RUNNER_ROLES)


def not_available():
    return jc.conflict("Chat is not available for this job", "CHAT_NOT_AVAILABLE")


def is_chat(job):
    return (job["input"] or {}).get("mode") == "chat"


def view(row):
    return dict(row) | {"created_at": utc(row["created_at"])}


@router.post("/jobs/{job_id}/chat/messages")
def post_message(job_id: m.ID, request: Request, actor: c.Actor, value: OwnerMessage):
    with c.transaction(actor) as connection:
        job = jc.owned_job(connection, job_id, actor.user_id, lock=True)

        def create():
            # A requested cancel ends the session: no new message can be answered.
            if not is_chat(job) or job["status"] not in ("queued", "running") or job["cancel_requested"]:
                raise not_available()
            row = c.execute(connection, f"""INSERT INTO chat_messages(id,job_id,role,content,status,max_tokens)
                VALUES (:id,:job,'user',:content,'pending',:max_tokens) RETURNING {COLUMNS}""",
                id="msg_" + uuid4().hex, job=job_id, content=value["content"],
                max_tokens=min(value["max_tokens"] or job["input"]["max_tokens"],
                               job["configuration"]["context_length"] // 4)).mappings().one()
            return view(row)

        return c.replayable(connection, request, actor, value, 201, create)


@router.get("/jobs/{job_id}/chat/messages")
def list_messages(job_id: m.ID, actor: c.Actor, after: m.ID | None = None):
    with c.transaction(actor) as connection:
        jc.owned_job(connection, job_id, actor.user_id)
        position = 0
        if after is not None:
            position = c.execute(connection, "SELECT seq FROM chat_messages WHERE job_id=:job AND id=:id",
                                 job=job_id, id=after).scalar()
            if position is None:
                raise HTTPException(404, "Chat message not found")
        rows = c.execute(connection, f"""SELECT {COLUMNS} FROM chat_messages
            WHERE job_id=:job AND seq>:after ORDER BY seq LIMIT :limit""",
            job=job_id, after=position, limit=PAGE).mappings()
        return {"messages": [view(row) for row in rows]}


@router.post("/jobs/{job_id}/chat/next")
def next_message(job_id: m.ID, actor: c.Actor, value: RunnerPoll):
    """Read-only poll (no Idempotency-Key needed): the oldest pending user message, or 204."""
    with c.transaction(actor, roles=jc.RUNNER_ROLES) as connection:
        job, lease = jc.assigned_job(connection, actor, job_id, value["lease_id"])
        jc.require_live_lease(connection, lease)
        if not is_chat(job):
            raise not_available()
        pending = None if job["cancel_requested"] else c.execute(connection, """SELECT seq,id,content,max_tokens
            FROM chat_messages WHERE job_id=:job AND role='user' AND status='pending'
            ORDER BY seq LIMIT 1""", job=job_id).mappings().first()
        if pending is None:
            return Response(status_code=204)
        history = c.execute(connection, """SELECT role,content FROM chat_messages
            WHERE job_id=:job AND seq<:seq AND status='answered' ORDER BY seq""",
            job=job_id, seq=pending["seq"]).mappings()
        return {"message": {"message_id": pending["id"], "content": pending["content"],
                            "max_tokens": pending["max_tokens"]},
                "history": [dict(turn) for turn in history]}


@router.post("/jobs/{job_id}/chat/messages/{message_id}/reply")
def reply(job_id: m.ID, message_id: m.ID, request: Request, actor: c.Actor, value: RunnerReply):
    with c.transaction(actor, roles=jc.RUNNER_ROLES) as connection:
        job, lease = jc.assigned_job(connection, actor, job_id, value["lease_id"])

        def answer():
            jc.require_live_lease(connection, lease)
            if not is_chat(job):
                raise not_available()
            question = c.execute(connection, """SELECT status FROM chat_messages
                WHERE job_id=:job AND id=:id AND role='user' FOR UPDATE""", job=job_id, id=message_id).scalar()
            if question is None:
                raise HTTPException(404, "Chat message not found")
            if question != "pending":
                raise jc.conflict("Chat message was already answered", "CHAT_MESSAGE_NOT_PENDING")
            c.execute(connection, "UPDATE chat_messages SET status=:status WHERE job_id=:job AND id=:id",
                      status=value["status"], job=job_id, id=message_id)
            performance = value["performance"]
            row = c.execute(connection, f"""INSERT INTO chat_messages(id,job_id,role,content,status,reply_to,
                  performance)
                VALUES (:id,:job,'assistant',:content,:status,:reply_to,CAST(:performance AS jsonb))
                RETURNING {COLUMNS}""", id="msg_" + uuid4().hex, job=job_id, content=value["content"],
                status=value["status"], reply_to=message_id,
                performance=None if performance is None else json.dumps(performance)).mappings().one()
            return view(row)

        return c.replayable(connection, request, actor, value, 201, answer)
