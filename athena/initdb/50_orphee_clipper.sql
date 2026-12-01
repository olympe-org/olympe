-- ── Orphée: AI clipper, sources ─────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS orphee_clipper_sources (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id     UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,

  url                 TEXT NOT NULL, -- normalised URL (tracking removed)
  source_webpage_url  TEXT,          -- yt-dlp's canonical URL, used to credit the short
  platform            TEXT NOT NULL,
  channel_id          TEXT,
  channel_name        TEXT,
  title               TEXT,
  duration_seconds    INTEGER,
  thumbnail_url       TEXT,

  requested_start_seconds NUMERIC(10,3),
  requested_end_seconds   NUMERIC(10,3),

  status  TEXT NOT NULL DEFAULT 'pending'
            CONSTRAINT chk_orphee_clipper_sources_status
            CHECK (status IN ('pending','downloading','analyzing','analyzed','failed','cancelled','expired')),
  error      TEXT,
  error_code TEXT, -- fixed code ({ code, message, action? }), e.g. RANGE_REQUIRED
  message    TEXT, -- readable status for the live stream, like orphee_jobs

  raw_path   TEXT,
  proxy_path TEXT,
  lowres_path TEXT,
  audio_path TEXT,

  transcript_words JSONB, -- [{ "word", "start", "end" }, ...] over the whole analysed range

  transcribe_model    TEXT,
  transcribe_minutes  NUMERIC(10,2),
  gemini_model        TEXT,
  gemini_tokens       BIGINT,
  cost_estimate       NUMERIC(10,4),

  last_render_at TIMESTAMPTZ,
  purged_at      TIMESTAMPTZ,

  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_orphee_clipper_sources_user_id    ON orphee_clipper_sources(user_id);
CREATE INDEX IF NOT EXISTS idx_orphee_clipper_sources_status     ON orphee_clipper_sources(status, updated_at);
CREATE INDEX IF NOT EXISTS idx_orphee_clipper_sources_created_at ON orphee_clipper_sources(created_at DESC);

DROP TRIGGER IF EXISTS trg_orphee_clipper_sources_updated ON orphee_clipper_sources;
CREATE TRIGGER trg_orphee_clipper_sources_updated
BEFORE UPDATE ON orphee_clipper_sources
FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- ── Orphée: AI clipper, detected moments ────────────────────────────────────

CREATE TABLE IF NOT EXISTS orphee_clipper_moments (
  id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id UUID NOT NULL REFERENCES orphee_clipper_sources(id) ON DELETE CASCADE,

  start_seconds NUMERIC(10,3) NOT NULL,
  end_seconds   NUMERIC(10,3) NOT NULL,

  category    TEXT NOT NULL
                CONSTRAINT chk_orphee_clipper_moments_category
                CHECK (category IN ('tension','surprise','reaction','highlight','funny','gameplay')),
  title       TEXT NOT NULL,
  hook        TEXT,
  description TEXT,
  hashtags    TEXT[] NOT NULL DEFAULT '{}',
  score       NUMERIC(4,3),

  thumbnail_path TEXT,

  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_orphee_clipper_moments_source_id ON orphee_clipper_moments(source_id);


-- ── Orphée: AI clipper, editing settings (draft before rendering) ───────────

CREATE TABLE IF NOT EXISTS orphee_clipper_clip_settings (
  moment_id UUID PRIMARY KEY REFERENCES orphee_clipper_moments(id) ON DELETE CASCADE,

  start_seconds NUMERIC(10,3) NOT NULL, -- editable: may extend beyond the detected moment
  end_seconds   NUMERIC(10,3) NOT NULL,

  layout TEXT NOT NULL DEFAULT 'blur_16_9'
           CONSTRAINT chk_orphee_clipper_clip_settings_layout
           CHECK (layout IN ('cam_game','game_only','blur_16_9')),
  regions           JSONB NOT NULL DEFAULT '{}',
  subtitles         JSONB NOT NULL DEFAULT '{}',
  credit_overlay    BOOLEAN NOT NULL DEFAULT TRUE,
  transcript_edits  JSONB NOT NULL DEFAULT '[]',

  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_orphee_clipper_clip_settings_updated ON orphee_clipper_clip_settings;
CREATE TRIGGER trg_orphee_clipper_clip_settings_updated
BEFORE UPDATE ON orphee_clipper_clip_settings
FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- ── Orphée: AI clipper, crop areas remembered per channel ───────────────────

CREATE TABLE IF NOT EXISTS orphee_clipper_channel_regions (
  id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  platform   TEXT NOT NULL,
  channel_id TEXT NOT NULL,
  layout     TEXT NOT NULL
               CONSTRAINT chk_orphee_clipper_channel_regions_layout
               CHECK (layout IN ('cam_game','game_only','blur_16_9')),
  regions    JSONB NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_clipper_channel_regions
  ON orphee_clipper_channel_regions(user_id, platform, channel_id, layout);

DROP TRIGGER IF EXISTS trg_orphee_clipper_channel_regions_updated ON orphee_clipper_channel_regions;
CREATE TRIGGER trg_orphee_clipper_channel_regions_updated
BEFORE UPDATE ON orphee_clipper_channel_regions
FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- ── Orphée: AI clipper, monthly quota and cost per account ──────────────────

CREATE TABLE IF NOT EXISTS orphee_clipper_usage (
  user_id           UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  year_month        TEXT NOT NULL, -- 'YYYY-MM'
  analyses_count    INTEGER NOT NULL DEFAULT 0,
  minutes_analyzed  NUMERIC(10,2) NOT NULL DEFAULT 0,
  gemini_tokens     BIGINT NOT NULL DEFAULT 0,
  cost_estimate     NUMERIC(10,4) NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, year_month)
);


-- ── Orphée: users, monthly quota of clipper analyses ────────────────────────

ALTER TABLE orphee_users
  ADD COLUMN IF NOT EXISTS clipper_monthly_quota INTEGER NOT NULL DEFAULT 0;


-- ── Orphée: jobs, optional link to the clipper ──────────────────────────────

ALTER TABLE orphee_jobs
  ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'render';

ALTER TABLE orphee_jobs
  DROP CONSTRAINT IF EXISTS chk_orphee_jobs_kind;
ALTER TABLE orphee_jobs
  ADD CONSTRAINT chk_orphee_jobs_kind CHECK (kind IN ('render','download','clip'));

ALTER TABLE orphee_jobs
  ADD COLUMN IF NOT EXISTS source_id     UUID REFERENCES orphee_clipper_sources(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS moment_id     UUID REFERENCES orphee_clipper_moments(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS generation_id UUID,
  ADD COLUMN IF NOT EXISTS clip_meta     JSONB;

CREATE INDEX IF NOT EXISTS idx_orphee_jobs_source_id     ON orphee_jobs(source_id);
CREATE INDEX IF NOT EXISTS idx_orphee_jobs_generation_id ON orphee_jobs(generation_id);


-- IF NOT EXISTS covers both an already migrated database and a new one.
ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS error_code TEXT;


-- ── Orphée: metrics, single admin alert on a Gemini failure ─────────────────

ALTER TABLE orphee_metrics
  ADD COLUMN IF NOT EXISTS gemini_alert_sent BOOLEAN NOT NULL DEFAULT FALSE;
