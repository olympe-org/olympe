-- The score is an integer from 0 to 100 (services/prompts/clipper_moments.py), which NUMERIC(4,3)
-- cannot store.

ALTER TABLE orphee_clipper_moments
  ALTER COLUMN score TYPE INTEGER USING round(score)::integer;
