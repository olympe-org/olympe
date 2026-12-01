-- Journal of what administrators consult or do on OTHER accounts' content (admin routes
-- /admin/users/{user_id}/...). ADDITIVE and IDEMPOTENT. Rollback: athena/initdb_down/90_...
-- No foreign key: the journal outlives the accounts it names (it only holds their identifiers).
CREATE TABLE IF NOT EXISTS orphee_admin_access_log (
  id             BIGSERIAL PRIMARY KEY,
  admin_user_id  UUID NOT NULL,
  user_id        UUID NOT NULL,
  resource_id    UUID,                       -- video, render, download or analysis; NULL for a list
  action         TEXT NOT NULL,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_admin_access_log_user ON orphee_admin_access_log (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orphee_admin_access_log_admin ON orphee_admin_access_log (admin_user_id, created_at DESC);
