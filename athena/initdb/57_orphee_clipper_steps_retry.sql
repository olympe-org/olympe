-- Clipper robustness: status per step, Gemini and Whisper results persisted at once (a paid result
-- must survive a later failure), mode without transcription, and retry.

ALTER TABLE orphee_clipper_sources
  -- Status per step: { "<step>": {status, started_at, finished_at, error_code, message} }.
  -- status is pending, running, done, failed or skipped.
  ADD COLUMN IF NOT EXISTS steps JSONB NOT NULL DEFAULT '{}',

  -- Non blocking warnings: the analysis stays `analyzed` and the front shows these messages.
  ADD COLUMN IF NOT EXISTS warnings JSONB NOT NULL DEFAULT '[]',

  -- false: Gemini alone, no Whisper call; boundaries snap to silences instead of words.
  ADD COLUMN IF NOT EXISTS transcribe BOOLEAN NOT NULL DEFAULT TRUE,

  -- Raw Gemini answer, saved as soon as received so that a paid call is never lost.
  ADD COLUMN IF NOT EXISTS gemini_raw_text TEXT,

  -- Contents after parsing but BEFORE recalibration and offset (seconds in the downloaded file), so a
  -- retry can resume at recalibration without calling Gemini.
  ADD COLUMN IF NOT EXISTS gemini_contents_raw JSONB,

  -- Whisper words in file seconds (before the offset), so a retry can resume after Whisper.
  -- transcript_words is the final, offset version used by rendering.
  ADD COLUMN IF NOT EXISTS transcript_words_raw JSONB;
