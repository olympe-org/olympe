-- Garde-fou de cohérence tranche (brief phase A, résistance, suite,
-- 2026-11-18, point 1) : une tranche 'done' n'est réutilisable à la reprise
-- que si modèle/version de prompt/thinking_level/langue audio sont
-- IDENTIQUES à la tentative courante (sinon : fusion de résultats
-- incohérents si la config a changé entre deux tentatives, ex. .env modifié
-- entre temps). La langue n'était pas encore sur cette table.

ALTER TABLE orphee_clipper_gemini_runs
  ADD COLUMN IF NOT EXISTS audio_language TEXT;
