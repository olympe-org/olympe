-- Audio language chosen for the analysis (distinct from the subtitle language chosen per clip).

ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS audio_language_requested TEXT,
  ADD COLUMN IF NOT EXISTS audio_language_used      TEXT,
  ADD COLUMN IF NOT EXISTS audio_language_fallback   BOOLEAN NOT NULL DEFAULT FALSE;
