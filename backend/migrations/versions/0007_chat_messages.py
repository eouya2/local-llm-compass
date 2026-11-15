"""Chat sessions: chat-mode job input and the per-job message table.

A chat job keeps the model loaded on the runner; the owner posts user messages and the leased
runner posts one reply per message. Message content is owner data like the job input: it lives
only in this table (never in logs, events or audit) and is deleted with its job.
"""
from alembic import op

revision = "0007_chat_messages"
down_revision = "0006_lease_outlives_consent"
branch_labels = None
depends_on = None

SINGLE_INPUT = """jsonb_typeof(input) = 'object' AND jsonb_typeof(input->'prompt') = 'string'
    AND jsonb_typeof(input->'max_tokens') = 'number'
  THEN (input - 'prompt' - 'max_tokens') = '{}'::jsonb
    AND char_length(input->>'prompt') BETWEEN 1 AND 4096 AND input->>'prompt' ~ '[^[:space:]]'
    AND (input->>'max_tokens')::numeric BETWEEN 1 AND 1024 AND (input->>'max_tokens')::numeric % 1 = 0"""

# Chat: the single-mode fields plus mode='chat' and an integral idle timeout of 60..3600 seconds.
CHAT_INPUT = """jsonb_typeof(input) = 'object' AND jsonb_typeof(input->'prompt') = 'string'
    AND jsonb_typeof(input->'max_tokens') = 'number' AND input->>'mode' = 'chat'
    AND jsonb_typeof(input->'idle_timeout_seconds') = 'number'
  THEN (input - 'prompt' - 'max_tokens' - 'mode' - 'idle_timeout_seconds') = '{}'::jsonb
    AND char_length(input->>'prompt') BETWEEN 1 AND 4096 AND input->>'prompt' ~ '[^[:space:]]'
    AND (input->>'max_tokens')::numeric BETWEEN 1 AND 1024 AND (input->>'max_tokens')::numeric % 1 = 0
    AND (input->>'idle_timeout_seconds')::numeric BETWEEN 60 AND 3600
    AND (input->>'idle_timeout_seconds')::numeric % 1 = 0"""


def input_shape(*shapes):
    branches = " ".join("WHEN " + shape for shape in shapes)
    op.execute("ALTER TABLE jobs DROP CONSTRAINT ck_jobs_input_shape")
    op.execute(f"""ALTER TABLE jobs ADD CONSTRAINT ck_jobs_input_shape
  CHECK (input IS NULL OR CASE {branches} ELSE false END)""")


SQL = r"""
CREATE TABLE chat_messages (
  id compass_id PRIMARY KEY,
  job_id compass_id NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  seq bigint GENERATED ALWAYS AS IDENTITY,
  role text NOT NULL CHECK (role IN ('user','assistant')),
  content text NOT NULL,
  status text NOT NULL CHECK (status IN ('pending','answered','failed')),
  reply_to compass_id,
  max_tokens integer CHECK (max_tokens BETWEEN 1 AND 1024),
  performance jsonb CHECK (performance IS NULL OR jsonb_typeof(performance) = 'object'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (job_id, id),
  FOREIGN KEY (job_id, reply_to) REFERENCES chat_messages(job_id, id) ON DELETE CASCADE,
  CHECK ((role = 'user' AND reply_to IS NULL AND max_tokens IS NOT NULL AND performance IS NULL
          AND char_length(content) BETWEEN 1 AND 8000)
      OR (role = 'assistant' AND reply_to IS NOT NULL AND max_tokens IS NULL AND status <> 'pending'
          AND char_length(content) <= 32000))
);
CREATE INDEX ix_chat_messages_job_seq ON chat_messages(job_id, seq);
CREATE UNIQUE INDEX uq_chat_messages_one_reply ON chat_messages(job_id, reply_to) WHERE reply_to IS NOT NULL;

CREATE FUNCTION guard_chat_message() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NOT EXISTS (SELECT 1 FROM jobs WHERE id = NEW.job_id AND input->>'mode' = 'chat')
      OR (NEW.role = 'user' AND NEW.status <> 'pending')
      OR (NEW.role = 'assistant' AND NOT EXISTS (SELECT 1 FROM chat_messages
        WHERE job_id = NEW.job_id AND id = NEW.reply_to AND role = 'user')) THEN
      RAISE EXCEPTION 'invalid chat message' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
  END IF;
  -- Only a user message's answer state may change, once: pending -> answered | failed.
  IF (to_jsonb(NEW) - 'status') IS DISTINCT FROM (to_jsonb(OLD) - 'status')
    OR (NEW.status <> OLD.status AND (OLD.role <> 'user' OR OLD.status <> 'pending')) THEN
    RAISE EXCEPTION 'immutable chat message' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER chat_message_binding BEFORE INSERT OR UPDATE ON chat_messages
  FOR EACH ROW EXECUTE FUNCTION guard_chat_message();

-- The job's prompt is message #1, created with the job on every path (create and retry).
CREATE FUNCTION start_chat_session() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.input->>'mode' = 'chat' THEN
    INSERT INTO chat_messages(id,job_id,role,content,status,max_tokens)
    VALUES ('msg_' || replace(gen_random_uuid()::text, '-', ''), NEW.id, 'user', NEW.input->>'prompt',
            'pending', (NEW.input->>'max_tokens')::integer);
  END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER chat_session_start AFTER INSERT ON jobs FOR EACH ROW EXECUTE FUNCTION start_chat_session();
"""


def upgrade():
    # Chat first: a chat input also satisfies the single-mode WHEN, whose THEN would reject it.
    input_shape(CHAT_INPUT, SINGLE_INPUT)
    op.execute(SQL)


def downgrade():
    op.execute("""
DROP TRIGGER chat_session_start ON jobs;
DROP FUNCTION start_chat_session();
DROP TABLE chat_messages;
DROP FUNCTION guard_chat_message();
""")
    # Fails (23514) while chat-mode jobs exist rather than silently rewriting stored inputs.
    input_shape(SINGLE_INPUT)
