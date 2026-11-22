-- Rollback of 79_orphee_projects.sql. Run it BY HAND, never automatically: this folder is not read by the
-- database initialisation.
-- WARNING: deletes ALL projects (sources, selections, states, scene drafts) and the analyses' end dates.
-- Analyses, moments, downloads, renders and videos are not touched (only their link to a project goes).
-- Export first if needed.

DROP TRIGGER IF EXISTS trg_orphee_clipper_sources_finished ON orphee_clipper_sources;
DROP FUNCTION IF EXISTS orphee_clipper_sources_finished();
ALTER TABLE orphee_clipper_sources DROP COLUMN IF EXISTS finished_at;

-- Task attachments (the partial indexes go with the columns).
ALTER TABLE orphee_montage_renders DROP COLUMN IF EXISTS project_id;
ALTER TABLE orphee_montage_batches DROP COLUMN IF EXISTS project_id;
ALTER TABLE orphee_jobs            DROP COLUMN IF EXISTS project_id;
ALTER TABLE orphee_clipper_sources DROP COLUMN IF EXISTS project_id;

DROP TABLE IF EXISTS orphee_project_selections;
DROP TABLE IF EXISTS orphee_project_sources;
DROP TABLE IF EXISTS orphee_projects;
