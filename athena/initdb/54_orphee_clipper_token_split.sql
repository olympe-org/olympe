-- Tokens Gemini d'entrée/sortie séparés : le coût de sortie est nettement
-- plus élevé (voir services/pricing.py), les confondre sous-estime le coût
-- réel d'une analyse. gemini_tokens (déjà existant) reste le total, pratique
-- pour l'affichage, mais n'est plus la base du calcul de coût.

ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS gemini_input_tokens  BIGINT,
  ADD COLUMN IF NOT EXISTS gemini_output_tokens BIGINT;
