-- Library: removing a video from it, what a download came from, and its own picture.
-- ADDITIVE and IDEMPOTENT. Rollback: athena/initdb_down/87_orphee_library.down.sql
-- A removed video keeps its row (statistics and history stay true); the Library stops showing it.
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS removed_at TIMESTAMPTZ;
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS removed_at TIMESTAMPTZ;
-- NULL on the downloads made before: what they came from was not recorded.
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS source_title TEXT;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS source_channel TEXT;
-- True once a picture was taken from the downloaded file itself.
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS local_thumbnail BOOLEAN NOT NULL DEFAULT FALSE;
