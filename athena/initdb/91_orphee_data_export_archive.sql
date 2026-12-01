-- Automatic data archive: states, expiry and journal, on the requests table of migration 86.
-- ADDITIVE and IDEMPOTENT; no row is removed. Rollback: athena/initdb_down/91_orphee_data_export_archive.down.sql
--
-- Requests recorded before were never produced. They are marked `failed` with an explicit code (the
-- person can ask again); their former status is kept in `legacy_status`. Nothing is sent to anyone.

ALTER TABLE orphee_data_exports ADD COLUMN IF NOT EXISTS ready_at       TIMESTAMPTZ;
ALTER TABLE orphee_data_exports ADD COLUMN IF NOT EXISTS expires_at     TIMESTAMPTZ;
ALTER TABLE orphee_data_exports ADD COLUMN IF NOT EXISTS size_bytes     BIGINT;
ALTER TABLE orphee_data_exports ADD COLUMN IF NOT EXISTS error_code     TEXT;
ALTER TABLE orphee_data_exports ADD COLUMN IF NOT EXISTS legacy_status  TEXT;

ALTER TABLE orphee_data_exports DROP CONSTRAINT IF EXISTS orphee_data_exports_status_check;
UPDATE orphee_data_exports SET legacy_status = status, status = 'failed', error_code = 'EXPORT_LEGACY_REQUEST'
  WHERE status IN ('requested', 'done', 'cancelled');
ALTER TABLE orphee_data_exports ADD CONSTRAINT orphee_data_exports_status_check
  CHECK (status IN ('queued', 'preparing', 'ready', 'failed', 'expired'));
ALTER TABLE orphee_data_exports ALTER COLUMN status SET DEFAULT 'queued';
-- One archive being made per account.
CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_data_exports_active ON orphee_data_exports (user_id)
  WHERE status IN ('queued', 'preparing');

-- Request, preparation and every download. No foreign key: identifiers only, kept after deletion.
CREATE TABLE IF NOT EXISTS orphee_data_export_events (
  id          BIGSERIAL PRIMARY KEY,
  export_id   UUID NOT NULL,
  user_id     UUID NOT NULL,
  action      TEXT NOT NULL,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_data_export_events_user ON orphee_data_export_events (user_id, created_at DESC);
