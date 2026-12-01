-- Montage: translation of subtitles and of a content's texts. Additive only.
--
-- 1. Translated subtitles per transcribed extract, one row per (extract transcript, target language,
--    model). The row is 'pending' BEFORE the model call (an interrupted call stays visible as possibly
--    billed) and 'done' once answered.
CREATE TABLE IF NOT EXISTS orphee_clipper_extract_translations (
  id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  extract_transcript_id UUID NOT NULL REFERENCES orphee_clipper_extract_transcripts(id) ON DELETE CASCADE,
  language              TEXT NOT NULL,
  model                 TEXT NOT NULL,
  status                TEXT NOT NULL DEFAULT 'pending'
                          CONSTRAINT chk_orphee_clipper_extract_translations_status
                          CHECK (status IN ('pending', 'done', 'failed')),
  phrases               JSONB,          -- translated [{ "start", "end", "text" }], SOURCE timeline
  input_tokens          INTEGER,
  output_tokens         INTEGER,
  thinking_tokens       INTEGER,
  cost_estimate         NUMERIC(12,6),  -- admin only
  error                 TEXT,
  created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at           TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_clipper_extract_translations_cache_key
  ON orphee_clipper_extract_translations (extract_transcript_id, language, model);

-- 2. Translated texts of a content (title, hook, description, hashtags) go in
--    orphee_clipper_translations, which gains the model and the cost.
ALTER TABLE orphee_clipper_translations
  ADD COLUMN IF NOT EXISTS model           TEXT,
  ADD COLUMN IF NOT EXISTS input_tokens    INTEGER,
  ADD COLUMN IF NOT EXISTS output_tokens   INTEGER,
  ADD COLUMN IF NOT EXISTS thinking_tokens INTEGER,
  ADD COLUMN IF NOT EXISTS cost_estimate   NUMERIC(12,6);
