"""Fixed HW-04 runtime profile table, selected only by exact HW-01 platform values."""
import json

from jsonschema import Draft202012Validator, FormatChecker

from contract import ROOT
import models as m

VENDOR = ROOT / "vendor/runtime-profiles"


def lease_runtime(profile):
    """The D5 Lease.runtime object, copied from one profile without defaults or guesses."""
    runtime, artifact = profile["runtime"], profile["artifact"]
    return m.LeaseRuntime.model_validate({
        "profile_id": profile["id"], "name": runtime["name"], "version": runtime["version"],
        "backend": runtime["backend"], "source": artifact["source"], "checksum": artifact["checksum"],
        "download_bytes": artifact["download_bytes"], "installed_bytes": artifact["installed_bytes"],
        "format": artifact["format"], "entrypoint": profile["entrypoint"],
        "source_revision": runtime["source_revision"], "license": profile["license"]["spdx_id"],
    }).model_dump()


def load(table=None):
    """Validate the pinned table; an invalid or ambiguous table stops the import (fail closed)."""
    schema = json.loads((VENDOR / "runtime-profiles.schema.json").read_text(encoding="utf-8"))
    if table is None:
        table = json.loads((VENDOR / "runtime-profiles.json").read_text(encoding="utf-8"))
    if any(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(table)):
        raise ValueError("Runtime profile table does not match its schema")
    selected = {}
    for profile in table["profiles"]:
        platform = (profile["platform"]["os"], profile["platform"]["architecture"])
        if platform in selected:
            raise ValueError("Runtime profile table maps one platform to several profiles")
        selected[platform] = lease_runtime(profile)
    return selected


TABLE = json.loads((VENDOR / "runtime-profiles.json").read_text(encoding="utf-8"))
PROFILES = load(TABLE)
DESCRIPTIONS = {profile["id"]: profile["description"] for profile in TABLE["profiles"]}


def select_runtime(report):
    """Exact system.os/system.architecture match from a stored HW-01 report, else None."""
    try:
        platform = (report["system"]["os"]["value"], report["system"]["architecture"]["value"])
    except (KeyError, TypeError):
        return None
    if not all(isinstance(value, str) for value in platform):
        return None
    runtime = PROFILES.get(platform)
    return None if runtime is None else dict(runtime)
