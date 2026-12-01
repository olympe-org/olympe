-- Whisper transcription of ONE extract, apart from the full transcription made during the analysis.
--
-- Cache key (moment_id, start_seconds, end_seconds, subtitle_language, transcribe_model): the same
-- extract is never transcribed twice with the same configuration. subtitle_language NULL means the
-- original language.

CREATE TABLE IF NOT EXISTS orphee_clipper_extract_transcripts (
  id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  moment_id           UUID NOT NULL REFERENCES orphee_clipper_moments(id) ON DELETE CASCADE,

  start_seconds       NUMERIC(10,3) NOT NULL,
  end_seconds         NUMERIC(10,3) NOT NULL,
  subtitle_language   TEXT,
  transcribe_model    TEXT NOT NULL,

  status              TEXT NOT NULL DEFAULT 'pending'
                        CONSTRAINT chk_orphee_clipper_extract_transcripts_status
                        CHECK (status IN ('pending', 'running', 'done', 'failed')),
  words               JSONB,             -- shifted to the SOURCE timeline (like transcript_words_raw)
  minutes_transcribed NUMERIC(8,3),
  cost_estimate       NUMERIC(12,6),
  error               TEXT,
  error_code          TEXT,

  created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at         TIMESTAMPTZ

);

CREATE INDEX IF NOT EXISTS idx_orphee_clipper_extract_transcripts_moment ON orphee_clipper_extract_transcripts (moment_id);

-- A plain UNIQUE index would let two NULL languages coexist, since NULLs are never equal; coalesce
-- makes "original language" a single value of the cache key.
CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_clipper_extract_transcripts_cache_key
  ON orphee_clipper_extract_transcripts (moment_id, start_seconds, end_seconds, COALESCE(subtitle_language, ''), transcribe_model);
