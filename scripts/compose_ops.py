"""Shared helpers for backup.py, restore.py and release.py (Python 3 stdlib only).

Everything talks to Docker through the CLI (`docker compose -p PROJECT -f FILE`), so the
same code works for a source checkout and for an unpacked release bundle. Nothing here
prints secrets: `docker compose config` output is parsed, never echoed.
"""
import hashlib
import json
import re
import subprocess
from pathlib import Path

DB_SERVICE = "db"
DB_USER = "compass"
DB_NAME = "compass"
DB_VOLUME = "postgres_data"
CHUNK = 1 << 20
PROJECT_LABEL = "com.docker.compose.project"
VOLUME_LABEL = "com.docker.compose.volume"
# One query per public table: row count and a content fingerprint (rows as text, sorted).
TABLE_STATE_SQL = (
    "SELECT format('SELECT %L, count(*), encode(sha256(convert_to(coalesce(string_agg("
    "compass_row::text, chr(10) ORDER BY compass_row::text), ''''), ''UTF8'')), ''hex'') "
    "FROM public.%I compass_row', tablename, tablename) "
    "FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")


class OpsError(Exception):
    """A refused or failed operation; the message is safe to print."""


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def file_entry(path):
    path = Path(path)
    return {"sha256": sha256_file(path), "bytes": path.stat().st_size}


def run(argv, *, stdout=None, stdin=None, check=True):
    """Run a command; return its decoded stdout unless stdout goes to a file."""
    result = subprocess.run(argv, stdin=stdin, stdout=stdout if stdout is not None else subprocess.PIPE,
                            stderr=subprocess.PIPE, check=False)
    if check and result.returncode != 0:
        tail = result.stderr.decode(errors="replace").strip().splitlines()[-3:]
        raise OpsError(f"{' '.join(argv[:4])} ... failed (exit {result.returncode}): {' / '.join(tail)}")
    return "" if stdout is not None else result.stdout.decode()


def check_files(root, expected):
    """Compare {relative path: {"sha256", "bytes"}} with the files under root; return problems."""
    root = Path(root)
    problems = []
    for name, entry in sorted(expected.items()):
        path = root / name
        if Path(name).is_absolute() or ".." in Path(name).parts:
            problems.append(f"{name}: unsafe path")
        elif not path.is_file():
            problems.append(f"{name}: missing")
        elif path.stat().st_size != entry["bytes"]:
            problems.append(f"{name}: size {path.stat().st_size} != {entry['bytes']}")
        elif sha256_file(path) != entry["sha256"]:
            problems.append(f"{name}: checksum mismatch")
    return problems


def parse_table_state(output):
    tables = {}
    for line in output.splitlines():
        if line:
            name, rows, digest = line.split("\t")
            tables[name] = {"rows": int(rows), "sha256": digest}
    return tables


def compare_state(expected, actual):
    """Differences between two {"alembic_revision", "tables"} database states."""
    problems = []
    if expected["alembic_revision"] != actual["alembic_revision"]:
        problems.append(f"alembic revision {actual['alembic_revision']} != {expected['alembic_revision']}")
    for name in sorted(set(expected["tables"]) | set(actual["tables"])):
        want, got = expected["tables"].get(name), actual["tables"].get(name)
        if want is None or got is None:
            problems.append(f"table {name}: {'unexpected' if want is None else 'missing'}")
        elif want["rows"] != got["rows"]:
            problems.append(f"table {name}: {got['rows']} rows != {want['rows']}")
        elif want["sha256"] != got["sha256"]:
            problems.append(f"table {name}: content differs")
    return problems


class Compose:
    def __init__(self, project, compose_file, env_file=None):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
            raise OpsError("project must be a compose project name ([a-z0-9][a-z0-9_-]*)")
        self.project = project
        self.compose_file = Path(compose_file)
        self.base = ["docker", "compose", "-p", project, "-f", str(self.compose_file)]
        if env_file is not None:
            self.base += ["--env-file", str(env_file)]

    def __call__(self, *args, **kwargs):
        return run([*self.base, *args], **kwargs)

    def running(self, service):
        return bool(self("ps", "-q", "--status", "running", service).split())

    def service_image(self, service):
        config = json.loads(self("config", "--format", "json"))
        return config["services"][service]["image"]

    def psql(self, sql, database=DB_NAME):
        return self("exec", "-T", DB_SERVICE, "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-U", DB_USER,
                    "-d", database, "-At", "-F", "\t", "-c", sql)

    def db_state(self):
        revision = self.psql("SELECT CASE WHEN to_regclass('public.alembic_version') IS NULL THEN '' "
                             "ELSE (SELECT string_agg(version_num, ',') FROM alembic_version) END").strip()
        queries = [line for line in self.psql(TABLE_STATE_SQL).splitlines() if line]
        tables = parse_table_state(self.psql(" UNION ALL ".join(queries))) if queries else {}
        return {"alembic_revision": revision or None, "tables": tables}

    def volumes(self):
        """{logical name: docker volume name} of this project's compose volumes."""
        output = run(["docker", "volume", "ls", "--filter", f"label={PROJECT_LABEL}={self.project}",
                      "--format", "{{.Name}}\t{{.Label \"" + VOLUME_LABEL + "\"}}"])
        found = {}
        for line in output.splitlines():
            name, _, logical = line.partition("\t")
            if logical:
                found[logical] = name
        return found

    def create_volume(self, logical):
        """Create a volume compose will adopt as PROJECT's `logical` volume."""
        name = f"{self.project}_{logical}"
        run(["docker", "volume", "create", "--label", f"{PROJECT_LABEL}={self.project}",
             "--label", f"{VOLUME_LABEL}={logical}", name])
        return name


def helper(image, volume, script, read_only=True, stdin=None, stdout=None):
    """Run a shell script in a throwaway container with `volume` at /data (no network)."""
    mount = f"{volume}:/data" + (":ro" if read_only else "")
    interactive = ["-i"] if stdin is not None else []
    return run(["docker", "run", "--rm", *interactive, "--network", "none", "--entrypoint", "sh",
                "-v", mount, image, "-c", script], stdin=stdin, stdout=stdout)


def volume_listing(image, volume):
    """{relative path: sha256} for every regular file in a volume."""
    output = helper(image, volume, "cd /data && find . -type f -exec sha256sum {} +")
    listing = {}
    for line in output.splitlines():
        digest, _, path = line.partition("  ")
        listing[path.removeprefix("./")] = "sha256:" + digest
    return listing


def git_commit(directory):
    try:
        return run(["git", "-C", str(directory), "rev-parse", "HEAD"]).strip()
    except (OpsError, OSError):
        return None
