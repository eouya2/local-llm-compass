"""Serialize runner revocation with lease admission and renewal."""
from alembic import op

revision = "0004_runner_lease_gate"
down_revision = "0003_candidate_json_types"
branch_labels = None
depends_on = None


def replace_guards(runner_lock, lease_locks):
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
""" + runner_lock + r"""
  PERFORM 1 FROM jobs WHERE id = NEW.job_id FOR UPDATE;
  IF NEW.expires_at <= clock_timestamp() OR NOT EXISTS (
    SELECT 1 FROM jobs j JOIN runners r ON r.host_id = j.host_id
    JOIN consents c ON c.id = j.consent_id JOIN installation_plans p ON p.id = j.plan_id
    JOIN users u ON u.id = j.owner_id
    WHERE j.id = NEW.job_id AND r.id = NEW.runner_id AND r.state = 'active'
      AND j.status IN ('queued','running') AND NOT j.cancel_requested
      AND c.status = 'active' AND c.expires_at > clock_timestamp() AND p.expires_at > clock_timestamp()
      AND u.deactivated_at IS NULL
  ) THEN
    RAISE EXCEPTION 'invalid lease binding or gate' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION revoke_runner() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.state = 'revoked' THEN
    UPDATE credentials SET revoked_at = clock_timestamp() WHERE runner_id = NEW.id AND revoked_at IS NULL;
""" + lease_locks + r"""
    UPDATE jobs SET cancel_requested = true WHERE id IN (SELECT job_id FROM leases WHERE runner_id = NEW.id AND released_at IS NULL)
      AND status IN ('queued','running');
    UPDATE leases SET released_at = clock_timestamp() WHERE runner_id = NEW.id AND released_at IS NULL;
  END IF;
  RETURN NULL;
END $$;
""")


def upgrade():
    replace_guards(
        # Write the runner tuple, not just a SHARE lock: a revoker with an older
        # REPEATABLE READ snapshot must serialization-fail, not miss this lease.
        # Renewals already own their lease row and must not lock the runner.
        """
  IF TG_OP = 'INSERT' THEN
    UPDATE runners SET state = state WHERE id = NEW.runner_id AND state = 'active';
  END IF;
""",
        # An UPDATE's row lock precedes its BEFORE ROW trigger. Follow renewal's
        # lease -> job order, rather than holding a job while waiting on a lease.
        """
    PERFORM 1 FROM leases WHERE runner_id = NEW.id AND released_at IS NULL
      ORDER BY job_id, id FOR UPDATE;
""",
    )


def downgrade():
    # Restore the original function bodies, without rewriting stored history.
    replace_guards("", "")
