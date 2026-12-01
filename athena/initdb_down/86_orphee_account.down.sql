-- Rollback of 86. WARNING: drops what these tables and columns hold.
DROP TABLE IF EXISTS orphee_credit_movements, orphee_data_exports, orphee_account_tokens, orphee_sessions,
  orphee_rate_events, orphee_access_requests;
ALTER TABLE orphee_users DROP COLUMN IF EXISTS display_name;
ALTER TABLE orphee_users DROP COLUMN IF EXISTS password_changed_at;
ALTER TABLE orphee_user_settings DROP COLUMN IF EXISTS preferences;
ALTER TABLE orphee_user_settings_history DROP COLUMN IF EXISTS preferences;
UPDATE orphee_user_settings SET theme = NULL WHERE theme = 'auto';
ALTER TABLE orphee_user_settings DROP CONSTRAINT IF EXISTS chk_orphee_user_settings_theme;
ALTER TABLE orphee_user_settings ADD CONSTRAINT chk_orphee_user_settings_theme CHECK (theme IN ('dark', 'light'));
