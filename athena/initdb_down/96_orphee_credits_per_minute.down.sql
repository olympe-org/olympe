-- Rollback of 96: forgets what each analysis cost and the credits debited per period. The balances (quota,
-- bonus) are untouched; the periods go back to counting one credit per successful analysis.
ALTER TABLE orphee_clipper_usage DROP COLUMN IF EXISTS credits_consumed;
ALTER TABLE orphee_clipper_sources DROP COLUMN IF EXISTS analysis_credits;
