-- Service status: worker heartbeats, periodic checks (kept 30 days) and incidents.
-- ADDITIVE and IDEMPOTENT. Rollback: athena/initdb_down/89_orphee_status.down.sql

CREATE TABLE IF NOT EXISTS orphee_service_heartbeats (
  name     TEXT PRIMARY KEY,                    -- "worker:<queue>"
  seen_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS orphee_status_samples (
  id          BIGSERIAL PRIMARY KEY,
  component   TEXT NOT NULL,
  state       TEXT NOT NULL CHECK (state IN ('operational', 'degraded', 'down')),
  checked_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_status_samples ON orphee_status_samples (checked_at, component);

CREATE TABLE IF NOT EXISTS orphee_incidents (
  id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  title        TEXT NOT NULL,
  impact       TEXT NOT NULL CHECK (impact IN ('minor', 'major')),
  components   TEXT[] NOT NULL DEFAULT '{}',
  status       TEXT NOT NULL CHECK (status IN ('investigating', 'identified', 'monitoring', 'resolved')),
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  resolved_at  TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS orphee_incident_updates (
  id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  incident_id  UUID NOT NULL REFERENCES orphee_incidents(id) ON DELETE CASCADE,
  status       TEXT NOT NULL CHECK (status IN ('investigating', 'identified', 'monitoring', 'resolved')),
  message      TEXT NOT NULL,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
