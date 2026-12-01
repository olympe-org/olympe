-- Storage: file retention, disk space reservation and quotas. ADDITIVE only. Data is kept, files are
-- disposable: deleting a file marks its row (date and reason).

-- Clipper sources: `purged_at` now means that video files expired; they are downloaded again at the
-- next access.
ALTER TABLE orphee_clipper_sources ADD COLUMN IF NOT EXISTS last_accessed_at TIMESTAMPTZ;
ALTER TABLE orphee_clipper_sources ADD COLUMN IF NOT EXISTS purged_reason TEXT;
-- Restore under way: the user came back to an expired source.
ALTER TABLE orphee_clipper_sources ADD COLUMN IF NOT EXISTS restore_requested_at TIMESTAMPTZ;

-- Final renders: `status` stays 'done' and the FILE state is apart: available, expired, evicted
-- (quota) or deleted. The expiry date is NOT stored: it is finished_at plus the current retention,
-- which an admin can change.
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS file_state TEXT NOT NULL DEFAULT 'available';
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_orphee_montage_renders_file_state') THEN
    ALTER TABLE orphee_montage_renders ADD CONSTRAINT chk_orphee_montage_renders_file_state
      CHECK (file_state IN ('available', 'expired', 'evicted', 'deleted'));
  END IF;
END $$;
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS file_deleted_at TIMESTAMPTZ;
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS file_deleted_reason TEXT;
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS expiry_notice_sent_at TIMESTAMPTZ;
-- Last read of the file by the user: protects it from eviction and expiry.
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS last_downloaded_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_orphee_montage_renders_files
  ON orphee_montage_renders (user_id, finished_at) WHERE file_state = 'available' AND status = 'done';

-- Per user settings (NULL = the global value).
ALTER TABLE orphee_users ADD COLUMN IF NOT EXISTS storage_quota_bytes BIGINT;
ALTER TABLE orphee_users ADD COLUMN IF NOT EXISTS render_daily_limit INTEGER;

-- Disk space reservations: one row per task needing space, released when it ends (or by the reaper).
CREATE TABLE IF NOT EXISTS orphee_storage_reservations (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id     UUID,
  kind        TEXT NOT NULL,
  bytes       BIGINT NOT NULL CHECK (bytes >= 0),
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  released_at TIMESTAMPTZ
);
-- A task reserves only once, retries included.
CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_storage_reservations_task
  ON orphee_storage_reservations (task_id) WHERE released_at IS NULL AND task_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_orphee_storage_reservations_active
  ON orphee_storage_reservations (created_at) WHERE released_at IS NULL;

-- Deduplication of admin alerts, one per key and window.
CREATE TABLE IF NOT EXISTS orphee_storage_alert_state (
  alert_key       TEXT PRIMARY KEY,
  last_alerted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Plain downloads (orphee_jobs) follow the same file life cycle as renders. Additive.
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ;
UPDATE orphee_jobs SET finished_at = updated_at WHERE finished_at IS NULL AND status = 'done';
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS file_state TEXT NOT NULL DEFAULT 'available';
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_orphee_jobs_file_state') THEN
    ALTER TABLE orphee_jobs ADD CONSTRAINT chk_orphee_jobs_file_state
      CHECK (file_state IN ('available', 'expired', 'evicted', 'deleted'));
  END IF;
END $$;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS file_deleted_at TIMESTAMPTZ;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS file_deleted_reason TEXT;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS expiry_notice_sent_at TIMESTAMPTZ;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS last_downloaded_at TIMESTAMPTZ;
-- What regeneration needs: what was asked (URL, passage) and the link to the former download.
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS source_url TEXT;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS dl_start_time TEXT;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS dl_duration INTEGER;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS previous_job_id UUID REFERENCES orphee_jobs(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_orphee_jobs_files
  ON orphee_jobs (user_id, finished_at) WHERE file_state = 'available' AND status = 'done';
