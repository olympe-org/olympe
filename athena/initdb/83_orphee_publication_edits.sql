-- Publication texts edited by the user (title, description, hashtags of a clipper content).
-- ADDITIVE and IDEMPOTENT migration. Rollback: athena/initdb_down/83_orphee_publication_edits.down.sql
--
-- The original proposal (orphee_clipper_moments.publish_*, verification corrections, cached translations)
-- is NEVER modified: each edit by the user adds a row here (versioning) and the latest one for
-- (content, language) counts. `reverted` means back to the AI proposal (the row stays in the history).
-- `language` is the publication language (the render's subtitles'); '' means the original language / no subtitles.

CREATE TABLE IF NOT EXISTS orphee_clipper_moment_publication (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  moment_id   UUID NOT NULL REFERENCES orphee_clipper_moments(id) ON DELETE CASCADE,
  user_id     UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  language    TEXT NOT NULL DEFAULT '',
  title       TEXT,
  description TEXT,
  hashtags    TEXT[] NOT NULL DEFAULT '{}',
  reverted    BOOLEAN NOT NULL DEFAULT false,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_moment_publication_latest
  ON orphee_clipper_moment_publication (moment_id, language, created_at DESC);
