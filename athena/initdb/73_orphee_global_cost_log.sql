-- Global log of real AI costs, one row per billed call and for all users: the source of the global
-- daily and monthly budget caps.

CREATE TABLE IF NOT EXISTS orphee_global_cost_log (
  id          BIGSERIAL PRIMARY KEY,
  occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  source      TEXT NOT NULL,            -- 'gemini_whisper' | 'verify'
  usd_amount  NUMERIC(12, 6) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orphee_global_cost_log_occurred_at ON orphee_global_cost_log (occurred_at);
