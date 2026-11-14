"""Inference input, dispatched runtime snapshot, runner log provenance and cancel-aware renewal."""
from alembic import op

revision = "0005_job_dispatch"
down_revision = "0004_runner_lease_gate"
branch_labels = None
depends_on = None


def guard_lease(renewal_gate):
    # Same body as 0004 except the admission gate, so lock order is unchanged.
    op.execute(r"""
CREATE OR REPLACE FUNCTION guard_lease() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF (to_jsonb(NEW) - ARRAY['expires_at','released_at']) IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['expires_at','released_at'])
      OR (OLD.released_at IS NOT NULL AND to_jsonb(NEW) IS DISTINCT FROM to_jsonb(OLD))
      OR NEW.expires_at < OLD.expires_at THEN
      RAISE EXCEPTION 'immutable lease binding' USING ERRCODE = '23514';
    END IF;
    IF NEW.released_at IS NOT NULL THEN RETURN NEW; END IF;
    IF OLD.expires_at <= clock_timestamp() THEN
      RAISE EXCEPTION 'expired lease' USING ERRCODE = '23514';
    END IF;
  END IF;

  IF TG_OP = 'INSERT' THEN
    UPDATE runners SET state = state WHERE id = NEW.runner_id AND state = 'active';
  END IF;

  PERFORM 1 FROM jobs WHERE id = NEW.job_id FOR UPDATE;
  IF NEW.expires_at <= clock_timestamp() OR NOT EXISTS (
    SELECT 1 FROM jobs j JOIN runners r ON r.host_id = j.host_id
    JOIN consents c ON c.id = j.consent_id JOIN installation_plans p ON p.id = j.plan_id
    JOIN users u ON u.id = j.owner_id
    WHERE j.id = NEW.job_id AND r.id = NEW.runner_id AND r.state = 'active'
      AND j.status IN ('queued','running') AND u.deactivated_at IS NULL
      AND """ + renewal_gate + r"""
  ) THEN
    RAISE EXCEPTION 'invalid lease binding or gate' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;
""")


ADMISSION = """NOT j.cancel_requested
      AND c.status = 'active' AND c.expires_at > clock_timestamp() AND p.expires_at > clock_timestamp()"""

SQL = r"""
ALTER TABLE jobs ADD COLUMN input jsonb CONSTRAINT ck_jobs_input_shape CHECK (input IS NULL OR CASE
  WHEN jsonb_typeof(input) = 'object' AND jsonb_typeof(input->'prompt') = 'string'
    AND jsonb_typeof(input->'max_tokens') = 'number'
  THEN (input - 'prompt' - 'max_tokens') = '{}'::jsonb
    AND char_length(input->>'prompt') BETWEEN 1 AND 4096 AND input->>'prompt' ~ '[^[:space:]]'
    AND (input->>'max_tokens')::numeric BETWEEN 1 AND 1024 AND (input->>'max_tokens')::numeric % 1 = 0
  ELSE false END);

CREATE FUNCTION guard_job_input() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  -- New work only: an inference job is not runnable without its stored input.
  IF (NEW.configuration->>'workload' = 'inference') IS DISTINCT FROM (NEW.input IS NOT NULL) THEN
    RAISE EXCEPTION 'job input does not match its workload' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER job_input BEFORE INSERT ON jobs FOR EACH ROW EXECUTE FUNCTION guard_job_input();

ALTER TABLE leases ADD COLUMN runtime jsonb
  CONSTRAINT ck_leases_runtime_object CHECK (runtime IS NULL OR jsonb_typeof(runtime) = 'object');

ALTER TABLE job_logs ADD COLUMN lease_id compass_id;
ALTER TABLE job_logs ADD CONSTRAINT fk_job_logs_lease FOREIGN KEY (lease_id, job_id) REFERENCES leases(id, job_id);
ALTER TABLE job_logs ADD CONSTRAINT ck_job_logs_message_length CHECK (char_length(redacted_message) <= 4096);
"""


def upgrade():
    op.execute(SQL)
    # A cancel-requested (or consent-revoked) job keeps a renewable lease so the
    # runner can learn about the stop and confirm it. New leases still need the full gate.
    guard_lease("((TG_OP = 'UPDATE' AND j.cancel_requested) OR (" + ADMISSION + "))")


def downgrade():
    guard_lease(ADMISSION)
    op.execute("""
ALTER TABLE job_logs DROP CONSTRAINT ck_job_logs_message_length;
ALTER TABLE job_logs DROP CONSTRAINT fk_job_logs_lease;
ALTER TABLE job_logs DROP COLUMN lease_id;
ALTER TABLE leases DROP COLUMN runtime;
DROP TRIGGER job_input ON jobs;
DROP FUNCTION guard_job_input();
ALTER TABLE jobs DROP COLUMN input;
""")
