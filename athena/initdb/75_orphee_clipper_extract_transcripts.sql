-- Transcription Whisper PAR EXTRAIT sélectionné (phase C, tâche 5,
-- 2026-11-18) — distincte de la transcription PLEINE VIDÉO faite pendant
-- l'analyse (orphee_clipper_sources.transcript_words_raw, utilisée pour le
-- recalage des bornes) : ici, un admin/utilisateur demande explicitement des
-- sous-titres pour UN moment précis, potentiellement dans une langue cible.
--
-- Clé de cache (moment_id, start_seconds, end_seconds, subtitle_language,
-- transcribe_model) : une reprise (échec transitoire relancé, worker mort)
-- qui retombe exactement sur la même configuration réutilise le résultat
-- déjà en base plutôt que de rappeler Whisper (brief : "jamais retranscrire
-- un extrait déjà fait avec la même config"). subtitle_language NULL =
-- langue audio d'origine (pas de traduction demandée).

CREATE TABLE IF NOT EXISTS orphee_clipper_extract_transcripts (
  id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  moment_id           UUID NOT NULL REFERENCES orphee_clipper_moments(id) ON DELETE CASCADE,

  start_seconds       NUMERIC(10,3) NOT NULL,
  end_seconds         NUMERIC(10,3) NOT NULL,
  subtitle_language   TEXT,
  transcribe_model    TEXT NOT NULL,

  status              TEXT NOT NULL DEFAULT 'pending'
                        CONSTRAINT chk_orphee_clipper_extract_transcripts_status
                        CHECK (status IN ('pending', 'running', 'done', 'failed')),
  words               JSONB,             -- recalés sur la timeline SOURCE (comme transcript_words_raw)
  minutes_transcribed NUMERIC(8,3),
  cost_estimate       NUMERIC(12,6),
  error               TEXT,
  error_code          TEXT,

  created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at         TIMESTAMPTZ

);

CREATE INDEX IF NOT EXISTS idx_orphee_clipper_extract_transcripts_moment ON orphee_clipper_extract_transcripts (moment_id);

-- Un index UNIQUE "normal" sur subtitle_language traiterait deux lignes
-- NULL (langue d'origine, le cas le plus fréquent) comme NON en conflit —
-- PostgreSQL ne considère jamais deux NULL égaux dans une contrainte
-- d'unicité. COALESCE(..., '') force la comparaison à traiter "pas de
-- traduction" comme UNE seule valeur, pour que le cache (moment, plage,
-- langue, modèle) fonctionne aussi dans ce cas, le plus courant.
CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_clipper_extract_transcripts_cache_key
  ON orphee_clipper_extract_transcripts (moment_id, start_seconds, end_seconds, COALESCE(subtitle_language, ''), transcribe_model);
