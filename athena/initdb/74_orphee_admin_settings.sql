-- Réglages admin versionnés + journal d'audit (phase B, tâche 4, 2026-11-18)
-- — un réglage (prompt, prix, modèle, paramètre clipper, plafond, kill
-- switch, quota par défaut...) n'est JAMAIS écrasé ni supprimé : chaque
-- changement ajoute une nouvelle version. "Valeur courante" = la version la
-- plus récente dont effective_from <= l'instant demandé (now() par défaut,
-- une date passée pour retrouver le prix en vigueur à l'époque d'un appel
-- déjà facturé). "Rollback" = ajoute une NOUVELLE version qui recopie la
-- valeur d'une version antérieure — jamais une réactivation en place.

CREATE TABLE IF NOT EXISTS orphee_admin_settings (
  id              BIGSERIAL PRIMARY KEY,
  setting_key     TEXT NOT NULL,
  version         INTEGER NOT NULL,
  value           JSONB NOT NULL,
  effective_from  TIMESTAMPTZ NOT NULL DEFAULT now(),
  created_by      UUID,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (setting_key, version)
);

CREATE INDEX IF NOT EXISTS idx_orphee_admin_settings_key_effective
  ON orphee_admin_settings (setting_key, effective_from DESC);

CREATE TABLE IF NOT EXISTS orphee_admin_settings_audit (
  id            BIGSERIAL PRIMARY KEY,
  setting_key   TEXT NOT NULL,
  action        TEXT NOT NULL CHECK (action IN ('set', 'rollback')),
  before_value  JSONB,
  after_value   JSONB NOT NULL,
  changed_by    UUID NOT NULL,
  changed_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_orphee_admin_settings_audit_key ON orphee_admin_settings_audit (setting_key, changed_at DESC);
