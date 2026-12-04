"""Chat with a trained adapter: a chat input may name the finished training job whose adapter it loads.

The reference is plain owner input like the prompt. Job creation checks that it names the owner's own
finished MLX training job on the same model snapshot; the runner receives the adapter's pinned files
through its lease.
"""
from alembic import op

revision = "0015_adapter_chat"
down_revision = "0014_model_file_sets"
branch_labels = None
depends_on = None

SINGLE_INPUT = """jsonb_typeof(input) = 'object' AND jsonb_typeof(input->'prompt') = 'string'
    AND jsonb_typeof(input->'max_tokens') = 'number'
  THEN (input - 'prompt' - 'max_tokens') = '{}'::jsonb
    AND char_length(input->>'prompt') BETWEEN 1 AND 4096 AND input->>'prompt' ~ '[^[:space:]]'
    AND (input->>'max_tokens')::numeric BETWEEN 1 AND 1024 AND (input->>'max_tokens')::numeric % 1 = 0"""

CHAT_FIELDS = """char_length(input->>'prompt') BETWEEN 1 AND 4096 AND input->>'prompt' ~ '[^[:space:]]'
    AND (input->>'max_tokens')::numeric BETWEEN 1 AND 1024 AND (input->>'max_tokens')::numeric % 1 = 0
    AND (input->>'idle_timeout_seconds')::numeric BETWEEN 60 AND 3600
    AND (input->>'idle_timeout_seconds')::numeric % 1 = 0"""

CHAT_WHEN = """jsonb_typeof(input) = 'object' AND jsonb_typeof(input->'prompt') = 'string'
    AND jsonb_typeof(input->'max_tokens') = 'number' AND input->>'mode' = 'chat'
    AND jsonb_typeof(input->'idle_timeout_seconds') = 'number'"""

CHAT_INPUT = f"""{CHAT_WHEN}
  THEN (input - 'prompt' - 'max_tokens' - 'mode' - 'idle_timeout_seconds') = '{{}}'::jsonb
    AND {CHAT_FIELDS}"""

# Chat plus adapter_job_id, a public id (the same shape compass_id enforces on jobs.id).
ADAPTER_CHAT_INPUT = f"""{CHAT_WHEN} AND input ? 'adapter_job_id'
  THEN (input - 'prompt' - 'max_tokens' - 'mode' - 'idle_timeout_seconds' - 'adapter_job_id') = '{{}}'::jsonb
    AND jsonb_typeof(input->'adapter_job_id') = 'string'
    AND input->>'adapter_job_id' ~ '^[A-Za-z0-9][A-Za-z0-9_-]{{0,127}}$'
    AND {CHAT_FIELDS}"""


def input_shape(*shapes):
    branches = " ".join("WHEN " + shape for shape in shapes)
    op.execute("ALTER TABLE jobs DROP CONSTRAINT ck_jobs_input_shape")
    op.execute(f"""ALTER TABLE jobs ADD CONSTRAINT ck_jobs_input_shape
  CHECK (input IS NULL OR CASE {branches} ELSE false END)""")


def upgrade():
    # Most specific first: an adapter chat input also satisfies the chat WHEN, whose THEN would reject it.
    input_shape(ADAPTER_CHAT_INPUT, CHAT_INPUT, SINGLE_INPUT)


def downgrade():
    # Fails (23514) while adapter chat jobs exist rather than silently rewriting stored inputs.
    input_shape(CHAT_INPUT, SINGLE_INPUT)
