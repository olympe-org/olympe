-- ONE-TIME conversion of the existing credits to the per-minute rule: an analysis was 1 credit, it is
-- now about 30 minutes = 60 credits (decision of 01/12, accounts of the owner and of test only).
-- Needs migration 96. IDEMPOTENT: the first run converts and leaves a marker, a later run changes nothing.
-- Rollback: athena/initdb_down/97_... (divides by 60: exact only while nothing moved since).
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM orphee_admin_settings WHERE setting_key = 'migration_97_credits_x60') THEN
    RAISE NOTICE 'migration 97 already applied: nothing converted';
    RETURN;
  END IF;
  INSERT INTO orphee_admin_settings (setting_key, version, value) VALUES ('migration_97_credits_x60', 1, '60'::jsonb);

  UPDATE orphee_users SET clipper_monthly_quota = clipper_monthly_quota * 60,
                          clipper_bonus_credits = clipper_bonus_credits * 60;
  UPDATE orphee_clipper_usage SET credits_consumed = credits_consumed * 60, bonus_consumed = bonus_consumed * 60;
  -- The history shown to the user, in the same unit as the balances.
  UPDATE orphee_credit_movements SET credits = credits * 60, balance_after = balance_after * 60;

  -- The quota given to NEW accounts, if an administrator ever set one: a new version, as the settings are kept.
  INSERT INTO orphee_admin_settings (setting_key, version, value)
  SELECT s.setting_key, s.version + 1, to_jsonb((s.value #>> '{}')::numeric * 60)
  FROM orphee_admin_settings s
  WHERE s.setting_key = 'clipper_default_monthly_quota'
    AND s.version = (SELECT max(version) FROM orphee_admin_settings WHERE setting_key = 'clipper_default_monthly_quota')
    AND jsonb_typeof(s.value) = 'number';
END $$;
