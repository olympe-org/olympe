-- ── Orphée: AI clipper, content translations ────────────────────────────────
--
-- One translation per (content, language). Subtitles have their own timecodes, so they can be edited
-- without touching the original transcript.

CREATE TABLE IF NOT EXISTS orphee_clipper_translations (
  id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  content_id UUID NOT NULL REFERENCES orphee_clipper_moments(id) ON DELETE CASCADE,
  language   TEXT NOT NULL, -- target code (e.g. "en"), never the original language

  phrases     JSONB NOT NULL DEFAULT '[]', -- [{ "start", "end", "text" }, ...] translated subtitles
  title       TEXT,
  hook        TEXT,
  description TEXT,
  hashtags    TEXT[] NOT NULL DEFAULT '{}',

  edited BOOLEAN NOT NULL DEFAULT FALSE, -- edited by hand after the automatic translation

  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_clipper_translations ON orphee_clipper_translations(content_id, language);

DROP TRIGGER IF EXISTS trg_orphee_clipper_translations_updated ON orphee_clipper_translations;
CREATE TRIGGER trg_orphee_clipper_translations_updated
BEFORE UPDATE ON orphee_clipper_translations
FOR EACH ROW EXECUTE FUNCTION set_updated_at();
