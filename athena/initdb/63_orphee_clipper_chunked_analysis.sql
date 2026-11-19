-- Analyse par tranches (brief qualité, suite, 2026-11-17, CLIPPER_ANALYSIS_
-- MODE=chunked) : un appel Gemini par tranche plutôt qu'un seul sur la
-- vidéo entière. Chaque tranche reste UNE ligne distincte dans
-- orphee_clipper_gemini_runs (jamais regroupées) — nullable : NULL pour le
-- mode "single" existant, qui reste disponible pour comparer.

ALTER TABLE orphee_clipper_gemini_runs
  ADD COLUMN IF NOT EXISTS chunk_index          INTEGER,
  ADD COLUMN IF NOT EXISTS chunk_start_seconds   NUMERIC(10,3),
  ADD COLUMN IF NOT EXISTS chunk_end_seconds     NUMERIC(10,3);
