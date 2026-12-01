-- Chunked analysis: one row per slice in orphee_clipper_gemini_runs. NULL in "single" mode.

ALTER TABLE orphee_clipper_gemini_runs
  ADD COLUMN IF NOT EXISTS chunk_index          INTEGER,
  ADD COLUMN IF NOT EXISTS chunk_start_seconds   NUMERIC(10,3),
  ADD COLUMN IF NOT EXISTS chunk_end_seconds     NUMERIC(10,3);
