-- Analysis credits counted per minute (2 per minute analysed, rounded up) instead of 1 per analysis.
-- ADDITIVE and IDEMPOTENT. Rollback: athena/initdb_down/96_...
-- No account is converted: `clipper_monthly_quota` and `clipper_bonus_credits` keep their numbers, which now
-- count credits (before: analyses, at 1 credit each).

-- What an analysis costs, fixed when it is launched (announced = debited, whatever changes after). NULL on
-- older rows: they were debited 1 credit.
ALTER TABLE orphee_clipper_sources ADD COLUMN IF NOT EXISTS analysis_credits INTEGER;

-- Credits debited in the period (quota and bonus together), what `quota - credits_consumed` needs now that
-- an analysis weighs more than 1. Older rows: 1 per successful analysis, which is what they were.
ALTER TABLE orphee_clipper_usage ADD COLUMN IF NOT EXISTS credits_consumed INTEGER;
UPDATE orphee_clipper_usage SET credits_consumed = analyses_succeeded WHERE credits_consumed IS NULL;
ALTER TABLE orphee_clipper_usage ALTER COLUMN credits_consumed SET DEFAULT 0;
ALTER TABLE orphee_clipper_usage ALTER COLUMN credits_consumed SET NOT NULL;
