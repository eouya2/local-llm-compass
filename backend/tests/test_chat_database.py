"""Chat sessions (C3) over HTTP on real PostgreSQL: owner messages, runner poll/reply, lease and cancel."""
from datetime import datetime
import json
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

import models
import test_database
from test_database import sql
import test_job_control_database
import test_job_dispatch_database
from test_job_dispatch_database import call, claim, detail, entry, job_create


@pytest.fixture(autouse=True)
def chat_context_headroom(monkeypatch):
    """Chat needs context headroom (C12): the shared fixture config is created at 8192 here."""
    monkeypatch.setitem(test_database.CONFIG, "context_length", 8192)

pytestmark = pytest.mark.database
db = test_database.db
backend = test_job_control_database.backend
api = test_job_dispatch_database.api
CHAT = {"prompt": "Synthetic first question", "max_tokens": 16, "mode": "chat", "idle_timeout_seconds": 120}
PERFORMANCE = {"generation_tokens_per_second": 41.5, "prompt_tokens_per_second": None, "generated_tokens": 12}


def chat_session(api, item, value=CHAT):
    """Create a chat job, cancel the older fixture job and claim the chat job."""
    created = call(api, "POST", "/jobs", job_create(item, input=value))
    assert created.status_code == 202
    assert call(api, "POST", f"/jobs/{item.job}/cancel", {}).json()["status"] == "cancelled"
    lease = claim(api, item.runner).json()
    assert lease["job"]["job_id"] == created.json()["job_id"]
    return created.json()["job_id"], lease["lease_id"]


def messages(api, job, **params):
    response = call(api, "GET", f"/jobs/{job}/chat/messages", params=params)
    assert response.status_code == 200
    return [models.ChatMessage.model_validate(row).model_dump() for row in response.json()["messages"]]


def poll(api, job, lease, *, token):
    """chat/next without an Idempotency-Key: a read-only poll."""
    return api.client.post(f"/api/v1/jobs/{job}/chat/next", json={"lease_id": lease},
                           headers={"Authorization": "Bearer " + token})


def reply(api, job, message, lease, *, token, content="Synthetic answer", status="answered",
          performance=PERFORMANCE, **kwargs):
    return call(api, "POST", f"/jobs/{job}/chat/messages/{message}/reply",
                {"lease_id": lease, "content": content, "status": status, "performance": performance},
                token=token, **kwargs)


def test_multiline_input_survives_job_storage_lease_chat_poll_and_reply(api):
    item = test_job_control_database.fixture(api)
    prompt = "첫 줄 질문\n둘째 줄 조건\n\n마지막 줄"
    job, lease = chat_session(api, item, CHAT | {"prompt": prompt})
    renewed = call(api, "POST", f"/jobs/{job}/lease", {"lease_id": lease}, token=item.runner)
    assert renewed.status_code == 200 and renewed.json()["job"]["input"]["prompt"] == prompt
    assert call(api, "GET", f"/jobs/{job}").json()["input"]["prompt"] == prompt
    with api.engine.connect() as connection:
        assert sql(connection, "SELECT input->>'prompt' FROM jobs WHERE id=:id", id=job).scalar_one() == prompt
    first = poll(api, job, lease, token=item.runner).json()["message"]
    assert first["content"] == prompt
    answer = "첫 줄 답변\n둘째 줄 답변"
    assert reply(api, job, first["message_id"], lease, token=item.runner, content=answer).status_code == 201
    second = "다음 질문\n상세 조건"
    assert call(api, "POST", f"/jobs/{job}/chat/messages", {"content": second, "max_tokens": 16}).status_code == 201
    assert poll(api, job, lease, token=item.runner).json()["message"]["content"] == second
    stored = messages(api, job)
    assert [row["content"] for row in stored] == [prompt, answer, second]


