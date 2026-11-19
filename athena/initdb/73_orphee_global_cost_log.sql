-- Journal global des coûts IA réels (phase B, tâche 3, 2026-11-18) — une
-- ligne par appel facturé (Gemini détection, Gemini verify, Whisper),
-- TOUS utilisateurs confondus : seule source fiable pour les plafonds
-- budgétaires journalier/mensuel globaux (orphee_clipper_usage est déjà
-- bucketé par utilisateur+mois, pas adapté à une somme globale par jour).

CREATE TABLE IF NOT EXISTS orphee_global_cost_log (
  id          BIGSERIAL PRIMARY KEY,
  occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  source      TEXT NOT NULL,            -- 'gemini_whisper' | 'verify'
  usd_amount  NUMERIC(12, 6) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orphee_global_cost_log_occurred_at ON orphee_global_cost_log (occurred_at);
