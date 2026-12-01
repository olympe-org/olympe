-- verify corrects ALL proposed texts, display_* and publish_* (hashtags included).

ALTER TABLE orphee_clipper_moments
  RENAME COLUMN verify_corrected_title TO verify_corrected_publish_title;
ALTER TABLE orphee_clipper_moments
  RENAME COLUMN verify_corrected_hook TO verify_corrected_publish_hook;
ALTER TABLE orphee_clipper_moments
  RENAME COLUMN verify_corrected_description TO verify_corrected_publish_description;

ALTER TABLE orphee_clipper_moments
  ADD COLUMN IF NOT EXISTS verify_corrected_display_title       TEXT,
  ADD COLUMN IF NOT EXISTS verify_corrected_display_description TEXT,
  ADD COLUMN IF NOT EXISTS verify_corrected_publish_hashtags    TEXT[];

-- Thinking level actually used by this call, to compare runs made at different levels.
ALTER TABLE orphee_clipper_gemini_runs
  ADD COLUMN IF NOT EXISTS thinking_level TEXT;
