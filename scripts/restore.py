#!/usr/bin/env python3
"""Restore a backup.py backup into a compose project, verifying it before and after.

  python3 scripts/restore.py --backup backups/<project>-<time> --project NEW_PROJECT \
      [--compose-file compose.yml] [--env-file .env] [--force] [--no-start]

1. Every file's sha256/size is checked against manifest.json; any mismatch refuses the restore.
2. The target's api image must know the backup's alembic revision (no restore of a newer
   database into older code).
3. The target must be empty: no tables in its database, a stopped api, and empty volumes.
   --force explicitly replaces a non-empty target (database dropped and recreated, volumes wiped).
4. pg_restore in one transaction, volumes extracted, then alembic revision, per-table row counts
   and content fingerprints, and every volume file checksum must equal the manifest.
5. The whole stack is started (`up -d --wait`) unless --no-start; the api then applies newer
   migrations, if any, at start.
Use the same CATALOG_DATA_KEY as the source (.env) or stored reports cannot be decrypted.
Prints a JSON summary; exit 1 with a fixed message on refusal or failure.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True  # Keep a verified release bundle free of new files.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import compose_ops as ops  # noqa: E402

SCHEMAS = ("compass-backup-v1",)


def load_backup(backup):
    backup = Path(backup)
    try:
        manifest = json.loads((backup / "manifest.json").read_text())
    except (OSError, ValueError):
        raise ops.OpsError("manifest.json is missing or not JSON") from None
    if manifest.get("schema_version") not in SCHEMAS:
        raise ops.OpsError("unsupported backup schema_version")
    problems = ops.check_files(backup, manifest["files"])
    if problems:
        raise ops.OpsError("backup checksum verification failed: " + "; ".join(problems))
    listed = {volume["file"] for volume in manifest["volumes"]} | {manifest["database"]["file"]}
    if not listed <= set(manifest["files"]):
        raise ops.OpsError("manifest lists data without a checksum")
    return manifest


def known_revisions(compose):
    """Revisions in the target api image's migration history (no database connection)."""
    output = compose("run", "--rm", "--no-deps", "-T", "--entrypoint", "alembic", "api",
                     "-c", "/app/alembic.ini", "history")
    return set(re.findall(r"[0-9A-Za-z_]+", output))


def target_problems(compose, volumes):
    problems = []
    if compose.running("api"):
        problems.append("api is running")
    tables = compose.psql("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'").strip()
    if tables != "0":
        problems.append(f"database has {tables} tables")
    existing = compose.volumes()
    for volume in volumes:
        name = existing.get(volume["name"])
        if name and ops.helper(volume_image(compose), name, "ls -A /data").strip():
            problems.append(f"volume {volume['name']} is not empty")
    return problems


def volume_image(compose):
    return compose.service_image(ops.DB_SERVICE)


def restore(compose, backup, *, force=False, start=True):
    backup = Path(backup)
    manifest = load_backup(backup)
    database = manifest["database"]
    revision = database["alembic_revision"]
    if revision is not None and not set(revision.split(",")) <= known_revisions(compose):
        raise ops.OpsError(f"target code does not know alembic revision {revision}; "
                           "restore into the version that wrote the backup or a newer one")
    compose("up", "-d", "--wait", ops.DB_SERVICE)
    problems = target_problems(compose, manifest["volumes"])
    if problems and not force:
        raise ops.OpsError("target is not empty (" + "; ".join(problems) + "); pass --force to replace it")
    if problems:
        compose("stop", "api", "web")
        compose("exec", "-T", ops.DB_SERVICE, "dropdb", "-U", ops.DB_USER, "--force", "--if-exists", ops.DB_NAME)
        compose("exec", "-T", ops.DB_SERVICE, "createdb", "-U", ops.DB_USER, "-O", ops.DB_USER, ops.DB_NAME)
    with open(backup / database["file"], "rb") as stream:
        compose("exec", "-T", ops.DB_SERVICE, "pg_restore", "-U", ops.DB_USER, "-d", ops.DB_NAME,
                "--single-transaction", "--exit-on-error", "--no-password", stdin=stream)
    differences = ops.compare_state(database, compose.db_state())
    image = volume_image(compose)
    existing = compose.volumes()
    for volume in manifest["volumes"]:
        name = existing.get(volume["name"]) or compose.create_volume(volume["name"])
        if force:
            ops.helper(image, name, "find /data -mindepth 1 -delete", read_only=False)
        with open(backup / volume["file"], "rb") as stream:
            ops.helper(image, name, "tar -C /data -xf -", read_only=False, stdin=stream)
        if ops.volume_listing(image, name) != volume["files"]:
            differences.append(f"volume {volume['name']}: files differ after restore")
    if differences:
        raise ops.OpsError("restored data does not match the backup: " + "; ".join(differences))
    if start:
        compose("up", "-d", "--wait")
    return {"backup": backup.name, "project": compose.project, "alembic_revision": revision,
            "tables": len(database["tables"]), "rows": sum(t["rows"] for t in database["tables"].values()),
            "volumes": [volume["name"] for volume in manifest["volumes"]], "replaced_existing": bool(problems),
            "verified": True, "started": start}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--backup", type=Path, required=True)
    parser.add_argument("--project", default=os.environ.get("COMPOSE_PROJECT_NAME"), required=
                        "COMPOSE_PROJECT_NAME" not in os.environ)
    parser.add_argument("--compose-file", type=Path, default=Path("compose.yml"))
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--force", action="store_true", help="Replace a non-empty target")
    parser.add_argument("--no-start", action="store_true")
    args = parser.parse_args(argv)
    try:
        summary = restore(ops.Compose(args.project, args.compose_file, args.env_file), args.backup,
                          force=args.force, start=not args.no_start)
    except (ops.OpsError, OSError) as error:
        print(f"restore refused or failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
