-- Rollback of 81_orphee_user_settings.sql. Run it BY HAND, never automatically: this folder is not read by
-- the database initialisation.
-- WARNING: deletes the saved settings and their history. Export first if needed:
-- COPY orphee_user_settings TO ... ; COPY orphee_user_settings_history TO ... ;
DROP TABLE IF EXISTS orphee_user_settings_history;
DROP TRIGGER IF EXISTS trg_orphee_user_settings_updated ON orphee_user_settings;
DROP TABLE IF EXISTS orphee_user_settings;