def test_chat_input_shape_and_first_message(api):
    item = test_job_control_database.fixture(api)
    single = call(api, "GET", f"/jobs/{item.job}").json()["input"]
    assert single == test_database.INPUT  # single mode keeps its {prompt, max_tokens} shape
    explicit = call(api, "POST", "/jobs", job_create(item, input=test_database.INPUT | {
        "mode": "single", "idle_timeout_seconds": 900}))
    assert explicit.status_code == 202 and explicit.json()["input"] == test_database.INPUT
    assert messages(api, explicit.json()["job_id"]) == []
    for invalid in ({"idle_timeout_seconds": 59}, {"idle_timeout_seconds": 3601}, {"mode": "stream"}):
        assert call(api, "POST", "/jobs", job_create(item, input=CHAT | invalid)).status_code == 400
    created = call(api, "POST", "/jobs", job_create(item, input={key: CHAT[key] for key in
                                                                 ("prompt", "max_tokens", "mode")}))
    assert created.status_code == 202
    job = created.json()["job_id"]
    assert created.json()["input"] == CHAT | {"idle_timeout_seconds": 600}
    [first] = messages(api, job)
    assert first | {"message_id": None, "created_at": None} == {
        "message_id": None, "job_id": job, "role": "user", "content": CHAT["prompt"], "status": "pending",
        "reply_to": None, "max_tokens": 16, "performance": None, "created_at": None}
    assert first["message_id"].startswith("msg_") and first["created_at"].endswith("Z")
    assert call(api, "GET", f"/jobs/{job}/chat/messages", token="bob").status_code == 404
    assert call(api, "GET", f"/jobs/{job}/chat/messages", token=item.runner).status_code == 403
    # A job claimed by a runner exposes the chat input in its lease.
    assert call(api, "POST", f"/jobs/{item.job}/cancel", {}).status_code == 202
    assert call(api, "POST", f"/jobs/{explicit.json()['job_id']}/cancel", {}).status_code == 202
    assert claim(api, item.runner).json()["job"]["input"] == CHAT | {"idle_timeout_seconds": 600}


def test_owner_messages_are_owner_scoped_ordered_and_close_with_the_session(api):
    item = test_job_control_database.fixture(api)
    job, _ = chat_session(api, item)
    path = f"/jobs/{job}/chat/messages"
    value = {"content": "Synthetic follow-up"}
    assert call(api, "POST", path, value, token="bob").status_code == 404
    assert call(api, "POST", path, value, token=item.runner).status_code == 403
    assert call(api, "POST", "/jobs/absent/chat/messages", value).status_code == 404
    for invalid in ({"content": ""}, {"content": "  \n"}, {"content": "x" * 8001}, {"content": "a\u0000b"},
                    value | {"max_tokens": 0}, value | {"max_tokens": 1025}, value | {"role": "assistant"}):
        assert call(api, "POST", path, invalid).status_code == 400
    single = call(api, "POST", f"/jobs/{item.job}/chat/messages", value)
    assert single.status_code == 409 and detail(single) == ["CHAT_NOT_AVAILABLE"]
    key = uuid4().hex
    second = call(api, "POST", path, value, key=key)
    assert second.status_code == 201
    assert second.json()["max_tokens"] == CHAT["max_tokens"] and second.json()["status"] == "pending"
    assert call(api, "POST", path, value, key=key).json() == second.json()
    third = call(api, "POST", path, {"content": "x" * 8000, "max_tokens": 5}).json()
    assert third["max_tokens"] == 5
    first, *rest = messages(api, job)
    assert [row["message_id"] for row in rest] == [second.json()["message_id"], third["message_id"]]
    assert messages(api, job, after=first["message_id"]) == rest
    assert messages(api, job, after=third["message_id"]) == []
    assert call(api, "GET", path, params={"after": "msg_absent"}).status_code == 404
    assert call(api, "GET", path, params={"after": "bad id"}).status_code == 400
    assert call(api, "POST", f"/jobs/{job}/cancel", {}).status_code == 202
    ended = call(api, "POST", path, value)
    assert ended.status_code == 409 and detail(ended) == ["CHAT_NOT_AVAILABLE"]


