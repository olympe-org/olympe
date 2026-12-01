-- The real picture size of a downloaded video, as it is displayed (rotation applied).
-- ADDITIVE and IDEMPOTENT. Rollback: athena/initdb_down/93_orphee_download_dimensions.down.sql
-- NULL for an MP3, and for the downloads made before until scripts/backfill_download_dimensions.py runs.
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS width INTEGER;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS height INTEGER;
