-- Total duration of an account's downloads queued or running (DOWNLOAD_MAX_TOTAL_SECONDS).
-- ADDITIVE and IDEMPOTENT. Rollback: athena/initdb_down/94_...
-- `dl_counted_seconds`: what the download weighs in that total, set when it is created. NULL on
-- older rows: the passage asked, else the longest video allowed, is counted instead.
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS dl_counted_seconds INTEGER;
