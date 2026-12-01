-- Step history per attempt, for admins: orphee_clipper_sources.steps stays the resume logic, and this
-- table keeps what each attempt overwrites there.

CREATE TABLE IF NOT EXISTS orphee_clipper_step_history (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id   UUID NOT NULL REFERENCES orphee_clipper_sources(id) ON DELETE CASCADE,
  step        TEXT NOT NULL,
  attempt     INTEGER NOT NULL,
  status      TEXT NOT NULL CHECK (status IN ('running', 'done', 'failed', 'skipped')),
  started_at  TIMESTAMPTZ,
  finished_at TIMESTAMPTZ,
  error_code  TEXT,
  message     TEXT,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (source_id, step, attempt)
);

CREATE INDEX IF NOT EXISTS idx_orphee_clipper_step_history_source_id
  ON orphee_clipper_step_history(source_id, attempt, step);
