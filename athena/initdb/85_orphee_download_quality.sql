-- Plain downloads: the quality asked for and the one obtained. Additive, nothing is rewritten:
-- the downloads made before this migration keep NULL (their quality was not recorded).
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS requested_quality TEXT;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS quality TEXT;
