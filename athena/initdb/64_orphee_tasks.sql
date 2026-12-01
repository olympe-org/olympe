-- Multi user task queue (docs/task_queue_architecture.md). One row is one job. Detailed step progress
-- stays in the business tables; this table only schedules.

CREATE TABLE IF NOT EXISTS orphee_tasks (
  id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  task_type           TEXT NOT NULL,
  queue_name          TEXT NOT NULL,
  user_id             UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  payload             JSONB NOT NULL,
  status              TEXT NOT NULL DEFAULT 'queued'
                         CHECK (status IN ('queued', 'leased', 'running', 'done', 'failed', 'cancelled')),
  -- Reserved for subscriptions, and already part of the dequeue order.
  priority            SMALLINT NOT NULL DEFAULT 0,
  attempt             INTEGER NOT NULL DEFAULT 0,
  max_attempts        INTEGER NOT NULL DEFAULT 3,
  -- Delays a retry so a worker does not take the task back at once.
  run_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
  locked_by           TEXT,
  -- Fencing: incremented at every lease. Each write of a worker filters on locked_by and lease_token;
  -- 0 row means it no longer owns the task and must write nothing.
  lease_token         BIGINT NOT NULL DEFAULT 0,
  leased_until        TIMESTAMPTZ,
  last_heartbeat_at    TIMESTAMPTZ,
  cancel_requested     BOOLEAN NOT NULL DEFAULT false,
  -- A forced step runs only once per task: it is recorded here and not forced again on a resume.
  forced_steps_done   TEXT[] NOT NULL DEFAULT '{}',
  progress            JSONB,
  error                TEXT,
  error_kind           TEXT CHECK (error_kind IN ('transient', 'permanent')),
  result               JSONB,
  related_entity_type  TEXT,
  related_entity_id    UUID,
  created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  started_at           TIMESTAMPTZ,
  finished_at          TIMESTAMPTZ
);

-- Partial index: it does not grow with finished tasks, and dequeuing only scans waiting ones.
CREATE INDEX IF NOT EXISTS idx_orphee_tasks_dequeue ON orphee_tasks (queue_name, priority DESC, run_at)
  WHERE status = 'queued';

CREATE INDEX IF NOT EXISTS idx_orphee_tasks_user_id ON orphee_tasks (user_id);

CREATE INDEX IF NOT EXISTS idx_orphee_tasks_lease ON orphee_tasks (leased_until)
  WHERE status IN ('leased', 'running');

CREATE INDEX IF NOT EXISTS idx_orphee_tasks_related_entity ON orphee_tasks (related_entity_type, related_entity_id);


-- NOTIFY only on changes that matter to the live stream (status, progress, result), never on a
-- heartbeat. A trigger, so it holds whatever code writes the row.
CREATE OR REPLACE FUNCTION orphee_tasks_notify() RETURNS trigger AS $$
BEGIN
  IF (TG_OP = 'UPDATE' AND (
        OLD.status IS DISTINCT FROM NEW.status
        OR OLD.progress IS DISTINCT FROM NEW.progress
        OR OLD.result IS DISTINCT FROM NEW.result
      )) THEN
    PERFORM pg_notify('orphee_tasks_channel', NEW.id::text);
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_orphee_tasks_notify ON orphee_tasks;
CREATE TRIGGER trg_orphee_tasks_notify
  AFTER UPDATE ON orphee_tasks
  FOR EACH ROW EXECUTE FUNCTION orphee_tasks_notify();
