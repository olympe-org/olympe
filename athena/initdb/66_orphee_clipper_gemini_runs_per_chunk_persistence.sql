-- Each slice is persisted as soon as it ends, so a killed worker leaves a trace of calls that may
-- have been billed, and a resume knows which slices succeeded.

ALTER TABLE orphee_clipper_gemini_runs
  ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'done'
    CHECK (status IN ('started', 'done', 'failed')),
  ADD COLUMN IF NOT EXISTS attempt INTEGER,
  ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS error TEXT;

-- Rows older than this migration are all successful calls: finished_at = created_at, status 'done'.
UPDATE orphee_clipper_gemini_runs SET finished_at = created_at WHERE finished_at IS NULL;

-- Resume: which slices of this source already succeeded? One index is enough.
CREATE INDEX IF NOT EXISTS idx_orphee_clipper_gemini_runs_source_chunk_status
  ON orphee_clipper_gemini_runs(source_id, chunk_index, status);
