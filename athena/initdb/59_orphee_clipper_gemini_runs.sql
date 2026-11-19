-- Historique des appels Gemini du clipper (un run = un appel detect_contents
-- facturé). orphee_clipper_sources.gemini_raw_text/gemini_contents_raw ne
-- gardent que le DERNIER appel (écrasés à chaque /retry force=true) — sans
-- cette table, un run forcé qui rappelle Gemini plusieurs fois (test de
-- variabilité/stabilité) ne laisse aucune trace des réponses précédentes,
-- rendant impossible toute comparaison entre runs après coup.

CREATE TABLE IF NOT EXISTS orphee_clipper_gemini_runs (
  id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id UUID NOT NULL REFERENCES orphee_clipper_sources(id) ON DELETE CASCADE,

  raw_text      TEXT,
  contents_raw  JSONB,

  input_tokens    BIGINT,
  output_tokens   BIGINT,
  thinking_tokens BIGINT,

  gemini_model   TEXT,
  prompt_version TEXT,

  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_orphee_clipper_gemini_runs_source_id
  ON orphee_clipper_gemini_runs(source_id, created_at);
