-- Clipper quota and credits:
-- - no reservation or refund: only a SUCCESSFUL analysis with content consumes credit (the period
--   quota first, then the bonus);
-- - the bonus balance lives on the account and never resets, unlike the usage of a period;
-- - usage is stored per period (period_start, period_end), which allows non calendar billing cycles.

-- ── Bonus balance on the account ────────────────────────────────────────────

ALTER TABLE orphee_users
  ADD COLUMN IF NOT EXISTS clipper_bonus_credits INTEGER NOT NULL DEFAULT 0;

ALTER TABLE orphee_users
  DROP CONSTRAINT IF EXISTS chk_orphee_users_clipper_bonus_credits_non_negative;
ALTER TABLE orphee_users
  ADD CONSTRAINT chk_orphee_users_clipper_bonus_credits_non_negative CHECK (clipper_bonus_credits >= 0);


-- ── History of bonus adjustments (who, how much, when, why) ─────────────────

CREATE TABLE IF NOT EXISTS orphee_clipper_credit_adjustments (
  id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  delta      INTEGER NOT NULL,
  reason     TEXT NOT NULL,
  granted_by UUID NOT NULL REFERENCES orphee_users(id) ON DELETE SET NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_orphee_clipper_credit_adjustments_user_id ON orphee_clipper_credit_adjustments(user_id);


-- ── orphee_clipper_usage: per period, with new counters ─────────────────────

ALTER TABLE orphee_clipper_usage
  ADD COLUMN IF NOT EXISTS period_start DATE,
  ADD COLUMN IF NOT EXISTS period_end   DATE,
  ADD COLUMN IF NOT EXISTS analyses_launched    INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS analyses_succeeded   INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS analyses_failed      INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS analyses_empty       INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS bonus_consumed       INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS contents_proposed    INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS contents_selected    INTEGER NOT NULL DEFAULT 0, -- not used yet, 0
  ADD COLUMN IF NOT EXISTS clips_generated      INTEGER NOT NULL DEFAULT 0, -- not used yet, 0
  ADD COLUMN IF NOT EXISTS gemini_input_tokens    BIGINT NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS gemini_output_tokens   BIGINT NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS gemini_thinking_tokens BIGINT NOT NULL DEFAULT 0;

-- Backfill of existing rows (year_month -> period_start/end). Former tokens were not split, so they
-- count as output tokens, the most expensive and therefore safest assumption.
UPDATE orphee_clipper_usage
SET period_start = to_date(year_month, 'YYYY-MM'),
    period_end   = to_date(year_month, 'YYYY-MM') + INTERVAL '1 month',
    analyses_launched  = analyses_count,
    analyses_succeeded = analyses_count,
    gemini_output_tokens = gemini_tokens
WHERE period_start IS NULL;

ALTER TABLE orphee_clipper_usage
  ALTER COLUMN period_start SET NOT NULL,
  ALTER COLUMN period_end   SET NOT NULL;

ALTER TABLE orphee_clipper_usage DROP CONSTRAINT IF EXISTS orphee_clipper_usage_pkey;
ALTER TABLE orphee_clipper_usage ADD PRIMARY KEY (user_id, period_start);

ALTER TABLE orphee_clipper_usage
  DROP COLUMN IF EXISTS year_month,
  DROP COLUMN IF EXISTS analyses_count,
  DROP COLUMN IF EXISTS gemini_tokens;
