-- Moment versioning: a forced retry never deletes moments, since clip settings and renders stay
-- attached to them. Each run keeps its own, and former ones are marked superseded.

ALTER TABLE orphee_clipper_moments
  ADD COLUMN IF NOT EXISTS gemini_run_id UUID REFERENCES orphee_clipper_gemini_runs(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS superseded_at TIMESTAMPTZ;

-- Most reads only list active moments (superseded_at IS NULL), hence this partial index.
CREATE INDEX IF NOT EXISTS idx_orphee_clipper_moments_active
  ON orphee_clipper_moments(source_id)
  WHERE superseded_at IS NULL;

-- The Gemini run that produced the stored answer, so that a retry without Gemini links the moments it
-- recomputes to the right run.
ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS gemini_run_id UUID REFERENCES orphee_clipper_gemini_runs(id) ON DELETE SET NULL;
