#!/usr/bin/env python3
"""Back up a local-llm-compass compose project: PostgreSQL plus every other user-data volume.

  python3 scripts/backup.py --project local-llm-compass --output-dir backups \
      [--compose-file compose.yml] [--env-file .env]

Writes OUTPUT/<project>-<UTC time>/ (owner-only directory, 0600 files):
  postgres.dump        pg_dump custom format of the `compass` database
  volumes/<name>.tar   every other compose volume of the project (e.g. run_artifacts), when present
  manifest.json        sha256 and size per file, alembic revision, per-table row counts and
                       content fingerprints, file checksums inside each volume, image ids/labels,
                       source commit
The api (the only writer) is stopped while the dump runs, so the dump and the recorded counts
describe the same state; it is started again afterwards, also on failure. The db must be running.
Secrets are NOT included: keep .env (CATALOG_DATA_KEY decrypts stored reports) separately.
Prints the backup directory on success; exit 1 with a fixed message on failure.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True  # Keep a verified release bundle free of new files.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import compose_ops as ops  # noqa: E402

SCHEMA = "compass-backup-v1"
SERVICES = ("web", "api", "db")


def service_images(compose):
    """Image id and OCI version/revision labels of each existing service container."""
    images = {}
    for service in SERVICES:
        container = compose("ps", "-a", "-q", service).split()
        if not container:
            continue
        image_id = ops.run(["docker", "inspect", "--format", "{{.Image}}", container[0]]).strip()
        labels = json.loads(ops.run(["docker", "image", "inspect", "--format", "{{json .Config.Labels}}",
                                     image_id]) or "null") or {}
        images[service] = {"image_id": image_id,
                           "version": labels.get("org.opencontainers.image.version"),
                           "revision": labels.get("org.opencontainers.image.revision")}
    return images


def private_file(path):
    return open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def create_backup(compose, output_root, now=None, restart_api=True):
    """restart_api=False leaves a stopped api stopped after a successful backup (upgrades), so nothing
    is written between the backup and the new version; a failed backup always restarts it."""
    if not compose.running(ops.DB_SERVICE):
        raise ops.OpsError("db service is not running; start it with `docker compose up -d --wait db`")
    now = now or datetime.now(timezone.utc)
    output_root = Path(output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    destination = output_root / f"{compose.project}-{now:%Y%m%dT%H%M%SZ}"
    destination.mkdir(mode=0o700)
    image = compose.service_image(ops.DB_SERVICE)
    stopped_api = compose.running("api")
    volumes = []
    done = False
    try:
        if stopped_api:
            compose("stop", "api")
        state = compose.db_state()
        with private_file(destination / "postgres.dump") as stream:
            compose("exec", "-T", ops.DB_SERVICE, "pg_dump", "-U", ops.DB_USER, "-d", ops.DB_NAME,
                    "--format=custom", "--no-password", stdout=stream)
        for logical, volume in sorted(compose.volumes().items()):
            if logical == ops.DB_VOLUME:
                continue  # Covered by the dump; a raw data directory copy is not portable.
            (destination / "volumes").mkdir(mode=0o700, exist_ok=True)
            relative = f"volumes/{logical}.tar"
            listing = ops.volume_listing(image, volume)
            with private_file(destination / relative) as stream:
                ops.helper(image, volume, "tar -C /data -cf - .", stdout=stream)
            volumes.append({"name": logical, "file": relative, "files": listing})
        done = True
    finally:
        if stopped_api and (restart_api or not done):
            compose("start", "api")
    files = {path.relative_to(destination).as_posix(): ops.file_entry(path)
             for path in sorted(destination.rglob("*")) if path.is_file()}
    manifest = {
        "schema_version": SCHEMA,
        "created_at": now.isoformat(timespec="seconds"),
        "project": compose.project,
        "source_commit": ops.git_commit(compose.compose_file.resolve().parent),
        "services": service_images(compose),
        "api_stopped_during_dump": stopped_api,
        "database": {"service": ops.DB_SERVICE, "image": image, "file": "postgres.dump",
                     "format": "pg_dump-custom", **state},
        "volumes": volumes,
        "files": files,
    }
    with private_file(destination / "manifest.json") as stream:
        stream.write((json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())
    return destination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", default=os.environ.get("COMPOSE_PROJECT_NAME", "local-llm-compass"))
    parser.add_argument("--compose-file", type=Path, default=Path("compose.yml"))
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        destination = create_backup(ops.Compose(args.project, args.compose_file, args.env_file), args.output_dir)
    except (ops.OpsError, OSError) as error:
        print(f"backup failed: {error}", file=sys.stderr)
        return 1
    print(destination)
    return 0


if __name__ == "__main__":
    sys.exit(main())
