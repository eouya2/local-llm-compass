"""Require JSON numbers as well as the existing positive-integer candidate checks."""
from alembic import op

revision = "0003_candidate_json_types"
down_revision = "0002_conditional_evidence"
branch_labels = None
depends_on = None


def upgrade():
    # PostgreSQL validates existing rows too. Fail without coercing immutable history.
    op.create_check_constraint(
        "ck_candidate_json_number_types", "candidates",
        "jsonb_typeof(configuration->'context_length') IS NOT DISTINCT FROM 'number' "
        "AND jsonb_typeof(configuration->'batch_size') IS NOT DISTINCT FROM 'number'",
    )


def downgrade():
    op.drop_constraint("ck_candidate_json_number_types", "candidates", type_="check")
