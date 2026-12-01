-- Account deletion: the proof that an account was erased, and the general statistics kept from it.
-- ADDITIVE and IDEMPOTENT. Rollback: athena/initdb_down/92_orphee_account_deletion.down.sql (it LOSES the
-- kept statistics: they cannot be computed again once the accounts are erased).
--
-- None of the statistics tables holds an account identifier, a name, an address, a link or a text.

CREATE TABLE IF NOT EXISTS orphee_deleted_accounts (
  user_id     UUID PRIMARY KEY,            -- the old internal identifier, nothing else about the person
  deleted_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_by  TEXT NOT NULL CHECK (deleted_by IN ('user', 'admin'))
);

-- Same figures as orphee_clipper_usage, summed over the erased accounts.
CREATE TABLE IF NOT EXISTS orphee_clipper_usage_archive (
  period_start            DATE PRIMARY KEY,
  period_end              DATE NOT NULL,
  analyses_launched       BIGINT NOT NULL DEFAULT 0,
  analyses_succeeded      BIGINT NOT NULL DEFAULT 0,
  analyses_failed         BIGINT NOT NULL DEFAULT 0,
  analyses_empty          BIGINT NOT NULL DEFAULT 0,
  bonus_consumed          BIGINT NOT NULL DEFAULT 0,
  contents_proposed       BIGINT NOT NULL DEFAULT 0,
  contents_selected       BIGINT NOT NULL DEFAULT 0,
  clips_generated         BIGINT NOT NULL DEFAULT 0,
  minutes_analyzed        NUMERIC NOT NULL DEFAULT 0,
  gemini_input_tokens     BIGINT NOT NULL DEFAULT 0,
  gemini_output_tokens    BIGINT NOT NULL DEFAULT 0,
  gemini_thinking_tokens  BIGINT NOT NULL DEFAULT 0,
  cost_estimate           NUMERIC NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS orphee_clipper_verify_archive (
  month           DATE NOT NULL,
  prompt_version  TEXT NOT NULL DEFAULT '',          -- '' = unknown
  evaluated       BIGINT NOT NULL DEFAULT 0,
  rejected        BIGINT NOT NULL DEFAULT 0,
  corrected       BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (month, prompt_version)
);

-- Every other general figure: one value per month, metric and category.
CREATE TABLE IF NOT EXISTS orphee_stats_archive (
  month      DATE NOT NULL,
  metric     TEXT NOT NULL,
  dimension  TEXT NOT NULL DEFAULT '',
  value      NUMERIC NOT NULL DEFAULT 0,
  PRIMARY KEY (month, metric, dimension)
);