def test_runner_polls_replies_and_keeps_renewing_its_lease(api):
    item = test_job_control_database.fixture(api)
    job, lease = chat_session(api, item)
    assert poll(api, job, lease, token=item.other).status_code == 403
    assert poll(api, job, lease, token="alice").status_code == 403
    assert poll(api, job, "lease_absent", token=item.runner).status_code == 409
    assert poll(api, "absent", lease, token=item.runner).status_code == 404
    started = call(api, "POST", f"/jobs/{job}/events", {"lease_id": lease, "sequence": 1, "status": "running",
                                                         "progress": 0, "message": None}, token=item.runner)
    assert started.json()["status"] == "running"
    first = poll(api, job, lease, token=item.runner)
    assert first.status_code == 200
    body = models.ChatNext.model_validate(first.json()).model_dump()
    assert body["history"] == [] and body["message"]["content"] == CHAT["prompt"]
    assert body["message"]["max_tokens"] == CHAT["max_tokens"]
    assert poll(api, job, lease, token=item.runner).json() == first.json()  # pending until replied
    question = body["message"]["message_id"]
    assert reply(api, job, question, lease, token=item.other).status_code == 403
    assert reply(api, job, question, lease, token="alice").status_code == 403
    assert reply(api, job, "msg_absent", lease, token=item.runner).status_code == 404
    for invalid in ({"content": "x" * 32001}, {"status": "pending"}, {"content": "a\u0000"},
                    {"performance": PERFORMANCE | {"generated_tokens": -1}},
                    {"performance": PERFORMANCE | {"generation_tokens_per_second": "fast"}}):
        assert reply(api, job, question, lease, token=item.runner, **invalid).status_code == 400
    key = uuid4().hex
    answered = reply(api, job, question, lease, token=item.runner, key=key)
    assert answered.status_code == 201
    answer = models.ChatMessage.model_validate(answered.json()).model_dump()
    assert (answer["role"], answer["status"], answer["reply_to"], answer["max_tokens"], answer["performance"]) == (
        "assistant", "answered", question, None, PERFORMANCE)
    assert reply(api, job, question, lease, token=item.runner, key=key).json() == answered.json()
    again = reply(api, job, question, lease, token=item.runner)
    assert again.status_code == 409 and detail(again) == ["CHAT_MESSAGE_NOT_PENDING"]
    assert reply(api, job, answer["message_id"], lease, token=item.runner).status_code == 404  # not a user message
    assert [row["status"] for row in messages(api, job)] == ["answered", "answered"]

    expires = []
    for _ in range(3):  # idle polling interleaved with the runner's normal lease renewals
        idle = poll(api, job, lease, token=item.runner)
        assert idle.status_code == 204 and idle.content == b""
        renewed = call(api, "POST", f"/jobs/{job}/lease", {"lease_id": lease}, token=item.runner)
        assert renewed.status_code == 200 and renewed.json()["lease_id"] == lease
        expires.append(datetime.fromisoformat(renewed.json()["expires_at"]))
    assert expires == sorted(expires)

    second = call(api, "POST", f"/jobs/{job}/chat/messages", {"content": "Synthetic second question",
                                                               "max_tokens": 4}).json()
    pending = poll(api, job, lease, token=item.runner).json()
    assert pending["message"] == {"message_id": second["message_id"], "content": "Synthetic second question",
                                  "max_tokens": 4}
    assert pending["history"] == [{"role": "user", "content": CHAT["prompt"]},
                                  {"role": "assistant", "content": "Synthetic answer"}]
    failed = reply(api, job, second["message_id"], lease, token=item.runner, content="", status="failed",
                   performance=None)
    assert failed.status_code == 201 and failed.json()["status"] == "failed" and failed.json()["performance"] is None
    third = call(api, "POST", f"/jobs/{job}/chat/messages", {"content": "Synthetic third question"}).json()
    pending = poll(api, job, lease, token=item.runner).json()
    assert pending["message"]["message_id"] == third["message_id"]
    assert pending["history"] == [{"role": "user", "content": CHAT["prompt"]},
                                  {"role": "assistant", "content": "Synthetic answer"}]  # failed turn excluded

    # Ending the session is the job's cancel: polling goes idle, the runner confirms the stop as before.
    assert call(api, "POST", f"/jobs/{job}/cancel", {}).json()["cancel_requested"]
    assert poll(api, job, lease, token=item.runner).status_code == 204
    renewal = call(api, "POST", f"/jobs/{job}/lease", {"lease_id": lease}, token=item.runner)
    assert renewal.status_code == 200 and renewal.json()["job"]["cancel_requested"]
    assert reply(api, job, third["message_id"], lease, token=item.runner).status_code == 201  # in-flight answer
    summary = "Chat: 2 turns answered, mean generation 41.50 tok/s"
    assert call(api, "POST", f"/jobs/{job}/logs", {"lease_id": lease, "entries": [entry(1, message=summary)]},
                token=item.runner).status_code == 202
    stop = {"job_id": job, "lease_id": lease, "sequence": 2, "status": "cancelled",
            "execution_validation": "NOT_TESTED", "failure_code": None, "artifacts": []}
    assert call(api, "POST", f"/jobs/{job}/result", stop, token=item.runner).status_code == 200
    assert poll(api, job, lease, token=item.runner).status_code == 409  # lease released
    assert reply(api, job, third["message_id"], lease, token=item.runner).status_code == 409

    contents = [row["content"] for row in messages(api, job) if row["content"]]
    assert len(contents) == 5  # the failed reply is empty
    with api.engine.connect() as connection:
        logs = sql(connection, "SELECT redacted_message FROM job_logs WHERE job_id=:id", id=job).scalars().all()
        audit = sql(connection, "SELECT action FROM audit_events WHERE resource_id=:id", id=job).scalars().all()
        events = sql(connection, "SELECT to_jsonb(e)::text FROM job_events e WHERE job_id=:id", id=job).scalars().all()
    assert logs == [summary] and audit and events
    for text in logs + audit + events:
        assert not any(content in text for content in contents)


