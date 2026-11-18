"""Actual HTTP + PostgreSQL catalog tests with explicitly test-only trusted identities."""
import copy
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier, Event
from time import monotonic, sleep
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest

from app import app
import catalog
import live_recommendations as live
from catalog_seed import load_demo_models, load_example, provision_demo_models, provision_example
from contract import ROOT
import test_database
from test_database import sql
from validation import validate_payload

pytestmark = pytest.mark.database
db = test_database.db  # Reuse the disposable-schema fixture, never a developer schema.
EXAMPLES = json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))


@pytest.fixture
def http(db, monkeypatch):
    actor = [catalog.Principal("alice", permissions=frozenset({"catalog:write"}))]
    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal, lambda: actor[0])
    monkeypatch.setattr(catalog.database, "engine", lambda: db)
    monkeypatch.setenv("CATALOG_ACTIVE_KEY_VERSION", "test-v1")
    monkeypatch.setenv("CATALOG_DATA_KEYS", json.dumps({"test-v1": Fernet.generate_key().decode()}))
    return TestClient(app), actor, db


def model(**changes):
    return copy.deepcopy(EXAMPLES["Model"]) | {"model_id": "m" + uuid4().hex} | changes


def dataset(**changes):
    return copy.deepcopy(EXAMPLES["Dataset"]) | {"dataset_id": "d" + uuid4().hex} | changes


def post(client, path, payload, key=None):
    return client.post("/api/v1" + path, json=payload, headers={"Idempotency-Key": key or uuid4().hex})


def revision_path(kind, payload):
    return f"/{kind}/{payload['model_id' if kind == 'models' else 'dataset_id']}/revisions/{payload['revision']}"


def test_model_registration_revisions_evidence_and_immutable_conflict(http):
    client, _, db = http
    payload = model()
    payload["support_evidence"] += [dict(payload["support_evidence"][0], verdict="conditional", explanation="Synthetic conditional evidence")]
    created = post(client, "/models", payload)
    assert created.status_code == 201 and not validate_payload("ModelRecord", created.json())
    assert created.json()["support_evidence"] == payload["support_evidence"]
    second = payload | {"revision": "f" * 64, "size_bytes": 987}
    assert post(client, "/models", second).status_code == 201
    for item in (payload, second):
        result = client.get("/api/v1" + revision_path("models", item))
        assert result.status_code == 200 and result.json()["size_bytes"] == item["size_bytes"]
    assert post(client, "/models", payload | {"license": "changed-license"}).status_code == 409
    with db.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM model_revisions WHERE model_id=:id", id=payload["model_id"]).scalar_one() == 2


def test_concurrent_live_imports_reuse_the_first_immutable_snapshot(db, monkeypatch):
    first = next(record for record in load_demo_models() if record["format"] == "gguf") | {
        "model_id": "hf-race-" + uuid4().hex, "origin": "discovered", "checksum": "sha256:" + uuid4().hex * 2,
        "hf": {"repo": "Qwen/Fixture", "url": "https://huggingface.co/Qwen/Fixture",
               "downloads": 1, "likes": 0, "fetched_at": "2026-11-15T00:00:00Z"}}
    second = copy.deepcopy(first)
    second["hf"].update(downloads=2, fetched_at="2026-11-15T00:00:01Z")
    inserted, release, second_started = Event(), Event(), Event()
    second_pid = []
    original_register = catalog.register

    def pause_first(connection, kind, payload, **kwargs):
        value = original_register(connection, kind, payload, **kwargs)
        if payload["hf"]["fetched_at"] == first["hf"]["fetched_at"]:
            inserted.set()
            assert release.wait(10)
        return value

    monkeypatch.setattr(catalog, "register", pause_first)

    def import_record(payload, competing=False):
        with db.begin() as connection:
            if competing:
                second_pid.append(sql(connection, "SELECT pg_backend_pid()").scalar_one())
                second_started.set()
            return live.register_records(connection, [payload], {})

    with ThreadPoolExecutor(2) as workers:
        initial = workers.submit(import_record, first)
        competing = None
        try:
            if not inserted.wait(5):
                initial.result(timeout=1)
                pytest.fail("First import did not reach the paused registration")
            competing = workers.submit(import_record, second, True)
            assert second_started.wait(5)
            with db.connect() as observer:
                deadline = monotonic() + 5
                while not sql(observer, "SELECT cardinality(pg_blocking_pids(:pid))>0", pid=second_pid[0]).scalar_one():
                    assert monotonic() < deadline, "Second import did not reach the database lock"
                    sleep(0.01)
        finally:
            release.set()
        assert initial.result(timeout=5) == {first["model_id"]: []}
        assert competing.result(timeout=5) == {first["model_id"]: []}

    with db.begin() as connection:
        saved = catalog.record(connection, "models", first["model_id"], first["revision"])
        assert saved["hf"] == first["hf"] and saved["active"]
        assert sql(connection, "SELECT count(*) FROM model_revisions WHERE model_id=:id",
                   id=first["model_id"]).scalar_one() == 1
        with pytest.raises(catalog.HTTPException) as rejected:
            catalog.register(connection, "models", second)
        assert rejected.value.status_code == 409
        with pytest.raises(catalog.HTTPException) as changed_bytes:
            catalog.register(connection, "models", second | {"checksum": "sha256:" + "0" * 64},
                             reuse_existing_artifact=True)
        assert changed_bytes.value.status_code == 409
        sql(connection, "UPDATE model_revisions SET active=false WHERE model_id=:id", id=first["model_id"])
        inactive = catalog.register(connection, "models", second, reuse_existing_artifact=True)
        assert not inactive["active"] and inactive["hf"] == first["hf"]


