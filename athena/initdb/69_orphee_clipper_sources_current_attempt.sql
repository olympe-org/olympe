-- Numéro de tentative courante (brief phase A, résistance, suite,
-- 2026-11-18, point 2) — posé en tête de run_analysis, lu par
-- clipper_store._update_step pour taguer l'historique par étape
-- (orphee_clipper_step_history) sans avoir à faire passer `attempt` en
-- paramètre explicite à travers toute la pile d'appels existante.

ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS current_attempt INTEGER NOT NULL DEFAULT 1;
