-- Versioned admin settings with an audit log. A setting is never overwritten or deleted: each change
-- adds a version. The current value is the latest one whose effective_from has passed (a past date
-- gives the price in force then). A rollback adds a new version copying an earlier one.

CREATE TABLE IF NOT EXISTS orphee_admin_settings (
  id              BIGSERIAL PRIMARY KEY,
  setting_key     TEXT NOT NULL,
  version         INTEGER NOT NULL,
  value           JSONB NOT NULL,
  effective_from  TIMESTAMPTZ NOT NULL DEFAULT now(),
  created_by      UUID,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (setting_key, version)
);

CREATE INDEX IF NOT EXISTS idx_orphee_admin_settings_key_effective
  ON orphee_admin_settings (setting_key, effective_from DESC);

CREATE TABLE IF NOT EXISTS orphee_admin_settings_audit (
  id            BIGSERIAL PRIMARY KEY,
  setting_key   TEXT NOT NULL,
  action        TEXT NOT NULL CHECK (action IN ('set', 'rollback')),
  before_value  JSONB,
  after_value   JSONB NOT NULL,
  changed_by    UUID NOT NULL,
  changed_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_orphee_admin_settings_audit_key ON orphee_admin_settings_audit (setting_key, changed_at DESC);
