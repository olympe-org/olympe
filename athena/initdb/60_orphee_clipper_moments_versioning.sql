-- Versionnement des moments clipper (brief variabilité, suite) : un /retry
-- force=true ne doit JAMAIS supprimer les moments existants — clip_settings
-- et les rendus (orphee_jobs.moment_id) y restent attachés même après un
-- nouveau run Gemini. À la place, chaque run garde ses propres moments ;
-- l'ancien run est marqué « remplacé » plutôt qu'effacé.

ALTER TABLE orphee_clipper_moments
  ADD COLUMN IF NOT EXISTS gemini_run_id UUID REFERENCES orphee_clipper_gemini_runs(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS superseded_at TIMESTAMPTZ;

-- Les endpoints ne listent que les moments actifs (superseded_at IS NULL)
-- par défaut — index partiel, c'est l'immense majorité des lectures.
CREATE INDEX IF NOT EXISTS idx_orphee_clipper_moments_active
  ON orphee_clipper_moments(source_id)
  WHERE superseded_at IS NULL;

-- Pointeur vers le run Gemini qui a produit gemini_contents_raw/gemini_raw_text
-- (toujours écrasés, eux) — permet à une reprise qui NE rejoue PAS Gemini
-- (ex. /retry ciblé sur whisper ou thumbnails) de savoir à quel run_id
-- rattacher les moments recalculés, sans en recréer un.
ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS gemini_run_id UUID REFERENCES orphee_clipper_gemini_runs(id) ON DELETE SET NULL;
