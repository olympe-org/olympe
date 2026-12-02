-- Offer attached to an account, once-only free credits, and the storage overage state.
-- ADDITIVE and IDEMPOTENT. Rollback: athena/initdb_down/98_orphee_account_offer.down.sql
--   offer                   NULL = never attached (the global limits apply)
--   free_credits_granted_at  the 60 free credits are given ONCE, never again if the account comes back to "free"
--   storage_over_since       since when the account is over its storage quota (NULL = not over): the oldest
--                            videos are removed STORAGE_OVERAGE_GRACE_DAYS after this date, the account is warned
ALTER TABLE orphee_users ADD COLUMN IF NOT EXISTS offer TEXT;
ALTER TABLE orphee_users ADD COLUMN IF NOT EXISTS offer_changed_at TIMESTAMPTZ;
ALTER TABLE orphee_users ADD COLUMN IF NOT EXISTS free_credits_granted_at TIMESTAMPTZ;
ALTER TABLE orphee_users ADD COLUMN IF NOT EXISTS storage_over_since TIMESTAMPTZ;
DO $$ BEGIN
  ALTER TABLE orphee_users ADD CONSTRAINT orphee_users_offer_check CHECK (offer IN ('free', 'creator', 'pro'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
