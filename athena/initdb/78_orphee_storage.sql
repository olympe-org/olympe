-- Stockage : rétention des fichiers, réservation d'espace disque, quotas.
-- Migration ADDITIVE uniquement (colonnes nullables ou avec défaut, tables
-- nouvelles) — rien n'est supprimé ni modifié. Principe directeur : les
-- données sont éternelles, les fichiers sont jetables ; supprimer un fichier
-- marque la ligne (date + raison), jamais ne la supprime.

-- Sources clipper : `purged_at` (existant) devient « fichiers vidéo expirés »
-- (proxy 720p, audio, 360p — rechargés automatiquement au prochain accès).
ALTER TABLE orphee_clipper_sources ADD COLUMN IF NOT EXISTS last_accessed_at TIMESTAMPTZ;
ALTER TABLE orphee_clipper_sources ADD COLUMN IF NOT EXISTS purged_reason TEXT;
-- Préparation en cours : l'utilisateur est revenu sur une source expirée, ses
-- fichiers sont retéléchargés via la file (affiché « préparation de la vidéo »).
ALTER TABLE orphee_clipper_sources ADD COLUMN IF NOT EXISTS restore_requested_at TIMESTAMPTZ;

-- Rendus finaux : `status` reste 'done' (l'historique est intact), l'état du
-- FICHIER est séparé : available / expired (30 jours) / evicted (retirée du
-- serveur : quota) / deleted (supprimée par l'utilisateur ou l'admin).
-- La date d'expiration n'est PAS stockée : finished_at + durée de rétention
-- courante (réglable par l'admin, donc jamais figée dans une colonne).
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS file_state TEXT NOT NULL DEFAULT 'available';
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_orphee_montage_renders_file_state') THEN
    ALTER TABLE orphee_montage_renders ADD CONSTRAINT chk_orphee_montage_renders_file_state
      CHECK (file_state IN ('available', 'expired', 'evicted', 'deleted'));
  END IF;
END $$;
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS file_deleted_at TIMESTAMPTZ;
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS file_deleted_reason TEXT;
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS expiry_notice_sent_at TIMESTAMPTZ;
-- Dernier téléchargement du fichier par l'utilisateur : protège un rendu en
-- cours de téléchargement de l'éviction/expiration.
ALTER TABLE orphee_montage_renders ADD COLUMN IF NOT EXISTS last_downloaded_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_orphee_montage_renders_files
  ON orphee_montage_renders (user_id, finished_at) WHERE file_state = 'available' AND status = 'done';

-- Réglages par utilisateur (NULL = valeur globale réglée par l'admin).
ALTER TABLE orphee_users ADD COLUMN IF NOT EXISTS storage_quota_bytes BIGINT;
ALTER TABLE orphee_users ADD COLUMN IF NOT EXISTS render_daily_limit INTEGER;

-- Réservations d'espace disque : une ligne par tâche qui a besoin d'espace,
-- libérée à la fin de la tâche (ou par le reaper si la tâche est morte).
CREATE TABLE IF NOT EXISTS orphee_storage_reservations (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id     UUID,
  kind        TEXT NOT NULL,
  bytes       BIGINT NOT NULL CHECK (bytes >= 0),
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  released_at TIMESTAMPTZ
);
-- Une tâche ne réserve qu'une fois (réessai = même réservation).
CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_storage_reservations_task
  ON orphee_storage_reservations (task_id) WHERE released_at IS NULL AND task_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_orphee_storage_reservations_active
  ON orphee_storage_reservations (created_at) WHERE released_at IS NULL;

-- Déduplication des alertes admin (une alerte par clé et par fenêtre).
CREATE TABLE IF NOT EXISTS orphee_storage_alert_state (
  alert_key       TEXT PRIMARY KEY,
  last_alerted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Téléchargements simples (orphee_jobs) : même cycle de vie que les rendus
-- (30 jours, mail J-3, quota/éviction, régénération). Additif : colonnes
-- nullables ou avec défaut ; les lignes existantes restent `available`.
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ;
UPDATE orphee_jobs SET finished_at = updated_at WHERE finished_at IS NULL AND status = 'done';
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS file_state TEXT NOT NULL DEFAULT 'available';
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_orphee_jobs_file_state') THEN
    ALTER TABLE orphee_jobs ADD CONSTRAINT chk_orphee_jobs_file_state
      CHECK (file_state IN ('available', 'expired', 'evicted', 'deleted'));
  END IF;
END $$;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS file_deleted_at TIMESTAMPTZ;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS file_deleted_reason TEXT;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS expiry_notice_sent_at TIMESTAMPTZ;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS last_downloaded_at TIMESTAMPTZ;
-- De quoi régénérer : ce qui a été demandé (URL, extrait) et le lien vers l'ancien téléchargement.
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS source_url TEXT;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS dl_start_time TEXT;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS dl_duration INTEGER;
ALTER TABLE orphee_jobs ADD COLUMN IF NOT EXISTS previous_job_id UUID REFERENCES orphee_jobs(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_orphee_jobs_files
  ON orphee_jobs (user_id, finished_at) WHERE file_state = 'available' AND status = 'done';
