"""Server-stored adapter files: a runner uploads them under its live lease before the result."""
from alembic import op

revision = "0013_artifact_uploads"
down_revision = "0012_credential_renewal"
branch_labels = None
depends_on = None


def upgrade():
    # artifacts rows need job_results (the terminal result), so the uploads that precede it live
    # in their own immutable table. Bytes are on the private artifact volume, keyed by job and id.
    op.execute(r"""CREATE TABLE artifact_uploads (
      artifact_id compass_id PRIMARY KEY,
      job_id compass_id NOT NULL REFERENCES jobs(id),
      lease_id compass_id NOT NULL,
      file_name compass_text NOT NULL CHECK (file_name ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$'),
      checksum compass_digest NOT NULL,
      size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
      media_type compass_text NOT NULL,
      uploaded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      UNIQUE (job_id, file_name),
      FOREIGN KEY (lease_id, job_id) REFERENCES leases(id, job_id)
    );
    CREATE TRIGGER history_immutable BEFORE UPDATE OR DELETE ON artifact_uploads
      FOR EACH ROW EXECUTE FUNCTION reject_history_change();
    CREATE FUNCTION guard_adapter_artifact() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.kind = 'adapter' AND NOT EXISTS (SELECT 1 FROM artifact_uploads u
          WHERE u.artifact_id=NEW.id AND u.job_id=NEW.job_id AND u.checksum=NEW.checksum
            AND u.size_bytes=NEW.size_bytes AND u.media_type=NEW.media_type) THEN
        RAISE EXCEPTION 'adapter artifact was not uploaded' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER adapter_artifact_upload BEFORE INSERT ON artifacts
      FOR EACH ROW EXECUTE FUNCTION guard_adapter_artifact();""")


def downgrade():
    op.execute("""DROP TRIGGER adapter_artifact_upload ON artifacts;
    DROP FUNCTION guard_adapter_artifact();
    DROP TABLE artifact_uploads;""")
