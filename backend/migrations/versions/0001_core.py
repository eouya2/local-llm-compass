"""BE-02 review draft: owned resources, immutable references and execution history.

SQL is intentionally frozen here; later changes require a new revision.
"""
from alembic import op

revision = "0001_core"
down_revision = None
branch_labels = None
depends_on = None


SQL = r"""
CREATE DOMAIN compass_id AS varchar(128)
  CHECK (VALUE ~ '^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$');
CREATE DOMAIN compass_revision AS varchar(64)
  CHECK (VALUE ~ '^([a-f0-9]{40}|[a-f0-9]{64})$');
CREATE DOMAIN compass_digest AS varchar(71)
  CHECK (VALUE ~ '^sha256:[a-f0-9]{64}$');
CREATE DOMAIN compass_text AS text CHECK (VALUE ~ '[^[:space:]]');

CREATE TABLE users (
  id compass_id PRIMARY KEY,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  deactivated_at timestamptz
);
CREATE TABLE hosts (
  id compass_id PRIMARY KEY,
  owner_id compass_id NOT NULL REFERENCES users(id),
  name compass_text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (id, owner_id)
);
CREATE TABLE runners (
  id compass_id PRIMARY KEY,
  host_id compass_id NOT NULL REFERENCES hosts(id),
  kind text NOT NULL CHECK (kind IN ('agent','worker')),
  name compass_text NOT NULL,
  state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','active','offline','revoked')),
  last_seen_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (id, host_id)
);
CREATE TABLE credentials (
  id compass_id PRIMARY KEY,
  runner_id compass_id NOT NULL REFERENCES runners(id),
  purpose text NOT NULL CHECK (purpose IN ('enrollment','access')),
  secret_hash compass_digest NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL,
  consumed_at timestamptz,
  revoked_at timestamptz,
  CHECK (expires_at > created_at),
  CHECK (purpose = 'enrollment' OR consumed_at IS NULL)
);
CREATE TABLE diagnostics (
  id compass_id PRIMARY KEY,
  host_id compass_id NOT NULL,
  owner_id compass_id NOT NULL,
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','succeeded','failed','cancelled','timed_out')),
  error_code compass_text,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  FOREIGN KEY (host_id, owner_id) REFERENCES hosts(id, owner_id),
  UNIQUE (id, host_id, owner_id),
  CHECK ((status = 'failed') = (error_code IS NOT NULL))
);
CREATE TABLE capability_reports (
  id compass_id PRIMARY KEY,
  host_id compass_id NOT NULL,
  owner_id compass_id NOT NULL,
  diagnostic_id compass_id NOT NULL UNIQUE,
  runner_id compass_id NOT NULL,
  schema_version compass_text NOT NULL,
  report jsonb NOT NULL CHECK (jsonb_typeof(report) = 'object' AND coalesce(report->>'report_kind','') = 'observation'),
  received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  FOREIGN KEY (host_id, owner_id) REFERENCES hosts(id, owner_id),
  FOREIGN KEY (diagnostic_id, host_id, owner_id) REFERENCES diagnostics(id, host_id, owner_id),
  FOREIGN KEY (runner_id, host_id) REFERENCES runners(id, host_id),
  UNIQUE (id, host_id, owner_id)
);
CREATE TABLE hardware_snapshots (
  id compass_id PRIMARY KEY,
  owner_id compass_id NOT NULL REFERENCES users(id),
  manual jsonb NOT NULL CHECK (jsonb_typeof(manual) = 'object' AND coalesce(manual->>'provenance','') = 'user_report'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (id, owner_id)
);
CREATE TABLE licenses (
  id compass_text PRIMARY KEY,
  source compass_text NOT NULL CHECK (source ~ '^https://[^[:space:]]+$')
);
CREATE TABLE models (
  id compass_id PRIMARY KEY
);
CREATE TABLE model_revisions (
  model_id compass_id NOT NULL REFERENCES models(id),
  revision compass_revision NOT NULL,
  license_id compass_text NOT NULL REFERENCES licenses(id),
  source compass_text NOT NULL CHECK (source ~ '^https://[^[:space:]]+$'),
  checksum compass_digest NOT NULL,
  format compass_text NOT NULL,
  quantization compass_text,
  size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
  gated boolean NOT NULL,
  access_conditions compass_text,
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (model_id, revision)
);
CREATE TABLE support_evidence (
  id compass_id PRIMARY KEY,
  model_id compass_id NOT NULL,
  model_revision compass_revision NOT NULL,
  source compass_text NOT NULL CHECK (source ~ '^https://[^[:space:]]+$'),
  checked_at timestamptz NOT NULL,
  workload text NOT NULL CHECK (workload IN ('inference','lora','qlora')),
  verdict text NOT NULL CHECK (verdict IN ('supported','unsupported','unknown')),
  explanation compass_text NOT NULL,
  FOREIGN KEY (model_id, model_revision) REFERENCES model_revisions(model_id, revision)
);
CREATE TABLE datasets (
  id compass_id PRIMARY KEY,
  owner_id compass_id REFERENCES users(id),
  visibility text NOT NULL CHECK (visibility IN ('private','public_example')),
  CHECK ((visibility = 'private') = (owner_id IS NOT NULL))
);
CREATE TABLE dataset_revisions (
  dataset_id compass_id NOT NULL REFERENCES datasets(id),
  revision compass_revision NOT NULL,
  format text NOT NULL CHECK (format = 'jsonl-text-v1'),
  checksum compass_digest NOT NULL,
  license_id compass_text NOT NULL REFERENCES licenses(id),
  source compass_text NOT NULL CHECK (source ~ '^https://[^[:space:]]+$'),
  split text NOT NULL CHECK (split IN ('train','validation','test')),
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (dataset_id, revision)
);
CREATE TABLE recommendations (
  id compass_id PRIMARY KEY,
  owner_id compass_id NOT NULL REFERENCES users(id),
  host_id compass_id,
  report_id compass_id,
  snapshot_id compass_id,
  dataset_id compass_id,
  dataset_revision compass_revision,
  workload text NOT NULL CHECK (workload IN ('inference','lora','qlora')),
  priority text NOT NULL CHECK (priority IN ('quality','speed','memory')),
  status text NOT NULL CHECK (status IN ('ready','needs_information','no_candidates')),
  algorithm_revision compass_revision NOT NULL,
  catalog_revision compass_revision NOT NULL,
  decision_snapshot jsonb NOT NULL CHECK (jsonb_typeof(decision_snapshot) = 'object'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (id, owner_id),
  FOREIGN KEY (report_id, host_id, owner_id) REFERENCES capability_reports(id, host_id, owner_id),
  FOREIGN KEY (snapshot_id, owner_id) REFERENCES hardware_snapshots(id, owner_id),
  FOREIGN KEY (dataset_id, dataset_revision) REFERENCES dataset_revisions(dataset_id, revision) MATCH FULL,
  CHECK ((snapshot_id IS NOT NULL AND host_id IS NULL AND report_id IS NULL)
    OR (snapshot_id IS NULL AND host_id IS NOT NULL AND report_id IS NOT NULL)),
  CHECK (workload <> 'inference' OR dataset_id IS NULL),
  CHECK (status <> 'ready' OR workload = 'inference' OR dataset_id IS NOT NULL)
);
CREATE TABLE candidates (
  recommendation_id compass_id NOT NULL REFERENCES recommendations(id),
  id compass_id NOT NULL,
  model_id compass_id NOT NULL,
  model_revision compass_revision NOT NULL,
  configuration jsonb NOT NULL CHECK (jsonb_typeof(configuration) = 'object'
    AND configuration ?& ARRAY['schema_version','backend','backend_version','model_id','model_revision','workload','context_length','batch_size','quantization']
    AND configuration->>'schema_version' = 'config-v1'
    AND configuration->>'model_id' = model_id AND configuration->>'model_revision' = model_revision),
  estimated_memory_bytes bigint CHECK (estimated_memory_bytes >= 0),
  confidence text NOT NULL CHECK (confidence IN ('high','medium','low','unknown')),
  reasons jsonb NOT NULL CHECK (jsonb_typeof(reasons) = 'array'),
  execution_validation text NOT NULL CHECK (execution_validation IN ('PASSED','FAILED','NOT_TESTED')),
  PRIMARY KEY (recommendation_id, id),
  FOREIGN KEY (model_id, model_revision) REFERENCES model_revisions(model_id, revision)
);
CREATE TABLE installation_plans (
  id compass_id PRIMARY KEY,
  owner_id compass_id NOT NULL,
  host_id compass_id NOT NULL,
  recommendation_id compass_id NOT NULL,
  candidate_id compass_id NOT NULL,
  version integer NOT NULL CHECK (version > 0),
  digest compass_digest NOT NULL,
  configuration jsonb NOT NULL CHECK (jsonb_typeof(configuration) = 'object'),
  changes jsonb NOT NULL CHECK (jsonb_typeof(changes) = 'array' AND jsonb_array_length(changes) > 0),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
  FOREIGN KEY (host_id, owner_id) REFERENCES hosts(id, owner_id),
  FOREIGN KEY (recommendation_id, owner_id) REFERENCES recommendations(id, owner_id),
  FOREIGN KEY (recommendation_id, candidate_id) REFERENCES candidates(recommendation_id, id),
  UNIQUE (id, version, digest, owner_id),
  UNIQUE (id, owner_id),
  UNIQUE (host_id, recommendation_id, candidate_id, version)
);
CREATE TABLE consents (
  id compass_id PRIMARY KEY,
  owner_id compass_id NOT NULL,
  plan_id compass_id NOT NULL,
  plan_version integer NOT NULL,
  plan_digest compass_digest NOT NULL,
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','revoked','expired','superseded')),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
  FOREIGN KEY (plan_id, plan_version, plan_digest, owner_id) REFERENCES installation_plans(id, version, digest, owner_id),
  UNIQUE (id, plan_id, owner_id)
);
CREATE TABLE jobs (
  id compass_id PRIMARY KEY,
  owner_id compass_id NOT NULL,
  host_id compass_id NOT NULL,
  recommendation_id compass_id NOT NULL,
  candidate_id compass_id NOT NULL,
  plan_id compass_id NOT NULL,
  consent_id compass_id NOT NULL,
  configuration jsonb NOT NULL CHECK (jsonb_typeof(configuration) = 'object'),
  dataset_id compass_id,
  dataset_revision compass_revision,
  retry_of_job_id compass_id REFERENCES jobs(id),
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','succeeded','failed','cancelled','timed_out')),
  cancel_requested boolean NOT NULL DEFAULT false,
  last_sequence bigint NOT NULL DEFAULT 0 CHECK (last_sequence >= 0),
  stopped_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  FOREIGN KEY (host_id, owner_id) REFERENCES hosts(id, owner_id),
  FOREIGN KEY (recommendation_id, candidate_id) REFERENCES candidates(recommendation_id, id),
  FOREIGN KEY (consent_id, plan_id, owner_id) REFERENCES consents(id, plan_id, owner_id),
  FOREIGN KEY (dataset_id, dataset_revision) REFERENCES dataset_revisions(dataset_id, revision) MATCH FULL,
  CHECK (retry_of_job_id IS DISTINCT FROM id),
  CHECK (stopped_at IS NULL OR status IN ('succeeded','failed','cancelled','timed_out'))
);
CREATE TABLE leases (
  id compass_id PRIMARY KEY,
  job_id compass_id NOT NULL REFERENCES jobs(id),
  runner_id compass_id NOT NULL REFERENCES runners(id),
  acquired_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL CHECK (expires_at > acquired_at),
  released_at timestamptz,
  UNIQUE (id, job_id)
);
CREATE UNIQUE INDEX uq_leases_active_job ON leases(job_id) WHERE released_at IS NULL;
CREATE TABLE job_events (
  job_id compass_id NOT NULL REFERENCES jobs(id),
  sequence bigint NOT NULL CHECK (sequence > 0),
  lease_id compass_id,
  status text NOT NULL CHECK (status IN ('queued','running','succeeded','failed','cancelled','timed_out')),
  progress integer CHECK (progress BETWEEN 0 AND 100),
  recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (job_id, sequence),
  FOREIGN KEY (lease_id, job_id) REFERENCES leases(id, job_id)
);
CREATE TABLE job_results (
  job_id compass_id PRIMARY KEY REFERENCES jobs(id),
  status text NOT NULL CHECK (status IN ('succeeded','failed','cancelled','timed_out')),
  execution_validation text NOT NULL CHECK (execution_validation IN ('PASSED','FAILED','NOT_TESTED')),
  failure_code compass_text,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE artifacts (
  id compass_id PRIMARY KEY,
  job_id compass_id NOT NULL REFERENCES job_results(job_id),
  kind text NOT NULL CHECK (kind IN ('adapter','output','metrics')),
  checksum compass_digest NOT NULL,
  size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
  media_type compass_text NOT NULL
);
CREATE TABLE job_logs (
  job_id compass_id NOT NULL REFERENCES jobs(id),
  id compass_id NOT NULL,
  sequence bigint NOT NULL CHECK (sequence > 0),
  level text NOT NULL CHECK (level IN ('info','warning','error')),
  redacted_message compass_text NOT NULL,
  recorded_at timestamptz NOT NULL,
  PRIMARY KEY (job_id, sequence),
  UNIQUE (job_id, id)
);
CREATE TABLE audit_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  owner_id compass_id NOT NULL REFERENCES users(id),
  action compass_text NOT NULL,
  resource_id compass_id NOT NULL,
  request_id uuid NOT NULL,
  recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE idempotency_records (
  principal_kind text NOT NULL CHECK (principal_kind IN ('user','runner')),
  principal_id compass_id NOT NULL,
  method text NOT NULL CHECK (method = 'POST'),
  path compass_text NOT NULL CHECK (path LIKE '/api/v1/%'),
  key varchar(128) NOT NULL CHECK (key ~ '^[A-Za-z0-9_-]{16,128}$'),
  payload_hash compass_digest NOT NULL,
  state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','complete')),
  http_status integer CHECK (http_status BETWEEN 200 AND 599),
  response_ciphertext bytea,
  key_version compass_text,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
  PRIMARY KEY (principal_kind, principal_id, method, path, key),
  CHECK ((state = 'pending' AND http_status IS NULL AND response_ciphertext IS NULL AND key_version IS NULL)
    OR (state = 'complete' AND http_status IS NOT NULL AND response_ciphertext IS NOT NULL AND key_version IS NOT NULL))
);

CREATE INDEX ix_hosts_owner_id ON hosts(owner_id, id);
CREATE INDEX ix_reports_host_received ON capability_reports(host_id, received_at DESC, id);
CREATE INDEX ix_jobs_owner_created ON jobs(owner_id, created_at DESC, id);
CREATE INDEX ix_jobs_host_queued ON jobs(host_id, created_at, id) WHERE status = 'queued';
CREATE UNIQUE INDEX uq_jobs_live_retry ON jobs(retry_of_job_id)
  WHERE retry_of_job_id IS NOT NULL AND status IN ('queued','running');
CREATE INDEX ix_models_active ON model_revisions(model_id, revision) WHERE active;
CREATE INDEX ix_datasets_owner ON datasets(owner_id, id);
CREATE INDEX ix_credentials_runner ON credentials(runner_id);
CREATE INDEX ix_leases_expiry ON leases(expires_at) WHERE released_at IS NULL;
CREATE INDEX ix_idempotency_expiry ON idempotency_records(expires_at);

CREATE FUNCTION reject_history_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'immutable history' USING ERRCODE = '23514';
END $$;

CREATE FUNCTION guard_catalog_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR (to_jsonb(NEW) - 'active') IS DISTINCT FROM (to_jsonb(OLD) - 'active') THEN
    RAISE EXCEPTION 'immutable revision' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION guard_owned_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.owner_id IS DISTINCT FROM OLD.owner_id THEN
    RAISE EXCEPTION 'immutable resource owner' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION guard_dataset_reference() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.dataset_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM datasets d WHERE d.id = NEW.dataset_id
      AND (d.visibility = 'public_example' OR d.owner_id = NEW.owner_id)
  ) THEN
    RAISE EXCEPTION 'dataset owner mismatch' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION guard_plan_binding() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM recommendations r JOIN candidates c ON c.recommendation_id = r.id
    WHERE r.id = NEW.recommendation_id AND c.id = NEW.candidate_id AND r.host_id = NEW.host_id
      AND r.owner_id = NEW.owner_id AND r.status = 'ready' AND c.configuration = NEW.configuration) THEN
    RAISE EXCEPTION 'plan snapshot mismatch' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION guard_job_insert() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p installation_plans; r recommendations; original jobs;
BEGIN
  SELECT * INTO p FROM installation_plans WHERE id = NEW.plan_id;
  SELECT * INTO r FROM recommendations WHERE id = NEW.recommendation_id;
  IF p.id IS NULL OR r.id IS NULL OR p.owner_id <> NEW.owner_id OR p.host_id <> NEW.host_id
    OR p.recommendation_id <> NEW.recommendation_id OR p.candidate_id <> NEW.candidate_id
    OR p.configuration <> NEW.configuration OR r.status <> 'ready'
    OR NEW.dataset_id IS DISTINCT FROM r.dataset_id OR NEW.dataset_revision IS DISTINCT FROM r.dataset_revision
    OR NEW.status <> 'queued' OR NEW.last_sequence <> 0 OR NEW.cancel_requested OR NEW.stopped_at IS NOT NULL THEN
    RAISE EXCEPTION 'job snapshot mismatch' USING ERRCODE = '23514';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM consents c JOIN users u ON u.id = c.owner_id
    WHERE c.id = NEW.consent_id AND c.plan_id = NEW.plan_id AND c.owner_id = NEW.owner_id
      AND c.status = 'active' AND c.expires_at > clock_timestamp() AND p.expires_at > clock_timestamp()
      AND u.deactivated_at IS NULL)
    OR NOT EXISTS (SELECT 1 FROM candidates c JOIN model_revisions m ON m.model_id = c.model_id AND m.revision = c.model_revision
      WHERE c.recommendation_id = NEW.recommendation_id AND c.id = NEW.candidate_id AND m.active)
    OR (NEW.dataset_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM dataset_revisions
      WHERE dataset_id = NEW.dataset_id AND revision = NEW.dataset_revision AND active)) THEN
    RAISE EXCEPTION 'inactive job gate' USING ERRCODE = '23514';
  END IF;
  IF NEW.retry_of_job_id IS NOT NULL THEN
    SELECT * INTO original FROM jobs WHERE id = NEW.retry_of_job_id FOR UPDATE;
    IF original.id IS NULL OR original.status NOT IN ('failed','cancelled','timed_out') OR original.stopped_at IS NULL
      OR (to_jsonb(NEW) - ARRAY['id','consent_id','retry_of_job_id','status','cancel_requested','last_sequence','stopped_at','created_at'])
       IS DISTINCT FROM (to_jsonb(original) - ARRAY['id','consent_id','retry_of_job_id','status','cancel_requested','last_sequence','stopped_at','created_at']) THEN
      RAISE EXCEPTION 'unsafe retry' USING ERRCODE = '23514';
    END IF;
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION guard_job_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (to_jsonb(NEW) - ARRAY['status','cancel_requested','last_sequence','stopped_at'])
    IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['status','cancel_requested','last_sequence','stopped_at'])
    OR (OLD.cancel_requested AND NOT NEW.cancel_requested) OR NEW.last_sequence < OLD.last_sequence
    OR (OLD.stopped_at IS NOT NULL AND NEW.stopped_at IS DISTINCT FROM OLD.stopped_at) THEN
    RAISE EXCEPTION 'immutable job snapshot' USING ERRCODE = '23514';
  END IF;
  IF NEW.status <> OLD.status AND NOT (
    (OLD.status = 'queued' AND NEW.status IN ('running','cancelled','timed_out'))
    OR (OLD.status = 'running' AND NEW.status IN ('succeeded','failed','cancelled','timed_out'))) THEN
    RAISE EXCEPTION 'invalid job transition' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION guard_consent_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (to_jsonb(NEW) - 'status') IS DISTINCT FROM (to_jsonb(OLD) - 'status')
    OR (NEW.status <> OLD.status AND OLD.status <> 'active') THEN
    RAISE EXCEPTION 'immutable consent or terminal state' USING ERRCODE = '23514';
  END IF;
  IF NEW.status <> 'active' THEN
    UPDATE jobs SET cancel_requested = true WHERE consent_id = NEW.id AND status IN ('queued','running');
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION guard_consent_insert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status <> 'active' OR NOT EXISTS (SELECT 1 FROM installation_plans p JOIN users u ON u.id = p.owner_id
    WHERE p.id = NEW.plan_id AND p.owner_id = NEW.owner_id AND u.deactivated_at IS NULL
      AND p.expires_at >= NEW.expires_at AND p.expires_at > clock_timestamp() AND NEW.expires_at > clock_timestamp()) THEN
    RAISE EXCEPTION 'invalid consent lifetime' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION guard_runner_binding() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND (NEW.id <> OLD.id OR NEW.host_id <> OLD.host_id OR NEW.kind <> OLD.kind
    OR (OLD.state = 'revoked' AND NEW.state <> 'revoked')) THEN
    RAISE EXCEPTION 'immutable runner scope' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION revoke_runner() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.state = 'revoked' THEN
    UPDATE credentials SET revoked_at = clock_timestamp() WHERE runner_id = NEW.id AND revoked_at IS NULL;
    UPDATE jobs SET cancel_requested = true WHERE id IN (SELECT job_id FROM leases WHERE runner_id = NEW.id AND released_at IS NULL)
      AND status IN ('queued','running');
    UPDATE leases SET released_at = clock_timestamp() WHERE runner_id = NEW.id AND released_at IS NULL;
  END IF;
  RETURN NULL;
END $$;

CREATE FUNCTION guard_credential_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (to_jsonb(NEW) - ARRAY['consumed_at','revoked_at']) IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['consumed_at','revoked_at'])
    OR (OLD.consumed_at IS NOT NULL AND NEW.consumed_at IS DISTINCT FROM OLD.consumed_at)
    OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at) THEN
    RAISE EXCEPTION 'immutable credential binding or consumption' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION guard_candidate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM recommendations WHERE id = NEW.recommendation_id AND workload = NEW.configuration->>'workload')
    OR coalesce(NEW.configuration->>'backend','') NOT IN ('llama.cpp','mlx','pytorch')
    OR coalesce(NEW.configuration->>'backend_version','') !~ '[^[:space:]]'
    OR coalesce(NEW.configuration->>'context_length','') !~ '^[1-9][0-9]*$'
    OR coalesce(NEW.configuration->>'batch_size','') !~ '^[1-9][0-9]*$'
    OR NEW.configuration->>'model_id' IS DISTINCT FROM NEW.model_id::text
    OR NEW.configuration->>'model_revision' IS DISTINCT FROM NEW.model_revision::text THEN
    RAISE EXCEPTION 'candidate configuration mismatch' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION guard_lease() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF (to_jsonb(NEW) - ARRAY['expires_at','released_at']) IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['expires_at','released_at'])
      OR (OLD.released_at IS NOT NULL AND to_jsonb(NEW) IS DISTINCT FROM to_jsonb(OLD))
      OR NEW.expires_at < OLD.expires_at THEN
      RAISE EXCEPTION 'immutable lease binding' USING ERRCODE = '23514';
    END IF;
    IF NEW.released_at IS NOT NULL THEN RETURN NEW; END IF;
    IF OLD.expires_at <= clock_timestamp() THEN
      RAISE EXCEPTION 'expired lease' USING ERRCODE = '23514';
    END IF;
  END IF;
  PERFORM 1 FROM jobs WHERE id = NEW.job_id FOR UPDATE;
  IF NEW.expires_at <= clock_timestamp() OR NOT EXISTS (
    SELECT 1 FROM jobs j JOIN runners r ON r.host_id = j.host_id
    JOIN consents c ON c.id = j.consent_id JOIN installation_plans p ON p.id = j.plan_id
    JOIN users u ON u.id = j.owner_id
    WHERE j.id = NEW.job_id AND r.id = NEW.runner_id AND r.state = 'active'
      AND j.status IN ('queued','running') AND NOT j.cancel_requested
      AND c.status = 'active' AND c.expires_at > clock_timestamp() AND p.expires_at > clock_timestamp()
      AND u.deactivated_at IS NULL
  ) THEN
    RAISE EXCEPTION 'invalid lease binding or gate' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION guard_event_sequence() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE current_job jobs;
BEGIN
  SELECT * INTO current_job FROM jobs WHERE id = NEW.job_id FOR UPDATE;
  IF current_job.id IS NULL OR NEW.sequence <= current_job.last_sequence OR NEW.status <> current_job.status THEN
    RAISE EXCEPTION 'event order or state mismatch' USING ERRCODE = '23514';
  END IF;
  UPDATE jobs SET last_sequence = NEW.sequence WHERE id = NEW.job_id;
  RETURN NEW;
END $$;

CREATE FUNCTION check_terminal_result() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE current_status text;
BEGIN
  SELECT status INTO current_status FROM jobs WHERE id = NEW.id;
  IF current_status IN ('succeeded','failed','cancelled','timed_out') AND (
    NOT EXISTS (SELECT 1 FROM job_results WHERE job_id = NEW.id AND status = current_status)
    OR EXISTS (SELECT 1 FROM leases WHERE job_id = NEW.id AND released_at IS NULL)) THEN
    RAISE EXCEPTION 'terminal result and lease release must commit together' USING ERRCODE = '23514';
  END IF;
  RETURN NULL;
END $$;

CREATE FUNCTION guard_result() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM jobs WHERE id = NEW.job_id AND status = NEW.status) THEN
    RAISE EXCEPTION 'result state mismatch' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION deactivate_user() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.id <> OLD.id OR (OLD.deactivated_at IS NOT NULL AND NEW.deactivated_at IS DISTINCT FROM OLD.deactivated_at) THEN
    RAISE EXCEPTION 'immutable user identity or deactivation' USING ERRCODE = '23514';
  END IF;
  IF OLD.deactivated_at IS NULL AND NEW.deactivated_at IS NOT NULL THEN
    UPDATE runners SET state = 'revoked' WHERE host_id IN (SELECT id FROM hosts WHERE owner_id = NEW.id);
    UPDATE credentials SET revoked_at = clock_timestamp() WHERE revoked_at IS NULL
      AND runner_id IN (SELECT r.id FROM runners r JOIN hosts h ON h.id = r.host_id WHERE h.owner_id = NEW.id);
    UPDATE consents SET status = 'revoked' WHERE owner_id = NEW.id AND status = 'active';
    UPDATE jobs SET cancel_requested = true WHERE owner_id = NEW.id AND status IN ('queued','running');
  END IF;
  RETURN NEW;
END $$;

CREATE TRIGGER hosts_owner BEFORE UPDATE ON hosts FOR EACH ROW EXECUTE FUNCTION guard_owned_identity();
CREATE TRIGGER datasets_owner BEFORE UPDATE ON datasets FOR EACH ROW EXECUTE FUNCTION guard_owned_identity();
CREATE TRIGGER user_deactivation BEFORE UPDATE ON users FOR EACH ROW EXECUTE FUNCTION deactivate_user();
CREATE TRIGGER recommendation_dataset BEFORE INSERT ON recommendations FOR EACH ROW EXECUTE FUNCTION guard_dataset_reference();
CREATE TRIGGER plan_binding BEFORE INSERT ON installation_plans FOR EACH ROW EXECUTE FUNCTION guard_plan_binding();
CREATE TRIGGER job_binding BEFORE INSERT ON jobs FOR EACH ROW EXECUTE FUNCTION guard_job_insert();
CREATE TRIGGER job_mutation BEFORE UPDATE ON jobs FOR EACH ROW EXECUTE FUNCTION guard_job_update();
CREATE TRIGGER consent_mutation BEFORE UPDATE ON consents FOR EACH ROW EXECUTE FUNCTION guard_consent_update();
CREATE TRIGGER consent_creation BEFORE INSERT ON consents FOR EACH ROW EXECUTE FUNCTION guard_consent_insert();
CREATE TRIGGER runner_binding BEFORE INSERT OR UPDATE ON runners FOR EACH ROW EXECUTE FUNCTION guard_runner_binding();
CREATE TRIGGER runner_revocation AFTER UPDATE ON runners FOR EACH ROW EXECUTE FUNCTION revoke_runner();
CREATE TRIGGER credential_binding BEFORE UPDATE ON credentials FOR EACH ROW EXECUTE FUNCTION guard_credential_update();
CREATE TRIGGER candidate_binding BEFORE INSERT ON candidates FOR EACH ROW EXECUTE FUNCTION guard_candidate();
CREATE TRIGGER lease_binding BEFORE INSERT OR UPDATE ON leases FOR EACH ROW EXECUTE FUNCTION guard_lease();
CREATE TRIGGER event_sequence BEFORE INSERT ON job_events FOR EACH ROW EXECUTE FUNCTION guard_event_sequence();
CREATE TRIGGER result_binding BEFORE INSERT ON job_results FOR EACH ROW EXECUTE FUNCTION guard_result();
CREATE CONSTRAINT TRIGGER job_terminal_result AFTER INSERT OR UPDATE ON jobs
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_terminal_result();
CREATE TRIGGER model_revision_immutable BEFORE UPDATE OR DELETE ON model_revisions FOR EACH ROW EXECUTE FUNCTION guard_catalog_revision();
CREATE TRIGGER dataset_revision_immutable BEFORE UPDATE OR DELETE ON dataset_revisions FOR EACH ROW EXECUTE FUNCTION guard_catalog_revision();
DO $$ DECLARE table_name text; BEGIN
  FOREACH table_name IN ARRAY ARRAY['licenses','models','capability_reports','hardware_snapshots','support_evidence',
    'recommendations','candidates','installation_plans','job_events','job_results','job_logs','artifacts','audit_events'] LOOP
    EXECUTE format('CREATE TRIGGER history_immutable BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION reject_history_change()', table_name);
  END LOOP;
END $$;
CREATE TRIGGER jobs_no_delete BEFORE DELETE ON jobs FOR EACH ROW EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER consents_no_delete BEFORE DELETE ON consents FOR EACH ROW EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER leases_no_delete BEFORE DELETE ON leases FOR EACH ROW EXECUTE FUNCTION reject_history_change();
"""


def upgrade():
    op.execute(SQL)


def downgrade():
    # For disposable DBs only. Production recovery uses backups and forward fixes.
    for table in (
        "idempotency_records", "audit_events", "job_logs", "artifacts", "job_events", "leases",
        "job_results", "jobs", "consents", "installation_plans", "candidates", "recommendations",
        "dataset_revisions", "datasets", "support_evidence", "model_revisions", "models", "licenses",
        "hardware_snapshots", "capability_reports", "diagnostics", "credentials", "runners", "hosts", "users",
    ):
        op.execute(f"DROP TABLE {table} CASCADE")
    for name in (
        "reject_history_change", "guard_catalog_revision", "guard_owned_identity", "guard_dataset_reference",
        "guard_plan_binding", "guard_job_insert", "guard_job_update", "guard_consent_update", "guard_lease",
        "guard_event_sequence", "check_terminal_result", "guard_result", "deactivate_user", "guard_consent_insert",
        "guard_runner_binding", "revoke_runner", "guard_credential_update", "guard_candidate",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS {name}()")
    for domain in ("compass_text", "compass_digest", "compass_revision", "compass_id"):
        op.execute(f"DROP DOMAIN {domain}")
