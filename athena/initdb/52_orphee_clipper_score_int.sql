-- Le score du nouveau prompt "contenus" est un entier 0-100 (voir
-- services/prompts/clipper_moments.py), pas une fraction 0-1 : NUMERIC(4,3)
-- (1 chiffre avant la virgule max) ne peut même pas stocker 85. En pratique
-- la table est vide à ce stade (aucune vraie analyse Gemini n'a encore
-- tourné), donc une conversion directe est sans risque.

ALTER TABLE orphee_clipper_moments
  ALTER COLUMN score TYPE INTEGER USING round(score)::integer;
