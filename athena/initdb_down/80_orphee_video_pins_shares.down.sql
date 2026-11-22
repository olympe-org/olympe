-- Rollback of 80_orphee_video_pins_shares.sql. Run it BY HAND.
-- WARNING: deletes the share links (and their revocation history), the pins and the downloads' remote
-- thumbnails. The videos themselves are not touched.
DROP TABLE IF EXISTS orphee_video_shares;
ALTER TABLE orphee_jobs            DROP COLUMN IF EXISTS thumbnail_url;
ALTER TABLE orphee_jobs            DROP COLUMN IF EXISTS pinned_at;
ALTER TABLE orphee_montage_renders DROP COLUMN IF EXISTS pinned_at;
