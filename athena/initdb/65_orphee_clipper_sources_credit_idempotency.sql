-- Credit idempotency: the queue may run an analysis again, which must never debit twice.

ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS credit_consumed_at TIMESTAMPTZ;
