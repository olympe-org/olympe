-- Montage, phase M3 : traduction des sous-titres et des textes d'un contenu.
-- Migration additive uniquement.
--
-- 1. Sous-titres traduits PAR EXTRAIT TRANSCRIT : une ligne par
--    (transcription d'extrait, langue cible, modèle) — clé de cache, jamais
--    retraduit à la reprise. Ligne posée en 'pending' AVANT l'appel au
--    modèle (un appel interrompu reste visible admin comme potentiellement
--    facturé), passée en 'done' dès la réponse reçue.
CREATE TABLE IF NOT EXISTS orphee_clipper_extract_translations (
  id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  extract_transcript_id UUID NOT NULL REFERENCES orphee_clipper_extract_transcripts(id) ON DELETE CASCADE,
  language              TEXT NOT NULL,
  model                 TEXT NOT NULL,
  status                TEXT NOT NULL DEFAULT 'pending'
                          CONSTRAINT chk_orphee_clipper_extract_translations_status
                          CHECK (status IN ('pending', 'done', 'failed')),
  phrases               JSONB,          -- [{ "start", "end", "text" }] traduites, timeline SOURCE
  input_tokens          INTEGER,
  output_tokens         INTEGER,
  thinking_tokens       INTEGER,
  cost_estimate         NUMERIC(12,6),  -- admin seulement
  error                 TEXT,
  created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at           TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_clipper_extract_translations_cache_key
  ON orphee_clipper_extract_translations (extract_transcript_id, language, model);

-- 2. Textes traduits d'un contenu (titre, accroche, description, hashtags)
--    dans orphee_clipper_translations (table réservée, déjà unique par
--    (content_id, language)) : on y ajoute le modèle et le coût (admin).
ALTER TABLE orphee_clipper_translations
  ADD COLUMN IF NOT EXISTS model           TEXT,
  ADD COLUMN IF NOT EXISTS input_tokens    INTEGER,
  ADD COLUMN IF NOT EXISTS output_tokens   INTEGER,
  ADD COLUMN IF NOT EXISTS thinking_tokens INTEGER,
  ADD COLUMN IF NOT EXISTS cost_estimate   NUMERIC(12,6);
