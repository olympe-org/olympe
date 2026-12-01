-- Gemini thinking tokens, billed at the output rate and tracked apart for admins.

ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS gemini_thinking_tokens BIGINT;
