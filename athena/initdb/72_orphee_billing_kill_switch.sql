-- Disjoncteur de facturation (phase B, tâche 3, 2026-11-18) : quand un
-- fournisseur IA (Gemini/Whisper) répond 402 (solde prépayé épuisé),
-- TOUTES les nouvelles analyses doivent être refusées jusqu'à un
-- réarmement explicite d'un admin — jamais automatique (une réussite
-- isolée ailleurs ne doit pas rouvrir le service tout seul).
--
-- Colonnes ajoutées à orphee_metrics (table à une seule ligne, déjà
-- utilisée pour gemini_alert_sent) plutôt qu'une nouvelle table : même
-- nature (un seul état global, jamais par utilisateur).

ALTER TABLE orphee_metrics
  ADD COLUMN IF NOT EXISTS billing_kill_switch_active     BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS billing_kill_switch_reason      TEXT,
  ADD COLUMN IF NOT EXISTS billing_kill_switch_opened_at   TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS billing_kill_switch_rearmed_by  UUID,
  ADD COLUMN IF NOT EXISTS billing_kill_switch_rearmed_at  TIMESTAMPTZ;
