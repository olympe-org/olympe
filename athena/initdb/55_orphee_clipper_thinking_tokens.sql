-- Tokens de réflexion Gemini ("thinking"), facturés au tarif de sortie mais
-- suivis à part pour la visibilité admin (voir services/pricing.py).

ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS gemini_thinking_tokens BIGINT;
