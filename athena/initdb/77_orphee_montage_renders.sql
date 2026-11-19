-- Montage, phase M4 : rendus via la file, lots, scènes versionnées, presets
-- personnels, recadrages mémorisés par chaîne. Migration additive uniquement :
-- aucune ligne n'est jamais supprimée (on versionne, on ajoute).

-- Scènes : une lignée (lineage_id) = les versions successives d'une même
-- scène. Modifier puis relancer un rendu ajoute une version, jamais d'UPDATE.
CREATE TABLE IF NOT EXISTS orphee_montage_scenes (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id     UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  lineage_id  UUID NOT NULL,
  version     INTEGER NOT NULL,
  scene       JSONB NOT NULL,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_montage_scenes_version ON orphee_montage_scenes (lineage_id, version);
CREATE INDEX IF NOT EXISTS idx_orphee_montage_scenes_user ON orphee_montage_scenes (user_id);

-- Lots : un envoi groupé depuis le clipper (N extraits d'une analyse), ou un
-- rendu seul (lot de 1). Un seul mail par lot, quand tous ses rendus sont finis.
CREATE TABLE IF NOT EXISTS orphee_montage_batches (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id        UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  source_id      UUID REFERENCES orphee_clipper_sources(id) ON DELETE SET NULL,
  title          TEXT,
  email_sent_at  TIMESTAMPTZ,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_montage_batches_user ON orphee_montage_batches (user_id);

CREATE TABLE IF NOT EXISTS orphee_montage_renders (
  id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id            UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  batch_id           UUID NOT NULL REFERENCES orphee_montage_batches(id) ON DELETE CASCADE,
  scene_id           UUID NOT NULL REFERENCES orphee_montage_scenes(id) ON DELETE CASCADE,
  moment_id          UUID REFERENCES orphee_clipper_moments(id) ON DELETE SET NULL,
  previous_render_id UUID REFERENCES orphee_montage_renders(id) ON DELETE SET NULL,
  status             TEXT NOT NULL DEFAULT 'queued'
                       CONSTRAINT chk_orphee_montage_renders_status
                       CHECK (status IN ('queued', 'preparing', 'rendering', 'done', 'failed', 'cancelled')),
  progress           REAL,
  message            TEXT,
  error              TEXT,
  error_code         TEXT,
  error_action       TEXT,
  warnings           JSONB NOT NULL DEFAULT '[]',
  output_path        TEXT,
  thumbnail_path     TEXT,
  width              INTEGER,
  height             INTEGER,
  duration_seconds   NUMERIC(10,3),
  file_size_bytes    BIGINT,
  language           TEXT,
  title              TEXT,
  description        TEXT,
  hashtags           TEXT[] NOT NULL DEFAULT '{}',
  credits            JSONB NOT NULL DEFAULT '[]', -- [{ "channel", "url" }]
  created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at        TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_orphee_montage_renders_user ON orphee_montage_renders (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orphee_montage_renders_batch ON orphee_montage_renders (batch_id);

CREATE OR REPLACE TRIGGER trg_orphee_montage_renders_updated
BEFORE UPDATE ON orphee_montage_renders
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Réveil des flux de suivi (même canal que la file, payload = id du rendu).
CREATE OR REPLACE FUNCTION orphee_montage_renders_notify() RETURNS trigger AS $$
BEGIN
  IF (OLD.status IS DISTINCT FROM NEW.status OR OLD.progress IS DISTINCT FROM NEW.progress
      OR OLD.message IS DISTINCT FROM NEW.message) THEN
    PERFORM pg_notify('orphee_tasks_channel', NEW.id::text);
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER trg_orphee_montage_renders_notify
  AFTER UPDATE ON orphee_montage_renders
  FOR EACH ROW EXECUTE FUNCTION orphee_montage_renders_notify();

-- Presets personnels : une scène sans ses sources (même forme que les presets
-- versionnés du dépôt). Jamais supprimés.
CREATE TABLE IF NOT EXISTS orphee_montage_user_presets (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id     UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  name        TEXT NOT NULL,
  description TEXT,
  template    JSONB NOT NULL,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_montage_user_presets_user ON orphee_montage_user_presets (user_id, created_at DESC);

-- Recadrage par couche mémorisé par chaîne source : historique en ajout seul,
-- le plus récent par (utilisateur, plateforme, chaîne, couche, forme) fait foi.
-- Remplace orphee_clipper_channel_regions (laissée en place, plus utilisée).
CREATE TABLE IF NOT EXISTS orphee_montage_channel_crops (
  id          BIGSERIAL PRIMARY KEY,
  user_id     UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  platform    TEXT NOT NULL,
  channel_id  TEXT NOT NULL,
  slot_index  SMALLINT NOT NULL,
  shape       TEXT NOT NULL,
  crop        JSONB NOT NULL,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_orphee_montage_channel_crops_lookup
  ON orphee_montage_channel_crops (user_id, platform, channel_id, slot_index, created_at DESC);
