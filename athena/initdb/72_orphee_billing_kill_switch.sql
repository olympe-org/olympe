-- Billing circuit breaker: when an AI provider reports exhausted credit, every new analysis is refused
-- until an admin rearms it, never automatically. Columns on the single row of orphee_metrics.

ALTER TABLE orphee_metrics
  ADD COLUMN IF NOT EXISTS billing_kill_switch_active     BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS billing_kill_switch_reason      TEXT,
  ADD COLUMN IF NOT EXISTS billing_kill_switch_opened_at   TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS billing_kill_switch_rearmed_by  UUID,
  ADD COLUMN IF NOT EXISTS billing_kill_switch_rearmed_at  TIMESTAMPTZ;
