-- Rollback of 94: forgets what each download weighed in the total duration of an account.
ALTER TABLE orphee_jobs DROP COLUMN IF EXISTS dl_counted_seconds;
