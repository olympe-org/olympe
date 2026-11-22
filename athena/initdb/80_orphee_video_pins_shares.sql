-- Unified "My videos": pinning, share links v2, thumbnails of downloads.
-- ADDITIVE and IDEMPOTENT migration. Rollback: athena/initdb_down/80_orphee_video_pins_shares.down.sql
-- Share links are never deleted: a revoked or replaced link is marked (date and reason).

-- Pinning: a pinned video never expires and is never evicted (it still counts toward the quota). NULL = not pinned.
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS pinned_at TIMESTAMPTZ;
ALTER TABLE orphee_jobs            ADD COLUMN IF NOT EXISTS pinned_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_orphee_montage_renders_pinned ON orphee_montage_renders (user_id) WHERE pinned_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_orphee_jobs_pinned            ON orphee_jobs (user_id)            WHERE pinned_at IS NOT NULL;

-- A plain download's thumbnail: the platform's remote URL, noted at launch (renders have their own thumbnail on the server).
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS thumbnail_url TEXT;

-- Share links: ONE active link per video (creating a new one revokes the old one), for renders and plain downloads alike.
CREATE TABLE IF NOT EXISTS orphee_video_shares (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  token           TEXT NOT NULL,
  video_kind      TEXT NOT NULL
                    CONSTRAINT chk_orphee_video_shares_kind CHECK (video_kind IN ('render', 'download')),
  video_id        UUID NOT NULL,   -- orphee_montage_renders.id or orphee_jobs.id, depending on video_kind
  user_id         UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  duration        TEXT NOT NULL
                    CONSTRAINT chk_orphee_video_shares_duration CHECK (duration IN ('24h', '48h', '7d', 'until_file_expires')),
  -- NULL for `until_file_expires`: the link lives as long as the file.
  expires_at      TIMESTAMPTZ,
  revoked_at      TIMESTAMPTZ,
  revoked_reason  TEXT
                    CONSTRAINT chk_orphee_video_shares_reason CHECK (revoked_reason IN ('replaced', 'revoked')),
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_video_shares_token ON orphee_video_shares (token);
CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_video_shares_active ON orphee_video_shares (video_id) WHERE revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_orphee_video_shares_user ON orphee_video_shares (user_id, created_at DESC);
