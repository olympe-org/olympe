ALTER TABLE orphee_jobs DROP COLUMN IF EXISTS removed_at;
ALTER TABLE orphee_montage_renders DROP COLUMN IF EXISTS removed_at;
ALTER TABLE orphee_jobs DROP COLUMN IF EXISTS source_title;
ALTER TABLE orphee_jobs DROP COLUMN IF EXISTS source_channel;
ALTER TABLE orphee_jobs DROP COLUMN IF EXISTS local_thumbnail;
