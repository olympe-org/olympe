-- A done slice is reused only if model, prompt version, thinking level and audio language match, so
-- the language is stored here too.

ALTER TABLE orphee_clipper_gemini_runs
  ADD COLUMN IF NOT EXISTS audio_language TEXT;
