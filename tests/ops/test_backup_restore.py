from datetime import datetime, timezone
import json
import stat

import pytest

import backup
import compose_ops as ops
import restore
from conftest import FakeCompose, STATE

NOW = datetime(2026, 11, 16, 1, 2, 3, tzinfo=timezone.utc)


def make_backup(tmp_path, **kwargs):
    compose = FakeCompose(**kwargs)
    return compose, backup.create_backup(compose, tmp_path / "backups", now=NOW)


def test_backup_records_checksums_state_and_restarts_the_stopped_writer(tmp_path, volumes):
    compose, destination = make_backup(tmp_path)
    manifest = json.loads((destination / "manifest.json").read_text())
    assert destination.name == "demo-20261116T010203Z"
    assert stat.S_IMODE(destination.stat().st_mode) == 0o700
    assert stat.S_IMODE((destination / "postgres.dump").stat().st_mode) == 0o600
    assert set(manifest["files"]) == {"postgres.dump", "volumes/run_artifacts.tar"}
    assert ops.check_files(destination, manifest["files"]) == []
    assert manifest["database"]["alembic_revision"] == STATE["alembic_revision"]
    assert manifest["database"]["tables"] == STATE["tables"]
    # postgres_data travels as the dump only; the other volume as a tar with its file checksums.
    assert [volume["name"] for volume in manifest["volumes"]] == ["run_artifacts"]
    assert manifest["volumes"][0]["files"]
    assert compose.commands() == ["stop", "pg_dump", "start"]
    assert compose.running("api") and manifest["api_stopped_during_dump"] is True


def test_backup_without_extra_volumes_and_with_api_down_does_not_start_api(tmp_path, volumes):
    compose, destination = make_backup(tmp_path, running=("db",), volumes={"postgres_data": "demo_postgres_data"})
    manifest = json.loads((destination / "manifest.json").read_text())
    assert manifest["volumes"] == [] and set(manifest["files"]) == {"postgres.dump"}
    assert compose.commands() == ["pg_dump"] and not compose.running("api")


def test_backup_restarts_api_when_the_dump_fails(tmp_path, volumes):
    compose = FakeCompose()
    compose.fail = "pg_dump"
    with pytest.raises(ops.OpsError):
        backup.create_backup(compose, tmp_path, now=NOW)
    assert compose.running("api")


@pytest.mark.parametrize("fail,running_after", [(None, False), ("pg_dump", True)])
def test_backup_for_an_upgrade_keeps_the_writer_stopped_unless_it_failed(tmp_path, volumes, fail, running_after):
    compose = FakeCompose()
    compose.fail = fail
    try:
        backup.create_backup(compose, tmp_path, now=NOW, restart_api=False)
    except ops.OpsError:
        assert fail
    assert compose.running("api") is running_after


def test_backup_refuses_a_stopped_database(tmp_path, volumes):
    with pytest.raises(ops.OpsError, match="db service is not running"):
        backup.create_backup(FakeCompose(running=("api",)), tmp_path, now=NOW)
    assert not any(tmp_path.iterdir())


@pytest.fixture
def saved(tmp_path, volumes, monkeypatch):
    monkeypatch.setattr(restore, "known_revisions", lambda compose: {"0011_dataset_formats", "0012_credential_renewal"})
    return make_backup(tmp_path)[1]


def test_restore_into_an_empty_project_verifies_and_starts(saved, volumes):
    target = FakeCompose(running=(), volumes={})
    summary = restore.restore(target, saved)
    assert target.restored == b"PGDMP fake dump"
    assert volumes.listing(None, "demo_run_artifacts")
    assert target.commands() == ["up", "pg_restore", "up"]
    assert summary["verified"] and not summary["replaced_existing"] and summary["rows"] == 5


