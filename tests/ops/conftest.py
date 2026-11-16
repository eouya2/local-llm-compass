"""Fakes for the ops scripts: a compose project whose docker calls are recorded, not run."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import compose_ops as ops  # noqa: E402

STATE = {"alembic_revision": "0012_credential_renewal",
         "tables": {"jobs": {"rows": 3, "sha256": "a" * 64}, "job_results": {"rows": 2, "sha256": "b" * 64}}}
LISTING = {"job_1/adapter.safetensors": "sha256:" + "c" * 64}


class FakeCompose:
    project = "demo"
    compose_file = Path("compose.yml")

    def __init__(self, running=("db", "api"), volumes=None, state=STATE, tables="0"):
        self.calls = []
        self.up = set(running)
        self.existing = {"postgres_data": "demo_postgres_data", "run_artifacts": "demo_run_artifacts"} \
            if volumes is None else volumes
        self.state = state
        self.tables = tables
        self.restored = None
        self.fail = None

    def __call__(self, *args, stdout=None, stdin=None):
        self.calls.append(args)
        if self.fail and self.fail in args:
            raise ops.OpsError(f"{self.fail} failed")
        if args[0] == "stop":
            self.up -= set(args[1:])
        elif args[0] == "start":
            self.up |= set(args[1:])
        elif "pg_dump" in args:
            stdout.write(b"PGDMP fake dump")
        elif "pg_restore" in args:
            self.restored = stdin.read()
        elif args[:2] == ("up", "-d") and args[-1] == "db":
            self.up.add("db")
        return ""

    def commands(self):
        return [call[0] if call[0] != "exec" else call[3] for call in self.calls]

    def running(self, service):
        return service in self.up

    def service_image(self, service):
        return "postgres:17-alpine"

    def db_state(self):
        return self.state

    def psql(self, sql):
        return self.tables + "\n"

    def volumes(self):
        return dict(self.existing)

    def create_volume(self, logical):
        self.existing[logical] = f"demo_{logical}"
        return self.existing[logical]


class FakeVolumes:
    """Stands in for ops.helper/volume_listing: volumes hold a tar blob and a file listing."""

    def __init__(self):
        self.content = {"demo_run_artifacts": (b"TAR artifacts", LISTING)}
        self.scripts = []

    def helper(self, image, volume, script, read_only=True, stdin=None, stdout=None):
        self.scripts.append((volume, script, read_only))
        blob, listing = self.content.get(volume, (b"", {}))
        if script.startswith("tar -C /data -cf"):
            stdout.write(blob)
        elif script.startswith("tar -C /data -xf"):
            data = stdin.read()
            self.content[volume] = (data, LISTING if data == b"TAR artifacts" else {})
        elif script.startswith("find /data -mindepth 1 -delete"):
            self.content[volume] = (b"", {})
        elif script == "ls -A /data":
            return "x\n" if listing else ""
        return ""

    def listing(self, image, volume):
        return dict(self.content.get(volume, (b"", {}))[1])


@pytest.fixture
def volumes(monkeypatch):
    fake = FakeVolumes()
    monkeypatch.setattr(ops, "helper", fake.helper)
    monkeypatch.setattr(ops, "volume_listing", fake.listing)
    monkeypatch.setattr(ops, "git_commit", lambda directory: "f" * 40)
    import backup
    monkeypatch.setattr(backup, "service_images", lambda compose: {"api": {"image_id": "sha256:1", "version": "1.0.0",
                                                                           "revision": "f" * 40}})
    return fake
