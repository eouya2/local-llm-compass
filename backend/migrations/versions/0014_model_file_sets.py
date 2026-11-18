"""Allow pinned multi-file GGUF and explicit snapshot manifests without changing stored revisions."""
from alembic import op

revision = "0014_model_file_sets"
down_revision = "0013_artifact_uploads"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""ALTER TABLE model_revisions DROP CONSTRAINT ck_model_revisions_files;
    ALTER TABLE model_revisions ADD CONSTRAINT ck_model_revisions_files CHECK (
      files IS NULL OR (format IN ('gguf','mlx','safetensors-snapshot')
        AND jsonb_array_length(files) BETWEEN 1 AND 512));""")


def downgrade():
    # Older code cannot represent these rows. Refuse rather than delete or rewrite immutable history.
    op.execute("""DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM model_revisions WHERE files IS NOT NULL
          AND (origin <> 'discovered' OR format <> 'mlx')) THEN
        RAISE EXCEPTION 'model file sets require migration 0014; downgrade would lose immutable history';
      END IF;
    END $$;
    ALTER TABLE model_revisions DROP CONSTRAINT ck_model_revisions_files;
    ALTER TABLE model_revisions ADD CONSTRAINT ck_model_revisions_files
      CHECK (files IS NULL OR (origin = 'discovered' AND format = 'mlx'));""")
