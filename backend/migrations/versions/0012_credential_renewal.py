"""Allow authenticated activity to extend live access credentials, never revive them."""
from alembic import op

revision = "0012_credential_renewal"
down_revision = "0011_dataset_formats"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE OR REPLACE FUNCTION guard_credential_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (to_jsonb(NEW) - ARRAY['consumed_at','revoked_at','expires_at']) IS DISTINCT FROM
       (to_jsonb(OLD) - ARRAY['consumed_at','revoked_at','expires_at'])
    OR (OLD.consumed_at IS NOT NULL AND NEW.consumed_at IS DISTINCT FROM OLD.consumed_at)
    OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at) THEN
    RAISE EXCEPTION 'immutable credential binding or consumption' USING ERRCODE = '23514';
  END IF;
  IF NEW.expires_at IS DISTINCT FROM OLD.expires_at AND
    (OLD.purpose <> 'access' OR OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NOT NULL
     OR OLD.expires_at <= clock_timestamp() OR NEW.expires_at <= OLD.expires_at) THEN
    RAISE EXCEPTION 'only live access credentials may extend their expiry' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;""")


def downgrade():
    op.execute("""CREATE OR REPLACE FUNCTION guard_credential_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (to_jsonb(NEW) - ARRAY['consumed_at','revoked_at']) IS DISTINCT FROM
       (to_jsonb(OLD) - ARRAY['consumed_at','revoked_at'])
    OR (OLD.consumed_at IS NOT NULL AND NEW.consumed_at IS DISTINCT FROM OLD.consumed_at)
    OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at) THEN
    RAISE EXCEPTION 'immutable credential binding or consumption' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;""")
