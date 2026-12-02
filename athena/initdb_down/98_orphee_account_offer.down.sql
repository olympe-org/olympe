-- Rollback of 98: forgets the offers, the once-only free credits mark and the overage state. The credits
-- already given stay in the balances; the per-account limits (storage, renders) are untouched.
ALTER TABLE orphee_users DROP CONSTRAINT IF EXISTS orphee_users_offer_check;
ALTER TABLE orphee_users DROP COLUMN IF EXISTS storage_over_since;
ALTER TABLE orphee_users DROP COLUMN IF EXISTS free_credits_granted_at;
ALTER TABLE orphee_users DROP COLUMN IF EXISTS offer_changed_at;
ALTER TABLE orphee_users DROP COLUMN IF EXISTS offer;
