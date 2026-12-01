-- Circuit breaker shared by workers, stored in the database so that all see the same state.

CREATE TABLE IF NOT EXISTS orphee_circuit_breaker_state (
  resource_name          TEXT PRIMARY KEY,
  state                  TEXT NOT NULL DEFAULT 'closed'
                           CHECK (state IN ('closed', 'open', 'half_open')),
  consecutive_failures    INTEGER NOT NULL DEFAULT 0,
  opened_at              TIMESTAMPTZ,
  half_open_probe_task_id UUID,
  last_alert_at          TIMESTAMPTZ,
  updated_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);
