-- Langue audio choisie à l'analyse (distincte de la langue des sous-titres,
-- choisie par clip au montage — voir orphee_clipper_clip_settings.subtitles,
-- JSONB, pas de migration nécessaire pour ça).

ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS audio_language_requested TEXT,
  ADD COLUMN IF NOT EXISTS audio_language_used      TEXT,
  ADD COLUMN IF NOT EXISTS audio_language_fallback   BOOLEAN NOT NULL DEFAULT FALSE;
