"""Preserve conditional support evidence without changing execution validation."""
from alembic import op

revision = "0002_conditional_evidence"
down_revision = "0001_core"
branch_labels = None
depends_on = None


def replace_check(values):
    op.drop_constraint("support_evidence_verdict_check", "support_evidence", type_="check")
    op.create_check_constraint("support_evidence_verdict_check", "support_evidence", f"verdict IN ({values})")


def upgrade():
    replace_check("'supported','conditional','unsupported','unknown'")


def downgrade():
    # Existing conditional rows make PostgreSQL reject this change. Never coerce/delete evidence.
    replace_check("'supported','unsupported','unknown'")
