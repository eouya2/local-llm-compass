"""Real PostgreSQL only. Each module owns a random schema; no developer tables are reset."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from time import monotonic
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError

pytestmark = pytest.mark.database
REV = "a" * 40
DIGEST = "sha256:" + "b" * 64
CONFIG = dict(schema_version="config-v1", backend="llama.cpp", backend_version="b1",
              model_id="model1", model_revision=REV, workload="inference",
              context_length=2048, batch_size=1, quantization="Q4_K_M")
INPUT = {"prompt": "Synthetic test prompt", "max_tokens": 8}


def sql(connection, statement, **values):
    return connection.execute(text(statement), values)


def migrate(connection, target, direction="upgrade"):
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.attributes["connection"] = connection
    getattr(command, direction)(config, target)


def seed(connection):
    sql(connection, "INSERT INTO users(id) VALUES ('alice'), ('bob')")
    sql(connection, "INSERT INTO hosts(id,owner_id,name) VALUES ('host1','alice','test'),('host2','bob','other')")
    sql(connection, "INSERT INTO runners(id,host_id,kind,name,state) VALUES ('runner1','host1','agent','test','active'),('runner2','host2','worker','other','active')")
    sql(connection, "INSERT INTO licenses VALUES ('mit','https://example.com/license')")
    sql(connection, "INSERT INTO models VALUES ('model1')")
    sql(connection, """INSERT INTO model_revisions(model_id,revision,license_id,source,checksum,format,size_bytes,gated)
      VALUES ('model1',:rev,'mit','https://example.com/model',:digest,'gguf',1,false)""", rev=REV, digest=DIGEST)
    sql(connection, "INSERT INTO datasets VALUES ('dataset1','alice','private'),('dataset2','bob','private'),('public1',NULL,'public_example')")
    for dataset in ("dataset1", "dataset2", "public1"):
        sql(connection, """INSERT INTO dataset_revisions(dataset_id,revision,format,checksum,license_id,source,split)
          VALUES (:id,:rev,'jsonl-text-v1',:digest,'mit','https://example.com/data','train')""", id=dataset, rev=REV, digest=DIGEST)
    sql(connection, "INSERT INTO diagnostics(id,host_id,owner_id) VALUES ('diag1','host1','alice')")
    sql(connection, """INSERT INTO capability_reports(id,host_id,owner_id,diagnostic_id,runner_id,schema_version,report)
      VALUES ('report1','host1','alice','diag1','runner1','0.1.0','{"report_kind":"observation"}')""")
    sql(connection, """INSERT INTO recommendations(id,owner_id,host_id,report_id,workload,priority,status,algorithm_revision,catalog_revision,decision_snapshot)
      VALUES ('rec1','alice','host1','report1','inference','memory','ready',:rev,:rev,'{}')""", rev=REV)
    sql(connection, """INSERT INTO candidates(recommendation_id,id,model_id,model_revision,configuration,confidence,reasons,execution_validation)
      VALUES ('rec1','candidate1','model1',:rev,CAST(:config AS jsonb),'unknown','["synthetic fixture"]','NOT_TESTED')""", rev=REV, config=json.dumps(CONFIG))
    sql(connection, """INSERT INTO installation_plans(id,owner_id,host_id,recommendation_id,candidate_id,version,digest,configuration,changes,expires_at)
      VALUES ('plan1','alice','host1','rec1','candidate1',1,:digest,CAST(:config AS jsonb),'[{"kind":"configuration"}]',clock_timestamp()+interval '1 hour')""", digest=DIGEST, config=json.dumps(CONFIG))
    sql(connection, """INSERT INTO consents(id,owner_id,plan_id,plan_version,plan_digest,expires_at)
      VALUES ('consent1','alice','plan1',1,:digest,clock_timestamp()+interval '30 minutes')""", digest=DIGEST)
    for name in ("job1", "lease_race_job", "key_race_job"):
        add_job(connection, name)


def add_job(connection, name, **overrides):
    values = dict(id=name, owner_id="alice", host_id="host1", recommendation_id="rec1", candidate_id="candidate1",
                  plan_id="plan1", consent_id="consent1", configuration=json.dumps(CONFIG))
    values.update(overrides)
    if "input" not in values and json.loads(values["configuration"]).get("workload") == "inference":
        values["input"] = json.dumps(INPUT)
    columns = ",".join(values)
    parameters = ",".join(f"CAST(:{key} AS jsonb)" if key in ("configuration", "input") else ":" + key
                          for key in values)
    sql(connection, f"INSERT INTO jobs({columns}) VALUES ({parameters})", **values)


@pytest.fixture(scope="module")
def db():
    value = os.environ.get("DATABASE_URL")
    if not value:
        pytest.skip("DATABASE_URL absent: PostgreSQL integration tests not run")
    url = make_url(value)
    if url.drivername != "postgresql+psycopg" or not (url.database.endswith("_test") or url.database.startswith("test_")):
        pytest.fail("Database tests require postgresql+psycopg and an explicitly named test database")
    schema = "be02_test_" + uuid4().hex
    admin = create_engine(value, hide_parameters=True)
    with admin.begin() as connection:
        sql(connection, f'CREATE SCHEMA "{schema}"')
    instance = create_engine(value, hide_parameters=True, connect_args={"options": f"-csearch_path={schema} -clock_timeout=5000 -cstatement_timeout=15000"})
    try:
        with instance.begin() as connection:
            migrate(connection, "head")
            seed(connection)
        yield instance
    finally:
        instance.dispose()
        with admin.begin() as connection:
            sql(connection, f'DROP SCHEMA "{schema}" CASCADE')
        admin.dispose()


@pytest.fixture
def connection(db):
    with db.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


@pytest.mark.parametrize("statement,values", [
    ("INSERT INTO hosts(id,owner_id,name) VALUES ('bad','absent','x')", {}),
    ("UPDATE hosts SET owner_id='bob' WHERE id='host1'", {}),
    ("UPDATE dataset_revisions SET source='https://other.example' WHERE dataset_id='dataset1'", {}),
    ("UPDATE model_revisions SET revision=:rev WHERE model_id='model1'", {"rev":"c"*40}),
    ("DELETE FROM dataset_revisions WHERE dataset_id='dataset1'", {}),
    ("UPDATE recommendations SET catalog_revision=:rev WHERE id='rec1'", {"rev":"c"*40}),
    ("UPDATE installation_plans SET digest=:digest WHERE id='plan1'", {"digest":"sha256:"+"c"*64}),
    ("UPDATE jobs SET configuration='{}' WHERE id='job1'", {}),
    ("UPDATE jobs SET status='succeeded' WHERE id='job1'", {}),
    ("DELETE FROM users WHERE id='alice'", {}),
    ("DELETE FROM jobs WHERE id='job1'", {}),
    ("INSERT INTO capability_reports(id,host_id,owner_id,diagnostic_id,runner_id,schema_version,report) VALUES ('bad','host2','bob','diag1','runner2','0.1.0','{}')", {}),
    ("INSERT INTO job_results(job_id,status,execution_validation) VALUES ('job1','succeeded','NOT_TESTED')", {}),
])
def test_database_rejects_inconsistent_history(connection, statement, values):
    with pytest.raises(IntegrityError):
        sql(connection, statement, **values)


@pytest.mark.parametrize("column,value", [("revision",None),("license_id",None),("checksum",None),("source",None),("split",None),("revision","mutable-main"),("license_id"," ")])
def test_dataset_required_metadata(connection, column, value):
    values = dict(dataset_id="dataset1",revision="c"*40,format="jsonl-text-v1",checksum=DIGEST,license_id="mit",source="https://example.com/data",split="train")
    values[column] = value
    with pytest.raises(IntegrityError):
        sql(connection, f"INSERT INTO dataset_revisions({','.join(values)}) VALUES ({','.join(':'+key for key in values)})", **values)


@pytest.mark.parametrize("overrides", [
    {"owner_id":"bob"}, {"host_id":"host2"}, {"candidate_id":"absent"}, {"consent_id":"absent"},
    {"configuration":"{}"}, {"dataset_id":"dataset2","dataset_revision":REV}, {"status":"running"},
    {"retry_of_job_id":"job1"},
])
def test_job_binding(connection, overrides):
    with pytest.raises(IntegrityError):
        add_job(connection, "badjob", **overrides)


def test_inactive_catalog_preserves_foreign_keys(connection):
    sql(connection, "UPDATE model_revisions SET active=false WHERE model_id='model1'")
    sql(connection, "UPDATE dataset_revisions SET active=false WHERE dataset_id='dataset1'")
    assert sql(connection, "SELECT model_revision FROM candidates WHERE id='candidate1'").scalar_one() == REV
    assert sql(connection, "SELECT count(*) FROM jobs WHERE id='job1'").scalar_one() == 1


def test_terminal_result_atomicity_and_terminal_state(connection):
    sql(connection, "UPDATE jobs SET status='running' WHERE id='job1'")
    sql(connection, "UPDATE jobs SET status='succeeded',stopped_at=clock_timestamp() WHERE id='job1'")
    with connection.begin_nested() as point:
        with pytest.raises(IntegrityError):
            sql(connection, "SET CONSTRAINTS job_terminal_result IMMEDIATE")
        point.rollback()
    sql(connection, "INSERT INTO job_results(job_id,status,execution_validation) VALUES ('job1','succeeded','NOT_TESTED')")
    sql(connection, "SET CONSTRAINTS job_terminal_result IMMEDIATE")
    with pytest.raises(IntegrityError):
        sql(connection, "UPDATE jobs SET status='running' WHERE id='job1'")


def test_event_sequence_is_monotonic_and_atomic(connection):
    sql(connection, "UPDATE jobs SET status='running' WHERE id='job1'")
    sql(connection, "INSERT INTO job_events(job_id,sequence,status) VALUES ('job1',2,'running')")
    assert sql(connection, "SELECT last_sequence FROM jobs WHERE id='job1'").scalar_one() == 2
    with pytest.raises(IntegrityError):
        sql(connection, "INSERT INTO job_events(job_id,sequence,status) VALUES ('job1',1,'running')")


@pytest.mark.parametrize("runner", ["runner2","absent"])
def test_lease_must_match_host(connection, runner):
    with pytest.raises(IntegrityError):
        sql(connection, "INSERT INTO leases(id,job_id,runner_id,expires_at) VALUES ('bad','job1',:runner,clock_timestamp()+interval '1 minute')", runner=runner)


def race(db, action):
    barrier = Barrier(2)
    def attempt(number):
        try:
            with db.begin() as connection:
                barrier.wait(timeout=10)
                action(connection, number)
            return "committed"
        except IntegrityError:
            return "conflict"
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt, number) for number in (1,2)]
        return sorted(future.result(timeout=25) for future in futures)


def test_concurrent_leases_allow_one_assignment(db):
    def claim(connection, number):
        sql(connection, "INSERT INTO leases(id,job_id,runner_id,expires_at) VALUES (:id,'lease_race_job','runner1',clock_timestamp()+interval '1 minute')", id=f"race{number}")
    assert race(db, claim) == ["committed","conflict"]
    with db.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM leases WHERE job_id='lease_race_job' AND released_at IS NULL").scalar_one() == 1


def test_concurrent_idempotency_reservation_rolls_back_duplicate_work(db):
    def reserve_and_mutate(connection, number):
        sql(connection, """INSERT INTO idempotency_records(principal_kind,principal_id,method,path,key,payload_hash,expires_at)
          VALUES ('user','alice','POST','/api/v1/jobs','same_key_12345678',:digest,clock_timestamp()+interval '1 day')""", digest=DIGEST)
        add_job(connection, f"idempotent_job{number}")
        sql(connection, """UPDATE idempotency_records SET state='complete',http_status=201,
          response_ciphertext=:response,key_version='synthetic-fixture-only'
          WHERE key='same_key_12345678'""", response=b"synthetic-ciphertext-not-an-encryption-test")
    assert race(db, reserve_and_mutate) == ["committed","conflict"]
    with db.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM jobs WHERE id IN ('idempotent_job1','idempotent_job2')").scalar_one() == 1
        assert sql(connection, "SELECT state FROM idempotency_records WHERE key='same_key_12345678'").scalar_one() == "complete"


def test_revocation_and_user_deactivation(connection):
    sql(connection, """INSERT INTO credentials(id,runner_id,purpose,secret_hash,expires_at)
      VALUES ('cred1','runner1','access',:digest,clock_timestamp()+interval '1 hour')""", digest=DIGEST)
    sql(connection, "UPDATE users SET deactivated_at=clock_timestamp() WHERE id='alice'")
    assert sql(connection, "SELECT state FROM runners WHERE id='runner1'").scalar_one() == "revoked"
    assert sql(connection, "SELECT revoked_at IS NOT NULL FROM credentials WHERE id='cred1'").scalar_one()
    assert sql(connection, "SELECT status FROM consents WHERE id='consent1'").scalar_one() == "revoked"
    assert sql(connection, "SELECT cancel_requested FROM jobs WHERE id='job1'").scalar_one()
    with pytest.raises(IntegrityError):
        sql(connection, "INSERT INTO leases(id,job_id,runner_id,expires_at) VALUES ('bad','job1','runner1',clock_timestamp()+interval '1 minute')")


def test_raw_training_rows_and_plain_tokens_have_no_columns(connection):
    columns = set(sql(connection, "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema()").scalars())
    assert not {"text","rows","raw_training_rows","access_token","enrollment_secret","response_body"} & columns


@pytest.mark.parametrize("mutation", [
    "UPDATE consents SET status='revoked' WHERE id='consent1'",
    "UPDATE model_revisions SET active=false WHERE model_id='model1'",
    "UPDATE users SET deactivated_at=clock_timestamp() WHERE id='alice'",
])
def test_new_work_is_blocked_after_gate_revocation(connection, mutation):
    sql(connection, mutation)
    with pytest.raises(IntegrityError):
        add_job(connection, "blocked_job")


def test_consent_cannot_outlive_plan_or_return_to_active(connection):
    with connection.begin_nested() as point:
        with pytest.raises(IntegrityError):
            sql(connection, """INSERT INTO consents(id,owner_id,plan_id,plan_version,plan_digest,expires_at)
              VALUES ('bad','alice','plan1',1,:digest,clock_timestamp()+interval '2 hours')""", digest=DIGEST)
        point.rollback()
    sql(connection, "UPDATE consents SET status='revoked' WHERE id='consent1'")
    with pytest.raises(IntegrityError):
        sql(connection, "UPDATE consents SET status='active' WHERE id='consent1'")


@pytest.mark.parametrize("changes", [{"workload":"lora"},{"model_revision":"c"*40},{"context_length":0},{"backend":None}])
def test_candidate_configuration_is_bound_to_snapshot(connection, changes):
    config = CONFIG | changes
    with pytest.raises(IntegrityError):
        sql(connection, """INSERT INTO candidates(recommendation_id,id,model_id,model_revision,configuration,confidence,reasons,execution_validation)
          VALUES ('rec1','bad','model1',:rev,CAST(:config AS jsonb),'unknown','[]','NOT_TESTED')""", rev=REV, config=json.dumps(config))


def test_runner_revocation_releases_lease_and_requests_stop(connection):
    sql(connection, "INSERT INTO leases(id,job_id,runner_id,expires_at) VALUES ('lease1','job1','runner1',clock_timestamp()+interval '1 minute')")
    sql(connection, "UPDATE runners SET state='revoked' WHERE id='runner1'")
    assert sql(connection, "SELECT released_at IS NOT NULL FROM leases WHERE id='lease1'").scalar_one()
    assert sql(connection, "SELECT cancel_requested FROM jobs WHERE id='job1'").scalar_one()
    with pytest.raises(IntegrityError):
        sql(connection, "UPDATE runners SET state='active' WHERE id='runner1'")


def wait_for_database_block(connection, blocked_pid):
    # Observe PostgreSQL's actual wait graph, not thread scheduling or a sleep.
    blocker_pid = sql(connection, "SELECT pg_backend_pid()").scalar_one()
    deadline = monotonic() + 5
    while monotonic() < deadline:
        if blocker_pid in sql(connection, "SELECT pg_blocking_pids(:pid)", pid=blocked_pid).scalar_one():
            return
    pytest.fail("competing transaction did not wait on the expected database lock")


@pytest.mark.parametrize("operation", ["insert", "renew"])
@pytest.mark.parametrize("revoke_first", [True, False])
def test_runner_revocation_serializes_lease_admission(db, operation, revoke_first):
    suffix = uuid4().hex
    runner, job, lease = ("runner_" + suffix, "job_" + suffix, "lease_" + suffix)
    with db.begin() as connection:
        sql(connection, """INSERT INTO runners(id,host_id,kind,name,state)
          VALUES (:runner,'host1','agent','race fixture','active')""", runner=runner)
        add_job(connection, job)
        if operation == "renew":
            sql(connection, """INSERT INTO leases(id,job_id,runner_id,expires_at)
              VALUES (:lease,:job,:runner,clock_timestamp()+interval '1 minute')""",
                lease=lease, job=job, runner=runner)

    def claim(connection):
        if operation == "insert":
            sql(connection, """INSERT INTO leases(id,job_id,runner_id,expires_at)
              VALUES (:lease,:job,:runner,clock_timestamp()+interval '1 minute')""",
                lease=lease, job=job, runner=runner)
        else:
            sql(connection, "UPDATE leases SET expires_at=expires_at+interval '1 minute' WHERE id=:lease", lease=lease)

    def revoke(connection):
        sql(connection, "UPDATE runners SET state='revoked' WHERE id=:runner", runner=runner)

    with db.connect() as first, db.connect() as second, ThreadPoolExecutor(max_workers=1) as pool:
        for connection in (first, second):
            sql(connection, "SET lock_timeout='10s'")
        second_pid = sql(second, "SELECT pg_backend_pid()").scalar_one()

        def competing_transaction():
            try:
                if revoke_first:
                    claim(second)
                else:
                    revoke(second)
                second.commit()
                return "committed"
            except IntegrityError as rejected:
                second.rollback()
                assert rejected.orig.sqlstate == "23514"
                return "rejected"

        if revoke_first:
            revoke(first)
        elif operation == "insert":
            claim(first)
        else:
            # Renewal already owns this row before its trigger runs. Let revoke
            # acquire the runner and wait on the lease, then run the renewal:
            # taking runner or job locks in the wrong order would deadlock.
            sql(first, "SELECT id FROM leases WHERE id=:lease FOR UPDATE", lease=lease)

        future = pool.submit(competing_transaction)
        try:
            wait_for_database_block(first, second_pid)
            if not revoke_first and operation == "renew":
                claim(first)
            first.commit()
            assert future.result(timeout=20) == ("rejected" if revoke_first else "committed")
        finally:
            # Release the blocker even if the synchronization assertion fails.
            first.rollback()

    with db.connect() as connection:
        assert sql(connection, "SELECT state FROM runners WHERE id=:runner", runner=runner).scalar_one() == "revoked"
        assert sql(connection, """SELECT count(*) FROM leases
          WHERE runner_id=:runner AND released_at IS NULL""", runner=runner).scalar_one() == 0
        admitted = operation == "renew" or not revoke_first
        assert sql(connection, "SELECT count(*) FROM leases WHERE id=:lease", lease=lease).scalar_one() == int(admitted)
        assert sql(connection, "SELECT cancel_requested FROM jobs WHERE id=:job", job=job).scalar_one() is admitted


def test_runner_revocation_allows_event_lease_foreign_key(db):
    suffix = uuid4().hex
    runner, job, lease = ("runner_" + suffix, "job_" + suffix, "lease_" + suffix)
    with db.begin() as connection:
        sql(connection, """INSERT INTO runners(id,host_id,kind,name,state)
          VALUES (:runner,'host1','agent','event race fixture','active')""", runner=runner)
        add_job(connection, job)
        sql(connection, """INSERT INTO leases(id,job_id,runner_id,expires_at)
          VALUES (:lease,:job,:runner,clock_timestamp()+interval '1 minute')""",
            lease=lease, job=job, runner=runner)

    with db.connect() as writer, db.connect() as revoker, ThreadPoolExecutor(max_workers=1) as pool:
        revoker_pid = sql(revoker, "SELECT pg_backend_pid()").scalar_one()
        # Event sequencing already holds the job before its lease FK is checked.
        sql(writer, "SELECT id FROM jobs WHERE id=:job FOR UPDATE", job=job)

        def revoke():
            sql(revoker, "UPDATE runners SET state='revoked' WHERE id=:runner", runner=runner)
            revoker.commit()

        future = pool.submit(revoke)
        try:
            wait_for_database_block(writer, revoker_pid)
            sql(writer, """INSERT INTO job_events(job_id,sequence,lease_id,status)
              VALUES (:job,1,:lease,'queued')""", job=job, lease=lease)
            writer.commit()
            future.result(timeout=20)
        finally:
            writer.rollback()

    with db.connect() as connection:
        assert sql(connection, "SELECT lease_id FROM job_events WHERE job_id=:job AND sequence=1", job=job).scalar_one() == lease
        assert sql(connection, "SELECT state FROM runners WHERE id=:runner", runner=runner).scalar_one() == "revoked"
        assert sql(connection, "SELECT released_at IS NOT NULL FROM leases WHERE id=:lease", lease=lease).scalar_one()
        assert sql(connection, "SELECT cancel_requested FROM jobs WHERE id=:job", job=job).scalar_one()


def test_runner_revocation_rejects_stale_repeatable_read_snapshot(db):
    suffix = uuid4().hex
    runner, job, lease = ("runner_" + suffix, "job_" + suffix, "lease_" + suffix)
    with db.begin() as connection:
        sql(connection, """INSERT INTO runners(id,host_id,kind,name,state)
          VALUES (:runner,'host1','agent','snapshot fixture','active')""", runner=runner)
        add_job(connection, job)

    with db.connect().execution_options(isolation_level="REPEATABLE READ") as revoker:
        # Establish the old snapshot before the other connection admits work.
        assert sql(revoker, "SELECT state FROM runners WHERE id=:runner", runner=runner).scalar_one() == "active"
        with db.begin() as claimant:
            sql(claimant, """INSERT INTO leases(id,job_id,runner_id,expires_at)
              VALUES (:lease,:job,:runner,clock_timestamp()+interval '1 minute')""",
                lease=lease, job=job, runner=runner)

        with pytest.raises(OperationalError) as rejected:
            sql(revoker, "UPDATE runners SET state='revoked' WHERE id=:runner", runner=runner)
        assert rejected.value.orig.sqlstate == "40001"
        revoker.rollback()
        # Retry the whole transaction with a fresh snapshot; no claim is lost.
        with revoker.begin():
            assert sql(revoker, "SELECT state FROM runners WHERE id=:runner", runner=runner).scalar_one() == "active"
            assert sql(revoker, "SELECT released_at IS NULL FROM leases WHERE id=:lease", lease=lease).scalar_one()
            sql(revoker, "UPDATE runners SET state='revoked' WHERE id=:runner", runner=runner)

    with db.connect() as connection:
        assert sql(connection, "SELECT state FROM runners WHERE id=:runner", runner=runner).scalar_one() == "revoked"
        assert sql(connection, "SELECT released_at IS NOT NULL FROM leases WHERE id=:lease", lease=lease).scalar_one()
        assert sql(connection, "SELECT cancel_requested FROM jobs WHERE id=:job", job=job).scalar_one()


def test_credential_consumption_is_not_reversible(connection):
    sql(connection, """INSERT INTO credentials(id,runner_id,purpose,secret_hash,expires_at)
      VALUES ('enroll1','runner1','enrollment',:digest,clock_timestamp()+interval '1 hour')""", digest=DIGEST)
    assert sql(connection, "UPDATE credentials SET consumed_at=clock_timestamp() WHERE id='enroll1' AND consumed_at IS NULL").rowcount == 1
    assert sql(connection, "UPDATE credentials SET consumed_at=clock_timestamp() WHERE id='enroll1' AND consumed_at IS NULL").rowcount == 0
    with pytest.raises(IntegrityError):
        sql(connection, "UPDATE credentials SET consumed_at=NULL WHERE id='enroll1'")


def test_failed_business_write_rolls_back_idempotency_key(connection):
    with connection.begin_nested() as point:
        sql(connection, """INSERT INTO idempotency_records(principal_kind,principal_id,method,path,key,payload_hash,expires_at)
          VALUES ('user','alice','POST','/api/v1/jobs','rollback_key_1234',:digest,clock_timestamp()+interval '1 day')""", digest=DIGEST)
        with pytest.raises(IntegrityError):
            add_job(connection, "bad_atomic_job", owner_id="bob")
        point.rollback()
    assert sql(connection, "SELECT count(*) FROM idempotency_records WHERE key='rollback_key_1234'").scalar_one() == 0


@pytest.mark.parametrize("dataset", ["dataset1","public1","dataset2"])
def test_training_recommendation_dataset_visibility(connection, dataset):
    def insert():
        sql(connection, """INSERT INTO recommendations(id,owner_id,host_id,report_id,dataset_id,dataset_revision,workload,priority,status,algorithm_revision,catalog_revision,decision_snapshot)
          VALUES ('trainingrec','alice','host1','report1',:dataset,:rev,'lora','memory','ready',:rev,:rev,'{}')""", dataset=dataset, rev=REV)
    if dataset == "dataset2":
        with pytest.raises(IntegrityError):
            insert()
    else:
        insert()
        assert sql(connection, "SELECT dataset_revision FROM recommendations WHERE id='trainingrec'").scalar_one() == REV


def test_representative_query_plans(connection):
    # Synthetic rows, actual planner, default settings; these are not product benchmarks.
    sql(connection, """INSERT INTO jobs(id,owner_id,host_id,recommendation_id,candidate_id,plan_id,consent_id,configuration,input)
      SELECT 'history_'||n,'alice','host1','rec1','candidate1','plan1','consent1',CAST(:config AS jsonb),CAST(:input AS jsonb)
      FROM generate_series(1,5000) n""", config=json.dumps(CONFIG), input=json.dumps(INPUT))
    sql(connection, """INSERT INTO diagnostics(id,host_id,owner_id)
      SELECT 'diag_'||n,'host1','alice' FROM generate_series(1,5000) n""")
    sql(connection, """INSERT INTO capability_reports(id,host_id,owner_id,diagnostic_id,runner_id,schema_version,report)
      SELECT 'report_'||n,'host1','alice','diag_'||n,'runner1','0.1.0','{"report_kind":"observation"}'::jsonb
      FROM generate_series(1,5000) n""")
    sql(connection, "INSERT INTO models VALUES ('bulk-model')")
    sql(connection, """INSERT INTO model_revisions(model_id,revision,license_id,source,checksum,format,size_bytes,gated,active)
      SELECT 'bulk-model',lpad(to_hex(n),40,'0'),'mit','https://example.com/model',:digest,'gguf',1,false,n%10=0
      FROM generate_series(1,5000) n""", digest=DIGEST)
    for table in ("jobs","capability_reports","model_revisions"):
        sql(connection, f"ANALYZE {table}")
    for name, query, index in [
        ("owner_history", "SELECT id,status FROM jobs WHERE owner_id='alice' ORDER BY created_at DESC,id LIMIT 50", "ix_jobs_owner_created"),
        ("latest_report", "SELECT id FROM capability_reports WHERE host_id='host1' ORDER BY received_at DESC,id LIMIT 1", "ix_reports_host_received"),
        ("active_catalog", "SELECT model_id,revision FROM model_revisions WHERE active ORDER BY model_id,revision LIMIT 50", "ix_models_active"),
    ]:
        plan = "\n".join(sql(connection, "EXPLAIN (ANALYZE, BUFFERS) " + query).scalars())
        print(f"\n{name}\n{plan}")
        assert index in plan


def test_training_job_keeps_recommendation_dataset_revision(connection):
    config = CONFIG | {"workload":"lora"}
    sql(connection, """INSERT INTO recommendations(id,owner_id,host_id,report_id,dataset_id,dataset_revision,workload,priority,status,algorithm_revision,catalog_revision,decision_snapshot)
      VALUES ('trainrec','alice','host1','report1','dataset1',:rev,'lora','memory','ready',:rev,:rev,'{}')""", rev=REV)
    sql(connection, """INSERT INTO candidates(recommendation_id,id,model_id,model_revision,configuration,confidence,reasons,execution_validation)
      VALUES ('trainrec','traincandidate','model1',:rev,CAST(:config AS jsonb),'unknown','[]','NOT_TESTED')""", rev=REV, config=json.dumps(config))
    sql(connection, """INSERT INTO installation_plans(id,owner_id,host_id,recommendation_id,candidate_id,version,digest,configuration,changes,expires_at)
      VALUES ('trainplan','alice','host1','trainrec','traincandidate',1,:digest,CAST(:config AS jsonb),'[{}]',clock_timestamp()+interval '1 hour')""", digest=DIGEST, config=json.dumps(config))
    sql(connection, """INSERT INTO consents(id,owner_id,plan_id,plan_version,plan_digest,expires_at)
      VALUES ('trainconsent','alice','trainplan',1,:digest,clock_timestamp()+interval '10 minutes')""", digest=DIGEST)
    values = dict(recommendation_id="trainrec",candidate_id="traincandidate",plan_id="trainplan",consent_id="trainconsent",
                  configuration=json.dumps(config),dataset_id="dataset1",dataset_revision=REV)
    add_job(connection,"trainjob",**values)
    assert sql(connection,"SELECT dataset_revision FROM jobs WHERE id='trainjob'").scalar_one() == REV
    with pytest.raises(IntegrityError):
        add_job(connection,"changed_dataset_job",**(values | {"dataset_id":"public1"}))


def test_http_readiness_uses_real_database_and_detects_migration_mismatch(db, monkeypatch):
    import database
    from app import app
    from fastapi.testclient import TestClient

    monkeypatch.setattr(database, "engine", lambda: db)
    client = TestClient(app)
    assert client.get("/health/ready").status_code == 200
    with db.connect() as connection:
        original_head = sql(connection, "SELECT version_num FROM alembic_version").scalar_one()
    try:
        with db.begin() as connection:
            sql(connection, "UPDATE alembic_version SET version_num='unexpected_head'")
        response = client.get("/health/ready")
        assert response.status_code == 503
        assert response.json() == {"status": "not_ready"}
    finally:
        with db.begin() as connection:
            sql(connection, "UPDATE alembic_version SET version_num=:head", head=original_head)
    assert client.get("/health/ready").status_code == 200


def test_conditional_evidence_survives_and_unsafe_downgrade_is_rejected(connection):
    original_head = sql(connection,"SELECT version_num FROM alembic_version").scalar_one()
    sql(connection, """INSERT INTO support_evidence(id,model_id,model_revision,source,checked_at,workload,verdict,explanation)
      VALUES ('conditional-proof','model1',:revision,'https://example.com/support',clock_timestamp(),'inference','conditional','Requires verified runtime configuration')""", revision=REV)
    assert sql(connection,"SELECT verdict FROM support_evidence WHERE id='conditional-proof'").scalar_one() == "conditional"
    with connection.begin_nested() as point:
        with pytest.raises(IntegrityError):
            migrate(connection, "0001_core", "downgrade")
        point.rollback()
    assert sql(connection,"SELECT version_num FROM alembic_version").scalar_one() == original_head
    assert sql(connection,"SELECT verdict FROM support_evidence WHERE id='conditional-proof'").scalar_one() == "conditional"


def test_migration_round_trip(db):
    # Separate empty schema, never downgrade the module fixture or a developer schema.
    schema = "be02_roundtrip_" + uuid4().hex
    with db.connect() as connection:
        sql(connection, f'CREATE SCHEMA "{schema}"')
        sql(connection, f'SET LOCAL search_path TO "{schema}"')
        migrate(connection, "head")
        migrate(connection, "base", "downgrade")
        assert not sql(connection, "SELECT to_regclass('jobs')").scalar_one()
        migrate(connection, "head")
        assert sql(connection, "SELECT to_regclass('jobs') IS NOT NULL").scalar_one()
        connection.rollback()


@pytest.mark.parametrize("field", ["context_length", "batch_size"])
def test_candidate_numbers_are_not_numeric_json_strings(connection, field):
    from models import Configuration

    def insert(name, config):
        sql(connection, """INSERT INTO candidates(recommendation_id,id,model_id,model_revision,configuration,confidence,reasons,execution_validation)
          VALUES ('rec1',:id,'model1',:rev,CAST(:config AS jsonb),'unknown','[]','NOT_TESTED')""",
            id=name, rev=REV, config=json.dumps(config))

    valid = CONFIG | {field: 2048}
    insert("number_" + field, valid)
    saved = sql(connection, "SELECT configuration FROM candidates WHERE id=:id", id="number_" + field).scalar_one()
    assert getattr(Configuration.model_validate(saved), field) == 2048
    with pytest.raises(IntegrityError) as rejected:
        with connection.begin_nested():
            insert("string_" + field, valid | {field: "2048"})
    assert rejected.value.orig.diag.constraint_name == "ck_candidate_json_number_types"


def test_candidate_type_upgrade_preserves_invalid_legacy_history(connection):
    original_head = sql(connection, "SELECT version_num FROM alembic_version").scalar_one()
    with connection.begin_nested() as legacy:
        migrate(connection, "0002_conditional_evidence", "downgrade")
        sql(connection, """INSERT INTO candidates(recommendation_id,id,model_id,model_revision,configuration,confidence,reasons,execution_validation)
          VALUES ('rec1','legacy_numeric_string','model1',:rev,CAST(:config AS jsonb),'unknown','[]','NOT_TESTED')""",
            rev=REV, config=json.dumps(CONFIG | {"context_length": "2048"}))
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                migrate(connection, "head")
        assert sql(connection, "SELECT version_num FROM alembic_version").scalar_one() == "0002_conditional_evidence"
        assert sql(connection, "SELECT configuration->'context_length' FROM candidates WHERE id='legacy_numeric_string'").scalar_one() == "2048"
        legacy.rollback()
    assert sql(connection, "SELECT version_num FROM alembic_version").scalar_one() == original_head
