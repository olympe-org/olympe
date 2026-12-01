-- Server-wide resource slots (docs/task_queue_architecture.md): limit the real concurrency on a shared
-- resource across all workers. Taken with FOR UPDATE SKIP LOCKED and fenced by (task_id, worker_id,
-- lease_token), so an expired lease never touches another's slot.

CREATE TABLE IF NOT EXISTS orphee_task_resource_slots (
  resource_name        TEXT NOT NULL,
  slot_index           INTEGER NOT NULL,
  held_by_task_id       UUID REFERENCES orphee_tasks(id) ON DELETE SET NULL,
  held_by_worker_id      TEXT,
  held_by_lease_token    BIGINT,
  acquired_at           TIMESTAMPTZ,
  PRIMARY KEY (resource_name, slot_index)
);

-- Finding a free slot: partial index.
CREATE INDEX IF NOT EXISTS idx_orphee_task_resource_slots_free
  ON orphee_task_resource_slots (resource_name)
  WHERE held_by_task_id IS NULL;

-- Reaper, freeing slots of dead tasks: busy slots only.
CREATE INDEX IF NOT EXISTS idx_orphee_task_resource_slots_held
  ON orphee_task_resource_slots (held_by_task_id)
  WHERE held_by_task_id IS NOT NULL;
