-- Display language (site) apart from publication language (audience), plus the verify step, which
-- checks each content against a clip of its real segments to catch a wrong timecode.

ALTER TABLE orphee_clipper_moments
  ADD COLUMN IF NOT EXISTS display_title       TEXT,
  ADD COLUMN IF NOT EXISTS display_description TEXT,
  ADD COLUMN IF NOT EXISTS publish_title       TEXT,
  ADD COLUMN IF NOT EXISTS publish_hook        TEXT,
  ADD COLUMN IF NOT EXISTS publish_description TEXT,
  ADD COLUMN IF NOT EXISTS publish_hashtags    TEXT[] NOT NULL DEFAULT '{}';

-- Best effort: existing contents get the same texts on both sides.
UPDATE orphee_clipper_moments
SET display_title = title, display_description = description,
    publish_title = title, publish_hook = hook, publish_description = description,
    publish_hashtags = hashtags
WHERE display_title IS NULL;

ALTER TABLE orphee_clipper_moments
  ALTER COLUMN display_title SET NOT NULL,
  ALTER COLUMN publish_title SET NOT NULL,
  DROP COLUMN IF EXISTS title,
  DROP COLUMN IF EXISTS hook,
  DROP COLUMN IF EXISTS description,
  DROP COLUMN IF EXISTS hashtags;

-- Result of the verify step (non critical). A rejected content is never deleted: it is hidden from
-- the main list and kept for admins.
ALTER TABLE orphee_clipper_moments
  ADD COLUMN IF NOT EXISTS verify_status TEXT NOT NULL DEFAULT 'unverified'
    CONSTRAINT chk_orphee_clipper_moments_verify_status
    CHECK (verify_status IN ('unverified', 'verified', 'verified_corrected', 'verify_rejected')),
  ADD COLUMN IF NOT EXISTS verify_what_happens         TEXT, -- French, internal (admins and debugging)
  ADD COLUMN IF NOT EXISTS verify_corrected_title       TEXT,
  ADD COLUMN IF NOT EXISTS verify_corrected_hook        TEXT,
  ADD COLUMN IF NOT EXISTS verify_corrected_description TEXT,
  ADD COLUMN IF NOT EXISTS verify_input_tokens    INTEGER,
  ADD COLUMN IF NOT EXISTS verify_output_tokens   INTEGER,
  ADD COLUMN IF NOT EXISTS verify_thinking_tokens INTEGER,
  ADD COLUMN IF NOT EXISTS verify_model           TEXT,
  ADD COLUMN IF NOT EXISTS verified_at            TIMESTAMPTZ;
