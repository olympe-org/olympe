-- DATA migration: old "Télécharger" projects whose every source has a ready file move to step `done`.
-- Deletes nothing; the previous step and status are kept, so the rollback restores them exactly.
-- IDEMPOTENT. Rollback: athena/initdb_down/88_orphee_download_projects_done.down.sql
--
-- A source is "ready" when the SAME project has a finished download of exactly its address whose
-- file is still on the server. An address written differently is left alone.

CREATE TABLE IF NOT EXISTS orphee_projects_step_backup_88 (
  project_id     UUID PRIMARY KEY REFERENCES orphee_projects(id) ON DELETE CASCADE,
  step           TEXT NOT NULL,
  furthest_step  TEXT,
  status         TEXT NOT NULL,
  migrated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

WITH ready AS (
  SELECT p.id, p.step, p.furthest_step, p.status FROM orphee_projects p
  WHERE p.type = 'download' AND p.status = 'active' AND p.step <> 'done'
    AND EXISTS (SELECT 1 FROM orphee_project_sources s WHERE s.project_id = p.id AND s.removed_at IS NULL)
    AND NOT EXISTS (
      SELECT 1 FROM orphee_project_sources s
      WHERE s.project_id = p.id AND s.removed_at IS NULL
        AND NOT EXISTS (
          SELECT 1 FROM orphee_jobs j
          WHERE j.project_id = p.id AND j.source_url = s.url AND j.status = 'done' AND j.file_state = 'available'))
), saved AS (
  INSERT INTO orphee_projects_step_backup_88 (project_id, step, furthest_step, status)
  SELECT id, step, furthest_step, status FROM ready ON CONFLICT (project_id) DO NOTHING
  RETURNING project_id
)
UPDATE orphee_projects SET step = 'done', furthest_step = 'done', status = 'done'
WHERE id IN (SELECT project_id FROM saved);
