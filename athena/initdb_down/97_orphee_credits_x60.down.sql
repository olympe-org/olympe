-- Rollback of 97: divides the credits by 60 again (whole credits only, rounded down: exact as long as no analysis
-- was debited at the per-minute price since) and removes the marker, so that 97 can be applied again.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM orphee_admin_settings WHERE setting_key = 'migration_97_credits_x60') THEN
    RAISE NOTICE 'migration 97 not applied: nothing converted back';
    RETURN;
  END IF;
  UPDATE orphee_users SET clipper_monthly_quota = clipper_monthly_quota / 60, clipper_bonus_credits = clipper_bonus_credits / 60;
  UPDATE orphee_clipper_usage SET credits_consumed = credits_consumed / 60, bonus_consumed = bonus_consumed / 60;
  UPDATE orphee_credit_movements SET credits = credits / 60, balance_after = balance_after / 60;
  INSERT INTO orphee_admin_settings (setting_key, version, value)
  SELECT s.setting_key, s.version + 1, to_jsonb(floor((s.value #>> '{}')::numeric / 60))
  FROM orphee_admin_settings s
  WHERE s.setting_key = 'clipper_default_monthly_quota'
    AND s.version = (SELECT max(version) FROM orphee_admin_settings WHERE setting_key = 'clipper_default_monthly_quota')
    AND jsonb_typeof(s.value) = 'number';
  DELETE FROM orphee_admin_settings WHERE setting_key = 'migration_97_credits_x60';
END $$;
