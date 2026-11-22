-- YouTube search: the results cache and the search log (per-user limit).
-- ADDITIVE and IDEMPOTENT migration. Rollback: athena/initdb_down/82_orphee_youtube_search.down.sql

-- Cache: key = the normalized query (lower case, single-spaced). `results` is the longest list fetched;
-- "see more" only relaunches yt-dlp when the requested page goes past what is already there. The lifetime
-- is NOT stored: it is read at lookup time (fetched_at + the admin setting `youtube_search_cache_ttl_hours`),
-- so a change of the setting applies at once. An expired entry stays usable as a fallback while the Pi is
-- offline (the answer is marked `stale`).

CREATE TABLE IF NOT EXISTS orphee_youtube_search_cache (
  query_key   TEXT PRIMARY KEY,
  query       TEXT NOT NULL,
  results     JSONB NOT NULL DEFAULT '[]',
  exhausted   BOOLEAN NOT NULL DEFAULT false,   -- YouTube has no more results to give
  fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Log: one row per REAL search (yt-dlp launched), not per cache read.
CREATE TABLE IF NOT EXISTS orphee_youtube_search_log (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id     UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  query_key   TEXT NOT NULL,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_youtube_search_log_user ON orphee_youtube_search_log (user_id, created_at DESC);
