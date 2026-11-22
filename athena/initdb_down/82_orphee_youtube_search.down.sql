-- Rollback of 82_orphee_youtube_search.sql. Run it BY HAND.
-- The cache can be rebuilt; the log only serves the hourly limit.
DROP TABLE IF EXISTS orphee_youtube_search_log;
DROP TABLE IF EXISTS orphee_youtube_search_cache;
