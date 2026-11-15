"""Distinguish JSONL text rows from chat-message training rows without rewriting history."""
from alembic import op

revision = "0011_dataset_formats"
down_revision = "0010_training"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""ALTER TABLE dataset_revisions DROP CONSTRAINT dataset_revisions_format_check;
    ALTER TABLE dataset_revisions ADD CONSTRAINT dataset_revisions_format_check
      CHECK (format IN ('jsonl-text-v1','jsonl-chat-v1'));""")


def downgrade():
    # Existing chat history must never be silently relabelled as text. PostgreSQL refuses
    # the downgrade while chat revisions remain, rather than corrupting their snapshots.
    op.execute("""ALTER TABLE dataset_revisions DROP CONSTRAINT dataset_revisions_format_check;
    ALTER TABLE dataset_revisions ADD CONSTRAINT dataset_revisions_format_check
      CHECK (format = 'jsonl-text-v1');""")
