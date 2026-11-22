-- Projects: every front journey (download, montage, AI clips) is a project saved server-side and
-- resumed at the right step.
-- ADDITIVE and IDEMPOTENT migration (replaying it has no effect): new tables, nullable columns.
-- Rollback: athena/initdb_down/79_orphee_projects.down.sql
--
-- Nothing is ever deleted: an archived project, a replaced or removed source and a set-aside selection
-- are MARKED (date and reason), never erased. The per-step state drafts (`states`) are rewritten on every
-- auto-save: they are drafts, not reference data (analyses, moments, scenes and renders keep their own
-- tables and history).

CREATE TABLE IF NOT EXISTS orphee_projects (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id     UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  type        TEXT NOT NULL
                CONSTRAINT chk_orphee_projects_type CHECK (type IN ('download', 'montage', 'clips_ai')),
  step        TEXT NOT NULL DEFAULT 'source'
                CONSTRAINT chk_orphee_projects_step CHECK (step IN ('source', 'selection', 'montage', 'launch', 'done')),
  status      TEXT NOT NULL DEFAULT 'active'
                CONSTRAINT chk_orphee_projects_status CHECK (status IN ('active', 'done', 'archived')),
  title       TEXT,
  -- Save counter: +1 on every REAL change (an identical save leaves it alone). Detects two tabs overwriting each other.
  revision    INTEGER NOT NULL DEFAULT 1,
  -- One JSON state per step: {"source": {"schema_version": 1, ...}, "selection": {...}, ...}
  states      JSONB NOT NULL DEFAULT '{}',
  -- The scene being edited (`montage` projects); for AI clips, each extract's scene lives on its selection.
  scene       JSONB,
  archived_at TIMESTAMPTZ,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_projects_user ON orphee_projects (user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_orphee_projects_user_status ON orphee_projects (user_id, status, updated_at DESC);

DROP TRIGGER IF EXISTS trg_orphee_projects_updated ON orphee_projects;
CREATE TRIGGER trg_orphee_projects_updated
BEFORE UPDATE ON orphee_projects
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- A project's sources (the URL plus what the front showed at "probe" time).
CREATE TABLE IF NOT EXISTS orphee_project_sources (
  id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id              UUID NOT NULL REFERENCES orphee_projects(id) ON DELETE CASCADE,
  position                INTEGER NOT NULL DEFAULT 0,
  url                     TEXT NOT NULL,
  platform                TEXT NOT NULL,
  title                   TEXT,
  channel_name            TEXT,
  duration_seconds        INTEGER,
  thumbnail_url           TEXT,
  -- The AI analysis range the user wants (NULL = the whole video).
  analysis_start_seconds  NUMERIC(10,3),
  analysis_end_seconds    NUMERIC(10,3),
  -- The last analysis launched for this source; earlier ones stay in the clipper history (orphee_clipper_sources.project_id).
  analysis_source_id      UUID REFERENCES orphee_clipper_sources(id) ON DELETE SET NULL,
  -- The range changed since this analysis: it must be redone.
  analysis_stale          BOOLEAN NOT NULL DEFAULT false,
  -- Previous URLs when the source was changed: [{"url", "replaced_at"}].
  url_history             JSONB NOT NULL DEFAULT '[]',
  removed_at              TIMESTAMPTZ,
  created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_project_sources_project ON orphee_project_sources (project_id, position);

DROP TRIGGER IF EXISTS trg_orphee_project_sources_updated ON orphee_project_sources;
CREATE TRIGGER trg_orphee_project_sources_updated
BEFORE UPDATE ON orphee_project_sources
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Selections: manual ranges, or kept AI moments. `segments` holds the bounds ADJUSTED by the user; the
-- moment Gemini proposed (orphee_clipper_moments) is never modified.
CREATE TABLE IF NOT EXISTS orphee_project_selections (
  id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id          UUID NOT NULL REFERENCES orphee_projects(id) ON DELETE CASCADE,
  project_source_id   UUID NOT NULL REFERENCES orphee_project_sources(id) ON DELETE CASCADE,
  kind                TEXT NOT NULL
                        CONSTRAINT chk_orphee_project_selections_kind CHECK (kind IN ('range', 'moment')),
  moment_id           UUID REFERENCES orphee_clipper_moments(id) ON DELETE SET NULL,
  position            INTEGER NOT NULL DEFAULT 0,
  label               TEXT,
  segments            JSONB NOT NULL,          -- [{"start": 12.0, "end": 41.5}, ...]
  -- The extract's montage in progress (kept when the bounds change).
  scene               JSONB,
  discarded_at        TIMESTAMPTZ,
  discarded_reason    TEXT,                    -- source_changed | source_removed | user
  created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_project_selections_project ON orphee_project_selections (project_id, position);
CREATE INDEX IF NOT EXISTS idx_orphee_project_selections_source ON orphee_project_selections (project_source_id);

DROP TRIGGER IF EXISTS trg_orphee_project_selections_updated ON orphee_project_selections;
CREATE TRIGGER trg_orphee_project_selections_updated
BEFORE UPDATE ON orphee_project_selections
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Attaching existing tasks to a project (optional: NULL for anything not launched from a project).
ALTER TABLE orphee_clipper_sources ADD COLUMN IF NOT EXISTS project_id UUID REFERENCES orphee_projects(id) ON DELETE SET NULL;
ALTER TABLE orphee_jobs            ADD COLUMN IF NOT EXISTS project_id UUID REFERENCES orphee_projects(id) ON DELETE SET NULL;
ALTER TABLE orphee_montage_batches ADD COLUMN IF NOT EXISTS project_id UUID REFERENCES orphee_projects(id) ON DELETE SET NULL;
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS project_id UUID REFERENCES orphee_projects(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_orphee_clipper_sources_project ON orphee_clipper_sources (project_id) WHERE project_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_orphee_jobs_project            ON orphee_jobs (project_id)            WHERE project_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_orphee_montage_batches_project ON orphee_montage_batches (project_id) WHERE project_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_orphee_montage_renders_project ON orphee_montage_renders (project_id) WHERE project_id IS NOT NULL;

-- When an analysis finished ("my tasks": active ones plus those finished less than 24 h ago).
-- `updated_at` does not fit: it moves on every read of the source (file retention). A trigger sets
-- it on a status change, so it is right whichever code path writes the row. Analyses that already finished
-- are not backfilled (they have no end date).
ALTER TABLE orphee_clipper_sources ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ;

CREATE OR REPLACE FUNCTION orphee_clipper_sources_finished() RETURNS trigger AS $$
BEGIN
  IF OLD.status IS DISTINCT FROM NEW.status THEN
    IF NEW.status IN ('analyzed', 'failed', 'cancelled', 'expired') THEN
      NEW.finished_at := now();
    ELSE
      NEW.finished_at := NULL;   -- relaunched: running again
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_orphee_clipper_sources_finished ON orphee_clipper_sources;
CREATE TRIGGER trg_orphee_clipper_sources_finished
BEFORE UPDATE ON orphee_clipper_sources
FOR EACH ROW EXECUTE FUNCTION orphee_clipper_sources_finished();
