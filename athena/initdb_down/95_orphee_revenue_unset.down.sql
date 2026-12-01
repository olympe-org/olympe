-- Rollback of 95: a revenue never entered reads 0 again.
UPDATE orphee_metrics SET money_earned = 0 WHERE money_earned IS NULL;
ALTER TABLE orphee_metrics ALTER COLUMN money_earned SET DEFAULT 0;
ALTER TABLE orphee_metrics ALTER COLUMN money_earned SET NOT NULL;