def test_demo_models_use_the_catalog_contract(http):
    client, _, db = http
    models = load_demo_models()
    # Native BF16 training snapshot is independent of the five GGUF/MLX inference twins.
    assert len({model["model_id"] for model in models}) == 11
    assert sorted(model["format"] for model in models) == ["gguf"] * 5 + ["mlx"] * 5 + ["safetensors-snapshot"]
    with db.begin() as connection:
        assert provision_demo_models(connection) == [model | {"active": True} for model in models]
    for model in models:
        path = revision_path("models", model)
        assert post(client, "/models", model).json() == model | {"active": True}
        assert client.get("/api/v1" + path).json() == model | {"active": True}
    assert post(client, revision_path("models", models[0]) + "/deactivate", {}).status_code == 200
    with db.begin() as connection:
        assert provision_demo_models(connection)[0]["active"] is False


def test_deactivation_excludes_active_catalog_and_preserves_history(http):
    client, _, db = http
    path = "/models/model1/revisions/" + "a" * 40
    first = post(client, path + "/deactivate", {})
    assert first.status_code == 200 and first.json()["active"] is False
    assert post(client, path + "/deactivate", {}).json() == first.json()
    assert client.get("/api/v1" + path).json()["active"] is False
    assert not any(item["model_id"] == "model1" for item in client.get("/api/v1/models?limit=100").json())
    with db.connect() as connection:
        assert sql(connection, "SELECT model_revision FROM candidates WHERE id='candidate1'").scalar_one() == "a" * 40
        assert sql(connection, "SELECT count(*) FROM model_revisions WHERE model_id='model1'").scalar_one() == 1


def test_exact_idempotent_response_survives_deactivation_and_payload_reordering(http):
    client, actor, db = http
    payload, key = model(), uuid4().hex
    first = post(client, "/models", payload, key)
    assert first.status_code == 201
    replay = post(client, "/models", dict(reversed(list(payload.items()))), key)
    assert replay.json() == first.json() and replay.status_code == first.status_code
    assert replay.headers["X-Request-ID"] != first.headers["X-Request-ID"]
    assert post(client, revision_path("models", payload) + "/deactivate", {}).status_code == 200
    assert post(client, "/models", payload, key).json() == first.json()  # Original active=true reply.
    assert post(client, "/models", payload).json()["active"] is False  # A fresh key cannot reactivate.
    assert post(client, "/models", payload | {"size_bytes": payload["size_bytes"] + 1}, key).status_code == 409
    actor[0] = catalog.Principal("alice")
    assert post(client, "/models", payload, key).status_code == 403  # Permission rechecked before replay.
    with db.connect() as connection:
        saved = sql(connection, "SELECT response_ciphertext,key_version FROM idempotency_records WHERE key=:key", key=key).mappings().one()
        assert saved["key_version"] == "test-v1"
        assert payload["model_id"].encode() not in bytes(saved["response_ciphertext"])


