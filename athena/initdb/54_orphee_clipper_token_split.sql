-- Gemini input and output tokens kept apart because output costs far more (services/pricing.py).
-- gemini_tokens stays the total, for display only.

ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS gemini_input_tokens  BIGINT,
  ADD COLUMN IF NOT EXISTS gemini_output_tokens BIGINT;
