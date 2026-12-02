-- Which Orphée migrations a database has (read only). See deploiement.md.
SELECT v.n AS migration, CASE WHEN v.present THEN 'en place' ELSE 'MANQUE' END AS etat FROM (VALUES
 (79, to_regclass('orphee_projects') IS NOT NULL), (80, to_regclass('orphee_video_shares') IS NOT NULL),
 (81, to_regclass('orphee_user_settings') IS NOT NULL), (82, to_regclass('orphee_youtube_search_cache') IS NOT NULL),
 (83, to_regclass('orphee_clipper_moment_publication') IS NOT NULL),
 (84, EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='orphee_projects' AND column_name='furthest_step')),
 (85, EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='orphee_jobs' AND column_name='quality')),
 (86, to_regclass('orphee_sessions') IS NOT NULL),
 (87, EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='orphee_jobs' AND column_name='removed_at')),
 (88, to_regclass('orphee_projects_step_backup_88') IS NOT NULL), (89, to_regclass('orphee_incidents') IS NOT NULL),
 (90, to_regclass('orphee_admin_access_log') IS NOT NULL), (91, to_regclass('orphee_data_export_events') IS NOT NULL),
 (92, to_regclass('orphee_deleted_accounts') IS NOT NULL),
 (93, EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='orphee_jobs' AND column_name='width')),
 (94, EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='orphee_jobs' AND column_name='dl_counted_seconds')),
 (95, EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='orphee_metrics' AND column_name='money_earned' AND is_nullable='YES')),
 (96, EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='orphee_clipper_usage' AND column_name='credits_consumed')),
 (97, EXISTS (SELECT 1 FROM orphee_admin_settings WHERE setting_key='migration_97_credits_x60')),
 (98, EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='orphee_users' AND column_name='storage_over_since'))
) AS v(n, present) ORDER BY 1;