def test_chat_endpoints_refuse_single_mode_jobs(api):
    item = test_job_control_database.fixture(api)
    lease = claim(api, item.runner).json()["lease_id"]
    refused = poll(api, item.job, lease, token=item.runner)
    assert refused.status_code == 409 and detail(refused) == ["CHAT_NOT_AVAILABLE"]
    replied = reply(api, item.job, "msg_absent", lease, token=item.runner)
    assert replied.status_code == 409 and detail(replied) == ["CHAT_NOT_AVAILABLE"]


def test_retry_starts_a_new_session_with_the_first_prompt(api):
    item = test_job_control_database.fixture(api)
    job, lease = chat_session(api, item)
    call(api, "POST", f"/jobs/{job}/chat/messages", {"content": "Synthetic follow-up"})
    call(api, "POST", f"/jobs/{job}/events", {"lease_id": lease, "sequence": 1, "status": "running",
                                               "progress": 0, "message": None}, token=item.runner)
    failed = {"job_id": job, "lease_id": lease, "sequence": 2, "status": "failed",
              "execution_validation": "FAILED", "failure_code": "RUNTIME_EXITED", "artifacts": []}
    assert call(api, "POST", f"/jobs/{job}/result", failed, token=item.runner).status_code == 200
    terminal = call(api, "POST", f"/jobs/{job}/chat/messages", {"content": "Too late"})
    assert terminal.status_code == 409 and detail(terminal) == ["CHAT_NOT_AVAILABLE"]
    retry = call(api, "POST", f"/jobs/{job}/retry", {"consent_id": item.consent})
    assert retry.status_code == 202 and retry.json()["input"] == CHAT
    [first] = messages(api, retry.json()["job_id"])
    assert (first["content"], first["status"]) == (CHAT["prompt"], "pending")
    assert len(messages(api, job)) == 2


def test_database_guards_chat_messages_and_deletes_them_with_the_job(api):
    item = test_job_control_database.fixture(api)
    created = call(api, "POST", "/jobs", job_create(item, input=CHAT)).json()["job_id"]
    [first] = messages(api, created)
    with api.engine.connect() as connection:
        transaction = connection.begin()
        try:
            for statement, values in (
                ("UPDATE chat_messages SET content='changed' WHERE id=:id", {"id": first["message_id"]}),
                ("""INSERT INTO chat_messages(id,job_id,role,content,status,max_tokens)
                    VALUES ('msg_single',:job,'user','x','pending',1)""", {"job": item.job}),
                ("""INSERT INTO chat_messages(id,job_id,role,content,status,max_tokens)
                    VALUES ('msg_answered',:job,'user','x','answered',1)""", {"job": created}),
                ("""INSERT INTO chat_messages(id,job_id,role,content,status,reply_to)
                    VALUES ('msg_orphan',:job,'assistant','x','answered',NULL)""", {"job": created}),
            ):
                with pytest.raises(IntegrityError) as rejected:
                    with connection.begin_nested():
                        sql(connection, statement, **values)
                assert rejected.value.orig.sqlstate == "23514"
            with pytest.raises(IntegrityError) as rejected:
                with connection.begin_nested():
                    test_database.add_job(connection, "bad_chat_" + item.job, host_id=item.host,
                                          recommendation_id=item.recommendation, plan_id=item.plan,
                                          consent_id=item.consent, configuration=json.dumps(item.config),
                                          input=json.dumps(CHAT | {"idle_timeout_seconds": 59}))
            assert rejected.value.orig.sqlstate == "23514"
            sql(connection, "UPDATE chat_messages SET status='answered' WHERE id=:id", id=first["message_id"])
            with pytest.raises(IntegrityError):
                with connection.begin_nested():
                    sql(connection, "UPDATE chat_messages SET status='failed' WHERE id=:id", id=first["message_id"])
            sql(connection, "ALTER TABLE jobs DISABLE TRIGGER jobs_no_delete")
            sql(connection, "DELETE FROM jobs WHERE id=:id", id=created)
            assert sql(connection, "SELECT count(*) FROM chat_messages WHERE job_id=:id",
                       id=created).scalar_one() == 0
        finally:
            transaction.rollback()
