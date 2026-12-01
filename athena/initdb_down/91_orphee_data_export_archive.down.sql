DROP TABLE IF EXISTS orphee_data_export_events;
DROP INDEX IF EXISTS ux_orphee_data_exports_active;
ALTER TABLE orphee_data_exports DROP CONSTRAINT IF EXISTS orphee_data_exports_status_check;
UPDATE orphee_data_exports SET status = coalesce(legacy_status, CASE WHEN status IN ('queued', 'preparing') THEN 'requested'
  WHEN status IN ('ready', 'expired') THEN 'done' ELSE 'cancelled' END);
ALTER TABLE orphee_data_exports ADD CONSTRAINT orphee_data_exports_status_check CHECK (status IN ('requested', 'done', 'cancelled'));
ALTER TABLE orphee_data_exports ALTER COLUMN status SET DEFAULT 'requested';
ALTER TABLE orphee_data_exports DROP COLUMN IF EXISTS ready_at, DROP COLUMN IF EXISTS expires_at,
  DROP COLUMN IF EXISTS size_bytes, DROP COLUMN IF EXISTS error_code, DROP COLUMN IF EXISTS legacy_status;
