-- Garde d'idempotence du crédit (brief phase A, point 8) : la file
-- d'attente peut ré-exécuter la même analyse (échec transitoire relancé,
-- reprise après mort du worker) — db_record_success ne doit jamais
-- consommer deux fois le quota/bonus d'une même source.

ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS credit_consumed_at TIMESTAMPTZ;
