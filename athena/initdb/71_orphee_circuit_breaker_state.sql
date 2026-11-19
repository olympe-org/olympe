-- Disjoncteur partagé entre workers (phase B, tâche 2, 2026-11-18) : état
-- persisté en base (pas en mémoire d'un process) pour que TOUS les workers
-- voient la même ouverture/fermeture, et que l'admin puisse la consulter.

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
