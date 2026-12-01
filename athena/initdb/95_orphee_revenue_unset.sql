-- The revenue (`orphee_metrics.money_earned`) is NULL until an administrator enters it.
-- IDEMPOTENT. Rollback: athena/initdb_down/95_...
-- The 0 the column received by default becomes NULL, ONCE (while the column still has its default):
-- a 0 entered later on is kept, even if this file is applied again.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns
             WHERE table_schema = current_schema() AND table_name = 'orphee_metrics'
               AND column_name = 'money_earned' AND is_nullable = 'NO') THEN
    ALTER TABLE orphee_metrics ALTER COLUMN money_earned DROP NOT NULL;
    ALTER TABLE orphee_metrics ALTER COLUMN money_earned DROP DEFAULT;
    UPDATE orphee_metrics SET money_earned = NULL WHERE money_earned = 0;
  END IF;
END $$;