def test_dataset_privacy_owner_binding_and_private_deactivation(http):
    client, actor, db = http
    payload = dataset()
    assert post(client, "/datasets", payload).status_code == 201
    path = revision_path("datasets", payload)
    assert client.get("/api/v1" + path).status_code == 200
    actor[0] = catalog.Principal("bob", permissions=frozenset({"catalog:write"}))
    hidden = client.get("/api/v1" + path)
    absent = client.get("/api/v1/datasets/absent/revisions/" + "a" * 40)
    assert hidden.status_code == absent.status_code == 404
    assert hidden.json()["message"] == absent.json()["message"]
    assert all(item["dataset_id"] != payload["dataset_id"] for item in client.get("/api/v1/datasets?limit=100").json())
    assert post(client, path + "/deactivate", {}).status_code == 404
    assert post(client, "/datasets", payload | {"revision": "e" * 40}).status_code == 404
    actor[0] = catalog.Principal("alice")
    assert post(client, path + "/deactivate", {}).json()["active"] is False
    assert client.get("/api/v1" + path).json()["active"] is False
    with db.connect() as connection:
        row = sql(connection, "SELECT owner_id,visibility FROM datasets WHERE id=:id", id=payload["dataset_id"]).one()
        assert tuple(row) == ("alice", "private")


def test_public_example_is_provisioned_explicitly_and_not_user_mutable(http):
    client, actor, db = http
    with db.begin() as connection:
        first = provision_example(connection)
        assert provision_example(connection) == first
    example = load_example()
    path = revision_path("datasets", example)
    for user in ("alice", "bob"):
        actor[0] = catalog.Principal(user, permissions=frozenset({"catalog:write"}))
        assert client.get("/api/v1" + path).status_code == 200
        assert any(item["dataset_id"] == example["dataset_id"] for item in client.get("/api/v1/datasets?limit=100").json())
        assert post(client, path + "/deactivate", {}).status_code == 404
        assert post(client, "/datasets", example | {"revision": "c" * 40}).status_code == 404
    with db.begin() as connection:
        assert provision_example(connection, deactivate=True)["active"] is False
    assert client.get("/api/v1" + path).json()["active"] is False


def test_opaque_cursor_pages_revisions_without_leaking_other_users(http):
    client, actor, db = http
    first = model()
    for payload in (first, first | {"revision": "e" * 40}, model()):
        assert post(client, "/models", payload).status_code == 201
    page = client.get("/api/v1/models?limit=1")
    cursor = page.headers["X-Next-Cursor"]
    found = [page.json()[0]]
    while "X-Next-Cursor" in page.headers:
        page = client.get("/api/v1/models", params={"limit": 1, "cursor": page.headers["X-Next-Cursor"]})
        assert page.status_code == 200
        found += page.json()
    identifiers = [(item["model_id"], item["revision"]) for item in found]
    with db.connect() as connection:
        expected = [tuple(row) for row in sql(connection, "SELECT model_id,revision FROM model_revisions WHERE active ORDER BY model_id,revision")]
    assert identifiers == expected and len(identifiers) == len(set(identifiers))
    assert client.get("/api/v1/datasets", params={"cursor": cursor}).status_code == 400
    assert client.get("/api/v1/models", params={"cursor": cursor[:-10] + "forged"}).status_code == 400
    actor[0] = catalog.Principal("bob")
    assert client.get("/api/v1/models", params={"cursor": cursor}).status_code == 400
    private = dataset()
    assert post(client, "/datasets", private).status_code == 201
    actor[0] = catalog.Principal("alice")
    page = client.get("/api/v1/datasets?limit=1")
    seen = page.json()
    while "X-Next-Cursor" in page.headers:
        page = client.get("/api/v1/datasets", params={"limit": 1, "cursor": page.headers["X-Next-Cursor"]})
        seen += page.json()
    assert all(item["dataset_id"] != private["dataset_id"] for item in seen)


