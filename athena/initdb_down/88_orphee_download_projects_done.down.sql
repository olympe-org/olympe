UPDATE orphee_projects p SET step = b.step, furthest_step = b.furthest_step, status = b.status
FROM orphee_projects_step_backup_88 b WHERE p.id = b.project_id;
DROP TABLE IF EXISTS orphee_projects_step_backup_88;
