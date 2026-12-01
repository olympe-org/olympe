-- ── Orphée: AI clipper, from "moments" to "contents" ────────────────────────
--
-- A content has a format (solo | compilation | short) and an ordered list of {start, end} segments.
-- JSONB rather than a table: segments are always loaded with their content, never queried alone.

ALTER TABLE orphee_clipper_moments
  ADD COLUMN IF NOT EXISTS format       TEXT,
  ADD COLUMN IF NOT EXISTS theme        TEXT,
  ADD COLUMN IF NOT EXISTS segments     JSONB,
  ADD COLUMN IF NOT EXISTS monetizable  BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS reason       TEXT; -- admin debugging only, never shown to users

-- Best effort: turns the existing start_seconds/end_seconds into a single segment before dropping
-- those columns.
UPDATE orphee_clipper_moments
SET format = 'solo',
    segments = jsonb_build_array(jsonb_build_object('start', start_seconds, 'end', end_seconds))
WHERE segments IS NULL AND start_seconds IS NOT NULL;

ALTER TABLE orphee_clipper_moments
  DROP CONSTRAINT IF EXISTS chk_orphee_clipper_moments_format;
ALTER TABLE orphee_clipper_moments
  ADD CONSTRAINT chk_orphee_clipper_moments_format CHECK (format IN ('solo', 'compilation', 'short'));

ALTER TABLE orphee_clipper_moments
  DROP COLUMN IF EXISTS start_seconds,
  DROP COLUMN IF EXISTS end_seconds;


-- ── Orphée: AI clipper, prompt version used by each analysis ────────────────

ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS prompt_version TEXT;
