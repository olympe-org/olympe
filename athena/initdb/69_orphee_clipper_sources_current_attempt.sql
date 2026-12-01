-- Current attempt number, set at the start of run_analysis and used to tag the step history.

ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS current_attempt INTEGER NOT NULL DEFAULT 1;
