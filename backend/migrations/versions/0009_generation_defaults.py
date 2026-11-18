"""Generation defaults: each model revision records the model's own sampling recommendation.

Curated demo revisions get the Qwen3 card's non-thinking values (chat sessions disable thinking;
the card prescribes 0.7/0.8/20/0 there, unlike generation_config.json's 0.6/0.95/20). Discovered
records get theirs at import time. Chat sessions use these instead of one fixed preset.
"""
import json

from alembic import op

revision = "0009_generation_defaults"
down_revision = "0008_model_discovery"
branch_labels = None
depends_on = None

QWEN3_NON_THINKING = {
    "temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0,
    "source": "https://huggingface.co/Qwen/Qwen3-8B#best-practices",
}


def upgrade():
    op.execute("""ALTER TABLE model_revisions
      ADD COLUMN generation_defaults jsonb
      CHECK (generation_defaults IS NULL OR jsonb_typeof(generation_defaults) = 'object')""")
    op.execute("ALTER TABLE model_revisions DISABLE TRIGGER model_revision_immutable")
    op.get_bind().exec_driver_sql(
        "UPDATE model_revisions SET generation_defaults=%(defaults)s::jsonb WHERE origin='curated'",
        {"defaults": json.dumps(QWEN3_NON_THINKING)})
    op.execute("ALTER TABLE model_revisions ENABLE TRIGGER model_revision_immutable")


def downgrade():
    op.execute("ALTER TABLE model_revisions DROP COLUMN generation_defaults")
