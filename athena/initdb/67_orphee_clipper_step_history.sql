-- Historique des étapes PAR TENTATIVE (brief phase A, résistance, suite,
-- 2026-11-18), visible admin — additif : orphee_clipper_sources.steps reste
-- la logique de reprise actuelle (statut courant, inchangée), cette table
-- ne fait qu'empiler ce que chaque tentative y écrase.

CREATE TABLE IF NOT EXISTS orphee_clipper_step_history (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id   UUID NOT NULL REFERENCES orphee_clipper_sources(id) ON DELETE CASCADE,
  step        TEXT NOT NULL,
  attempt     INTEGER NOT NULL,
  status      TEXT NOT NULL CHECK (status IN ('running', 'done', 'failed', 'skipped')),
  started_at  TIMESTAMPTZ,
  finished_at TIMESTAMPTZ,
  error_code  TEXT,
  message     TEXT,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (source_id, step, attempt)
);

CREATE INDEX IF NOT EXISTS idx_orphee_clipper_step_history_source_id
  ON orphee_clipper_step_history(source_id, attempt, step);