@pytest.mark.parametrize("damage", ["postgres.dump", "volumes/run_artifacts.tar"])
def test_restore_refuses_a_damaged_backup_before_touching_the_target(saved, volumes, damage):
    data = bytearray((saved / damage).read_bytes())
    data[0] ^= 1
    (saved / damage).write_bytes(bytes(data))
    target = FakeCompose(running=(), volumes={})
    with pytest.raises(ops.OpsError, match=f"{damage}: checksum mismatch"):
        restore.restore(target, saved)
    assert target.calls == []


def test_restore_refuses_a_truncated_backup(saved, volumes):
    (saved / "postgres.dump").write_bytes(b"PGDMP")
    with pytest.raises(ops.OpsError, match="postgres.dump: size"):
        restore.restore(FakeCompose(running=()), saved)


def test_restore_refuses_a_revision_the_target_code_does_not_know(saved, volumes, monkeypatch):
    monkeypatch.setattr(restore, "known_revisions", lambda compose: {"0011_dataset_formats"})
    target = FakeCompose(running=(), volumes={})
    with pytest.raises(ops.OpsError, match="does not know alembic revision"):
        restore.restore(target, saved)
    assert target.calls == []


@pytest.mark.parametrize("running,tables,volume", [(("db", "api"), "0", False), (("db",), "31", False),
                                                   (("db",), "0", True)])
def test_restore_refuses_a_non_empty_target_without_force(saved, volumes, running, tables, volume):
    target = FakeCompose(running=running, tables=tables, volumes={"run_artifacts": "demo_run_artifacts"} if volume else {})
    with pytest.raises(ops.OpsError, match="pass --force"):
        restore.restore(target, saved)
    assert target.restored is None and "dropdb" not in target.commands()


def test_restore_with_force_replaces_database_and_volume(saved, volumes):
    volumes.content["demo_run_artifacts"] = (b"other", {"stale.bin": "sha256:" + "d" * 64})
    target = FakeCompose(running=("db", "api", "web"), tables="31")
    summary = restore.restore(target, saved, force=True, start=False)
    assert target.commands() == ["up", "stop", "dropdb", "createdb", "pg_restore"]
    assert volumes.listing(None, "demo_run_artifacts") == json.loads(
        (saved / "manifest.json").read_text())["volumes"][0]["files"]
    assert summary["replaced_existing"] and not summary["started"]


def test_restore_fails_when_restored_rows_differ(saved, volumes):
    changed = {"alembic_revision": STATE["alembic_revision"],
               "tables": {**STATE["tables"], "jobs": {"rows": 2, "sha256": "a" * 64}}}
    target = FakeCompose(running=(), volumes={}, state=changed)
    with pytest.raises(ops.OpsError, match="table jobs: 2 rows != 3"):
        restore.restore(target, saved)
    assert target.commands()[-1] == "pg_restore"  # Never started on unverified data.


def test_compare_state_reports_content_and_missing_tables():
    expected = {"alembic_revision": "r2", "tables": {"a": {"rows": 1, "sha256": "x"}, "b": {"rows": 1, "sha256": "y"}}}
    actual = {"alembic_revision": "r1", "tables": {"a": {"rows": 1, "sha256": "z"}, "c": {"rows": 0, "sha256": "w"}}}
    assert ops.compare_state(expected, actual) == ["alembic revision r1 != r2", "table a: content differs",
                                                   "table b: missing", "table c: unexpected"]
    assert ops.compare_state(expected, expected) == []


def test_check_files_rejects_paths_outside_the_backup(tmp_path):
    entry = {"sha256": "sha256:" + "0" * 64, "bytes": 0}
    assert ops.check_files(tmp_path, {"../x": entry, "/etc/passwd": entry}) == ["../x: unsafe path",
                                                                              "/etc/passwd: unsafe path"]


def test_parse_table_state():
    assert ops.parse_table_state("jobs\t3\tab\nusers\t1\tcd\n") == {"jobs": {"rows": 3, "sha256": "ab"},
                                                                   "users": {"rows": 1, "sha256": "cd"}}


def test_compose_rejects_project_names_docker_would_rewrite():
    with pytest.raises(ops.OpsError):
        ops.Compose("Demo Project", "compose.yml")
