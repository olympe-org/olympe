-- User settings: the default watermark (reused by every new montage) and the theme preference.
-- ADDITIVE and IDEMPOTENT migration. Rollback: athena/initdb_down/81_orphee_user_settings.down.sql
--
-- One row per user, created on the first save: until it exists the API returns the defaults (the
-- watermark is the account's @). Nothing is overwritten without a trace: the row's previous state is kept
-- in orphee_user_settings_history on every change.

CREATE TABLE IF NOT EXISTS orphee_user_settings (
  user_id     UUID PRIMARY KEY REFERENCES orphee_users(id) ON DELETE CASCADE,
  -- {"text": "...", "color": "0xRRGGBB", "opacity_pct": 70}; NULL = the defaults
  watermark   JSONB,
  theme       TEXT CONSTRAINT chk_orphee_user_settings_theme CHECK (theme IN ('dark', 'light')),
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_orphee_user_settings_updated ON orphee_user_settings;
CREATE TRIGGER trg_orphee_user_settings_updated
BEFORE UPDATE ON orphee_user_settings
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE IF NOT EXISTS orphee_user_settings_history (
  id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id      UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  watermark    JSONB,
  theme        TEXT,
  replaced_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_user_settings_history_user ON orphee_user_settings_history (user_id, replaced_at DESC);
