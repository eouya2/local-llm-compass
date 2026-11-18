"""Pinned dataset bytes and structured before/after training results."""
from alembic import op

revision = "0010_training"
down_revision = "0009_generation_defaults"
branch_labels = None
depends_on = None


def upgrade():
    # Existing history remains unchanged. New runner training admission requires the snapshot;
    # the generic job/history triggers already make both new columns immutable.
    op.execute("""ALTER TABLE jobs ADD COLUMN dataset_manifest jsonb
      CHECK (dataset_manifest IS NULL OR (jsonb_typeof(dataset_manifest)='object'
        AND configuration->>'workload' IN ('lora','qlora')));
    ALTER TABLE job_results ADD COLUMN training_metrics jsonb
      CHECK (training_metrics IS NULL OR jsonb_typeof(training_metrics)='object');
    CREATE FUNCTION guard_training_result() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.training_metrics IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM jobs WHERE id=NEW.job_id
          AND configuration->>'workload'=NEW.training_metrics->>'workload'
          AND configuration->>'workload' IN ('lora','qlora')) THEN
        RAISE EXCEPTION 'training result workload mismatch' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER training_result_binding BEFORE INSERT ON job_results
      FOR EACH ROW EXECUTE FUNCTION guard_training_result();""")


def downgrade():
    op.execute("""DROP TRIGGER training_result_binding ON job_results;
    DROP FUNCTION guard_training_result();
    ALTER TABLE job_results DROP COLUMN training_metrics;
    ALTER TABLE jobs DROP COLUMN dataset_manifest;""")
