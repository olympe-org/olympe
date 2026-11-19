-- File d'attente multi-utilisateur (phase A, plan task_queue_architecture.md).
-- Une ligne = un "job" au sens actuel (une analyse clipper, plus tard un
-- rendu/téléchargement) ; le suivi fin par étape reste dans
-- orphee_clipper_sources, inchangé — cette table ne fait qu'ordonnancer.

CREATE TABLE IF NOT EXISTS orphee_tasks (
  id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  task_type           TEXT NOT NULL,
  queue_name          TEXT NOT NULL,
  user_id             UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  payload             JSONB NOT NULL,
  status              TEXT NOT NULL DEFAULT 'queued'
                         CHECK (status IN ('queued', 'leased', 'running', 'done', 'failed', 'cancelled')),
  -- Réservé (abonnements, phase E) : non exploité avant cette phase, mais
  -- déjà dans l'ordre de tri du dequeue pour ne pas avoir à le rajouter après.
  priority            SMALLINT NOT NULL DEFAULT 0,
  attempt             INTEGER NOT NULL DEFAULT 0,
  max_attempts        INTEGER NOT NULL DEFAULT 3,
  -- Permet un backoff de relance différé (échec transitoire) sans qu'un
  -- worker la reprenne immédiatement en boucle.
  run_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
  locked_by           TEXT,
  -- Fencing (brief phase A, point 1) : incrémenté à chaque (re)prise de bail.
  -- Toute écriture d'un worker (heartbeat, terminaison) doit filtrer sur
  -- locked_by + lease_token : 0 ligne affectée = ce worker ne possède plus
  -- la tâche, il doit s'arrêter sans effectuer d'écriture métier.
  lease_token         BIGINT NOT NULL DEFAULT 0,
  leased_until        TIMESTAMPTZ,
  last_heartbeat_at    TIMESTAMPTZ,
  cancel_requested     BOOLEAN NOT NULL DEFAULT false,
  -- force=true ne doit jouer qu'une fois par tâche (brief phase A, point 2) :
  -- une étape ajoutée ici par le handler juste après son exécution forcée ne
  -- sera plus forcée sur une reprise ultérieure de CETTE tâche (échec
  -- transitoire relancé, ou reprise après mort du worker).
  forced_steps_done   TEXT[] NOT NULL DEFAULT '{}',
  progress            JSONB,
  error                TEXT,
  error_kind           TEXT CHECK (error_kind IN ('transient', 'permanent')),
  result               JSONB,
  related_entity_type  TEXT,
  related_entity_id    UUID,
  created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  started_at           TIMESTAMPTZ,
  finished_at          TIMESTAMPTZ
);

-- Partiel : ne grossit jamais avec l'historique des tâches terminées, et le
-- dequeue ne scanne jamais que les tâches encore en attente.
CREATE INDEX IF NOT EXISTS idx_orphee_tasks_dequeue ON orphee_tasks (queue_name, priority DESC, run_at)
  WHERE status = 'queued';

CREATE INDEX IF NOT EXISTS idx_orphee_tasks_user_id ON orphee_tasks (user_id);

CREATE INDEX IF NOT EXISTS idx_orphee_tasks_lease ON orphee_tasks (leased_until)
  WHERE status IN ('leased', 'running');

CREATE INDEX IF NOT EXISTS idx_orphee_tasks_related_entity ON orphee_tasks (related_entity_type, related_entity_id);


-- NOTIFY sur changement réellement utile au SSE (statut/progress/résultat),
-- jamais sur le heartbeat seul (brief phase A, point 6 — "payload = id de
-- tâche uniquement") : un trigger plutôt qu'un NOTIFY applicatif dispersé
-- dans task_queue.py, pour que ça reste vrai quel que soit le chemin de code
-- qui écrit la ligne.
CREATE OR REPLACE FUNCTION orphee_tasks_notify() RETURNS trigger AS $$
BEGIN
  IF (TG_OP = 'UPDATE' AND (
        OLD.status IS DISTINCT FROM NEW.status
        OR OLD.progress IS DISTINCT FROM NEW.progress
        OR OLD.result IS DISTINCT FROM NEW.result
      )) THEN
    PERFORM pg_notify('orphee_tasks_channel', NEW.id::text);
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_orphee_tasks_notify ON orphee_tasks;
CREATE TRIGGER trg_orphee_tasks_notify
  AFTER UPDATE ON orphee_tasks
  FOR EACH ROW EXECUTE FUNCTION orphee_tasks_notify();
