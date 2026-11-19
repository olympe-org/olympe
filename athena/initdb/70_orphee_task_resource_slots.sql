-- Créneaux de ressources globaux (phase B, orphee/docs/task_queue_architecture.md,
-- tâche 2, 2026-11-18) : limite la concurrence RÉELLE, tous workers
-- confondus, sur une ressource partagée (Pi résidentiel, API Gemini, CPU
-- ffmpeg, transcription) — indépendant du nombre de workers/slots asyncio
-- par process. Acquisition/libération via FOR UPDATE SKIP LOCKED, fencées
-- par (task_id, worker_id, lease_token) pour qu'un bail périmé ne puisse
-- jamais libérer/tenir le créneau d'un autre.

CREATE TABLE IF NOT EXISTS orphee_task_resource_slots (
  resource_name        TEXT NOT NULL,
  slot_index           INTEGER NOT NULL,
  held_by_task_id       UUID REFERENCES orphee_tasks(id) ON DELETE SET NULL,
  held_by_worker_id      TEXT,
  held_by_lease_token    BIGINT,
  acquired_at           TIMESTAMPTZ,
  PRIMARY KEY (resource_name, slot_index)
);

-- Dequeue (trouver un créneau libre) : partiel, ne grossit jamais avec les
-- créneaux occupés.
CREATE INDEX IF NOT EXISTS idx_orphee_task_resource_slots_free
  ON orphee_task_resource_slots (resource_name)
  WHERE held_by_task_id IS NULL;

-- Reaper (libérer les créneaux d'une tâche morte/reprise ailleurs) :
-- uniquement les créneaux occupés.
CREATE INDEX IF NOT EXISTS idx_orphee_task_resource_slots_held
  ON orphee_task_resource_slots (held_by_task_id)
  WHERE held_by_task_id IS NOT NULL;
