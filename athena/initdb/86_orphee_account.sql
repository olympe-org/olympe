-- Account: access requests, sessions, e-mail links, profile, data exports, credit history, preferences.
-- ADDITIVE and IDEMPOTENT: no column and no row is removed. Rollback: athena/initdb_down/86_orphee_account.down.sql

ALTER TABLE orphee_users ADD COLUMN IF NOT EXISTS display_name TEXT;
ALTER TABLE orphee_users ADD COLUMN IF NOT EXISTS password_changed_at TIMESTAMPTZ;   -- NULL: unknown

CREATE TABLE IF NOT EXISTS orphee_access_requests (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  email         TEXT NOT NULL,
  link          TEXT,
  requested_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_access_requests_email ON orphee_access_requests (lower(email));

-- Rate limiting of public routes (the bucket never holds a clear IP address).
CREATE TABLE IF NOT EXISTS orphee_rate_events (
  id          BIGSERIAL PRIMARY KEY,
  bucket      TEXT NOT NULL,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_rate_events_bucket ON orphee_rate_events (bucket, created_at);

CREATE TABLE IF NOT EXISTS orphee_sessions (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  user_agent    TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at    TIMESTAMPTZ NOT NULL,
  revoked_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_orphee_sessions_user ON orphee_sessions (user_id);

-- Single-use links sent by e-mail. Only the SHA-256 of the token is kept.
CREATE TABLE IF NOT EXISTS orphee_account_tokens (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id     UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  kind        TEXT NOT NULL CHECK (kind IN ('password_reset', 'email_change')),
  token_hash  TEXT NOT NULL UNIQUE,
  new_email   TEXT,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at  TIMESTAMPTZ NOT NULL,
  used_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_orphee_account_tokens_user ON orphee_account_tokens (user_id, kind);

CREATE TABLE IF NOT EXISTS orphee_data_exports (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  status        TEXT NOT NULL DEFAULT 'requested' CHECK (status IN ('requested', 'done', 'cancelled')),
  requested_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  handled_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_orphee_data_exports_user ON orphee_data_exports (user_id, requested_at DESC);

-- One row per change of an account's credits. `credits` is signed; `balance_after` is NULL when the
-- balance of that moment was never recorded (everything before this migration).
CREATE TABLE IF NOT EXISTS orphee_credit_movements (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id        UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  action         TEXT NOT NULL CHECK (action IN ('analysis', 'bonus_grant', 'bonus_removal')),
  credits        INTEGER NOT NULL,
  balance_after  INTEGER,
  source_id      UUID,
  adjustment_id  UUID,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_credit_movements_user ON orphee_credit_movements (user_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_credit_movements_source ON orphee_credit_movements (source_id) WHERE source_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_credit_movements_adjustment ON orphee_credit_movements (adjustment_id) WHERE adjustment_id IS NOT NULL;

-- Backfill from what was REALLY recorded (re-running adds nothing).
INSERT INTO orphee_credit_movements (user_id, action, credits, source_id, created_at)
SELECT user_id, 'analysis', -1, id, credit_consumed_at FROM orphee_clipper_sources WHERE credit_consumed_at IS NOT NULL
ON CONFLICT DO NOTHING;
INSERT INTO orphee_credit_movements (user_id, action, credits, adjustment_id, created_at)
SELECT user_id, CASE WHEN delta >= 0 THEN 'bonus_grant' ELSE 'bonus_removal' END, delta, id, created_at
FROM orphee_clipper_credit_adjustments
ON CONFLICT DO NOTHING;

-- Preferences: theme "auto", and the rest in one JSON object (NULL = the defaults).
ALTER TABLE orphee_user_settings DROP CONSTRAINT IF EXISTS chk_orphee_user_settings_theme;
ALTER TABLE orphee_user_settings ADD CONSTRAINT chk_orphee_user_settings_theme CHECK (theme IN ('dark', 'light', 'auto'));
ALTER TABLE orphee_user_settings ADD COLUMN IF NOT EXISTS preferences JSONB;
ALTER TABLE orphee_user_settings_history ADD COLUMN IF NOT EXISTS preferences JSONB;
