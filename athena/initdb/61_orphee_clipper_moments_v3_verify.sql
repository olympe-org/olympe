-- v3 (brief qualité, 2026-11-17) : scission langue d'affichage (site) /
-- langue de publication (public visé) + étape verify (relit chaque contenu
-- contre un clip de ses vrais segments, pour attraper un texte associé au
-- mauvais timecode — constaté : "Son Avenges His Mom" placé sur le cercle
-- de feu).

ALTER TABLE orphee_clipper_moments
  ADD COLUMN IF NOT EXISTS display_title       TEXT,
  ADD COLUMN IF NOT EXISTS display_description TEXT,
  ADD COLUMN IF NOT EXISTS publish_title       TEXT,
  ADD COLUMN IF NOT EXISTS publish_hook        TEXT,
  ADD COLUMN IF NOT EXISTS publish_description TEXT,
  ADD COLUMN IF NOT EXISTS publish_hashtags    TEXT[] NOT NULL DEFAULT '{}';

-- Best-effort : contenus déjà en base (avant la scission) -> mêmes textes
-- des deux côtés, seule langue connue à l'époque (pas de perte, juste pas
-- encore de distinction site/public).
UPDATE orphee_clipper_moments
SET display_title = title, display_description = description,
    publish_title = title, publish_hook = hook, publish_description = description,
    publish_hashtags = hashtags
WHERE display_title IS NULL;

ALTER TABLE orphee_clipper_moments
  ALTER COLUMN display_title SET NOT NULL,
  ALTER COLUMN publish_title SET NOT NULL,
  DROP COLUMN IF EXISTS title,
  DROP COLUMN IF EXISTS hook,
  DROP COLUMN IF EXISTS description,
  DROP COLUMN IF EXISTS hashtags;

-- Vérification visuelle (étape `verify`, non critique) — jamais supprimée,
-- seulement marquée : un faux positif (verify_rejected) n'est plus montré à
-- l'utilisateur, mais reste en base pour l'admin/debug.
ALTER TABLE orphee_clipper_moments
  ADD COLUMN IF NOT EXISTS verify_status TEXT NOT NULL DEFAULT 'unverified'
    CONSTRAINT chk_orphee_clipper_moments_verify_status
    CHECK (verify_status IN ('unverified', 'verified', 'verified_corrected', 'verify_rejected')),
  ADD COLUMN IF NOT EXISTS verify_what_happens         TEXT, -- FR, interne (debug/admin)
  ADD COLUMN IF NOT EXISTS verify_corrected_title       TEXT,
  ADD COLUMN IF NOT EXISTS verify_corrected_hook        TEXT,
  ADD COLUMN IF NOT EXISTS verify_corrected_description TEXT,
  ADD COLUMN IF NOT EXISTS verify_input_tokens    INTEGER,
  ADD COLUMN IF NOT EXISTS verify_output_tokens   INTEGER,
  ADD COLUMN IF NOT EXISTS verify_thinking_tokens INTEGER,
  ADD COLUMN IF NOT EXISTS verify_model           TEXT,
  ADD COLUMN IF NOT EXISTS verified_at            TIMESTAMPTZ;
