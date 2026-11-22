-- The furthest step a project has reached: any step ALREADY reached can be gone back to without losing
-- anything, and the front uses this to know which ones are clickable.
-- ADDITIVE and IDEMPOTENT migration. Rollback: athena/initdb_down/84_orphee_projects_furthest_step.down.sql
--
-- Existing projects are not backfilled (the migration writes no data): while the column is empty, the API
-- takes the current step as the furthest one known.
ALTER TABLE orphee_projects ADD COLUMN IF NOT EXISTS furthest_step TEXT
  CONSTRAINT chk_orphee_projects_furthest_step CHECK (furthest_step IN ('source', 'selection', 'montage', 'launch', 'done'));