def test_key_rotation_retains_old_replay_and_cursor(http, monkeypatch):
    client, _, _ = http
    payload, key = model(), uuid4().hex
    initial = post(client, "/models", payload, key)
    cursor = client.get("/api/v1/models?limit=1").headers["X-Next-Cursor"]
    keys = json.loads(catalog.os.environ["CATALOG_DATA_KEYS"])
    keys["test-v2"] = Fernet.generate_key().decode()
    monkeypatch.setenv("CATALOG_DATA_KEYS", json.dumps(keys))
    monkeypatch.setenv("CATALOG_ACTIVE_KEY_VERSION", "test-v2")
    assert post(client, "/models", payload, key).json() == initial.json()
    assert client.get("/api/v1/models", params={"limit": 1, "cursor": cursor}).status_code == 200
    del keys["test-v1"]
    monkeypatch.setenv("CATALOG_DATA_KEYS", json.dumps(keys))
    assert post(client, "/models", payload, key).status_code == 503
    assert client.get("/api/v1/models", params={"cursor": cursor}).status_code == 400


def test_expired_key_does_not_execute_again(http):
    client, _, db = http
    payload, key = dataset(), uuid4().hex
    assert post(client, "/datasets", payload, key).status_code == 201
    with db.begin() as connection:
        sql(connection, "UPDATE idempotency_records SET created_at=clock_timestamp()-interval '2 days',expires_at=clock_timestamp()-interval '1 day' WHERE key=:key", key=key)
    assert post(client, "/datasets", payload, key).status_code == 409
    with db.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM dataset_revisions WHERE dataset_id=:id", id=payload["dataset_id"]).scalar_one() == 1


def test_same_key_is_scoped_to_user_and_path(http):
    client, actor, db = http
    key = uuid4().hex
    one, two = dataset(), dataset()
    assert post(client, "/datasets", one, key).status_code == 201
    actor[0] = catalog.Principal("bob")
    assert post(client, "/datasets", two, key).status_code == 201
    assert post(client, revision_path("datasets", two) + "/deactivate", {}, key).status_code == 200
    with db.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM idempotency_records WHERE key=:key", key=key).scalar_one() == 3


def test_encrypted_response_cannot_be_swapped_between_principals(http):
    client, actor, db = http
    first, second, key = dataset(), dataset(), uuid4().hex
    assert post(client, "/datasets", first, key).status_code == 201
    actor[0] = catalog.Principal("bob")
    assert post(client, "/datasets", second, key).status_code == 201
    with db.begin() as connection:
        encrypted = sql(connection, "SELECT response_ciphertext FROM idempotency_records WHERE key=:key AND principal_id='alice'", key=key).scalar_one()
        sql(connection, "UPDATE idempotency_records SET response_ciphertext=:encrypted WHERE key=:key AND principal_id='bob'", key=key, encrypted=encrypted)
    response = post(client, "/datasets", second, key)
    assert response.status_code == 503 and first["dataset_id"] not in response.text


def test_parallel_dataset_revisions_do_not_deadlock_on_owner_checks(http, monkeypatch):
    client, _, db = http
    initial = dataset()
    assert post(client, "/datasets", initial).status_code == 201
    revisions = [initial | {"revision": char * 40} for char in ("c", "d")]
    barrier = Barrier(2)
    original = catalog.register
    def synchronized_register(connection, kind, payload, **kwargs):
        barrier.wait(timeout=10)  # Both requests have finished the ownership check.
        return original(connection, kind, payload, **kwargs)
    monkeypatch.setattr(catalog, "register", synchronized_register)
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda payload: post(client, "/datasets", payload), revisions))
    assert [result.status_code for result in results] == [201, 201]
    with db.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM dataset_revisions WHERE dataset_id=:id", id=initial["dataset_id"]).scalar_one() == 3


