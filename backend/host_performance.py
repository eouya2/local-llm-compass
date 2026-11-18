"""Read-time `observed_performance` for recommendation candidates, from the host's own job logs.

The agent uploads one fixed-format `Performance:` log line per measured run (agent README, HW-04):
space-separated `key=value` pairs, `unknown` for a value the runtime did not report. This annotation
is computed on every read; it is never stored in the recommendation snapshot, digests or ranking.
"""
import math
from typing import get_args

import catalog as c
from capabilities import utc
import models as m

PREFIX = "Performance: "
BACKENDS = frozenset(get_args(m.RuntimeBackend))


def rate(value):
    """A finite, positive tok/s figure, else None (`unknown`, absent or malformed)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def parse_performance(message):
    """(backend, generation tok/s, prompt tok/s | None) of a `Performance:` line, else None."""
    if not message.startswith(PREFIX):
        return None
    pairs = dict(token.split("=", 1) for token in message[len(PREFIX):].split() if "=" in token)
    backend = pairs.get("backend")
    generation = rate(pairs.get("generation_tokens_per_second"))
    if backend not in BACKENDS or generation is None:
        return None
    return backend, generation, rate(pairs.get("prompt_tokens_per_second"))


def candidate_key(candidate):
    configuration = candidate["configuration"]
    return (configuration["model_id"], configuration["model_revision"], candidate["runtime"]["backend"],
            configuration["context_length"])


def observations(connection, owner_id, host_id, model_ids):
    """Latest measurement per (model, revision, runtime backend, context) on this host.

    Eligible: succeeded jobs, and chat sessions the owner ended (cancelled) that still logged a
    measurement. Single-mode cancelled/failed/timed-out jobs never count.
    """
    rows = c.execute(connection, """SELECT j.id AS job_id,j.configuration,r.created_at,l.redacted_message
        FROM jobs j JOIN job_results r ON r.job_id=j.id
        JOIN job_logs l ON l.job_id=j.id AND l.redacted_message LIKE 'Performance: %'
        WHERE j.host_id=:host AND j.owner_id=:owner AND j.configuration->>'model_id' = ANY(:models)
          AND (r.status='succeeded' OR (r.status='cancelled' AND j.input->>'mode'='chat'))
        ORDER BY r.created_at DESC,j.id DESC,l.sequence DESC""",
        host=host_id, owner=owner_id, models=list(model_ids)).mappings()
    found = {}
    for row in rows:
        parsed = parse_performance(row["redacted_message"])
        configuration = row["configuration"]
        if parsed is None or not isinstance(configuration.get("context_length"), int):
            continue
        backend, generation, prompt = parsed
        key = (configuration.get("model_id"), configuration.get("model_revision"), backend,
               configuration["context_length"])
        found.setdefault(key, {"generation_tokens_per_second": generation, "prompt_tokens_per_second": prompt,
                               "job_id": row["job_id"], "measured_at": utc(row["created_at"])})
    return found


def annotate(connection, owner_id, host_id, response):
    """Set every candidate's `observed_performance` (null without a host or a matching run)."""
    candidates = response["candidates"]
    found = {}
    if host_id is not None and candidates:
        found = observations(connection, owner_id, host_id,
                             {candidate["configuration"]["model_id"] for candidate in candidates})
    for candidate in candidates:
        candidate["observed_performance"] = found.get(candidate_key(candidate))
    return response


def without_observations(response):
    """The response as stored in the decision snapshot: no read-time annotation."""
    return response | {"candidates": [{key: value for key, value in candidate.items() if key != "observed_performance"}
                                      for candidate in response["candidates"]]}