def test_inflight_and_simultaneous_same_key_do_not_duplicate(http):
    client, _, db = http
    payload, key = model(), uuid4().hex
    scope = ["catalog-replay-v1", "alice", "POST", "/api/v1/models", key]
    with db.connect() as connection:
        sql(connection, "SELECT pg_advisory_xact_lock(hashtextextended(:scope,0))", scope=catalog.canonical(scope).decode())
        response = post(client, "/models", payload, key)
        assert response.status_code == 409 and response.headers["Retry-After"] == "1"
        connection.rollback()
    barrier = Barrier(2)
    def submit():
        barrier.wait(timeout=10)
        return post(client, "/models", payload, key)
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: submit(), range(2)))
    assert any(result.status_code == 201 for result in results)
    assert all(result.status_code in (201, 409) for result in results)
    assert post(client, "/models", payload, key).status_code == 201
    with db.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM model_revisions WHERE model_id=:id", id=payload["model_id"]).scalar_one() == 1
        assert sql(connection, "SELECT count(*) FROM idempotency_records WHERE key=:key", key=key).scalar_one() == 1


def test_encryption_failure_rolls_back_metadata_and_key_reservation(http, monkeypatch):
    client, _, db = http
    payload, key = model(), uuid4().hex
    def fail_encrypt(self, data):
        raise ValueError("test-only-sensitive-value")
    monkeypatch.setattr(Fernet, "encrypt", fail_encrypt)
    response = post(client, "/models", payload, key)
    assert response.status_code == 503 and "sensitive" not in response.text
    with db.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM models WHERE id=:id", id=payload["model_id"]).scalar_one() == 0
        assert sql(connection, "SELECT count(*) FROM idempotency_records WHERE key=:key", key=key).scalar_one() == 0


def test_missing_keys_and_invalid_idempotency_key_do_not_write(http, monkeypatch):
    client, _, db = http
    payload = model()
    assert client.post("/api/v1/models", json=payload).status_code == 400
    assert post(client, "/models", payload, "short").status_code == 400
    monkeypatch.delenv("CATALOG_DATA_KEYS")
    response = post(client, "/models", payload)
    assert response.status_code == 503 and not validate_payload("Error", response.json())
    with db.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM models WHERE id=:id", id=payload["model_id"]).scalar_one() == 0


def test_account_deactivation_blocks_read_write_and_existing_replay(http):
    client, actor, db = http
    user = "u" + uuid4().hex
    with db.begin() as connection:
        sql(connection, "INSERT INTO users(id) VALUES (:id)", id=user)
    actor[0] = catalog.Principal(user, permissions=frozenset({"catalog:write"}))
    payload, key = model(), uuid4().hex
    assert post(client, "/models", payload, key).status_code == 201
    with db.begin() as connection:
        sql(connection, "UPDATE users SET deactivated_at=clock_timestamp() WHERE id=:id", id=user)
    assert post(client, "/models", payload, key).status_code == 401
    assert client.get("/api/v1/models").status_code == 401


@pytest.mark.parametrize("kind", ["models", "datasets"])
def test_active_page_is_one_snapshot_when_deactivation_commits_between_reads(http, monkeypatch, kind):
    client, _, db = http
    payload = model() if kind == "models" else dataset()
    assert post(client, "/" + kind, payload).status_code == 201
    singular = "model" if kind == "models" else "dataset"
    identifier = payload[singular + "_id"]
    original = catalog.execute
    interleaved = []

    def deactivate_after_listing_statement(connection, statement, **values):
        result = original(connection, statement, **values)
        if "WHERE r.active" in statement and not interleaved:
            # The listing SELECT has completed. Commit a different connection before
            # the HTTP handler can issue any subsequent detail/evidence SELECT.
            with db.begin() as writer:
                sql(writer, f"UPDATE {singular}_revisions SET active=false WHERE {singular}_id=:id AND revision=:rev",
                    id=identifier, rev=payload["revision"])
            interleaved.append(True)
        return result

    monkeypatch.setattr(catalog, "execute", deactivate_after_listing_statement)
    response = client.get("/api/v1/" + kind + "?limit=100")
    assert response.status_code == 200 and interleaved
    assert all(item["active"] is True for item in response.json())
    # A page is a point-in-time view. The next request sees the committed change,
    # while exact revision reads must continue to expose the inactive history.
    next_page = client.get("/api/v1/" + kind + "?limit=100")
    assert all(item[singular + "_id"] != identifier for item in next_page.json())
    historical = client.get("/api/v1" + revision_path(kind, payload))
    assert historical.status_code == 200 and historical.json()["active"] is False
