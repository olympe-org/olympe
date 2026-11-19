-- ── Orphée — clipper IA : passage de "moments" à "contenus" ────────────────
--
-- Un contenu a un format (solo | compilation | short) et une liste ordonnée
-- de segments {start, end} — 1 segment pour solo/short, 2 à 5 pour une
-- compilation. JSONB plutôt qu'une table liée : les segments ne sont jamais
-- interrogés indépendamment de leur contenu parent, toujours chargés avec lui.

ALTER TABLE orphee_clipper_moments
  ADD COLUMN IF NOT EXISTS format       TEXT,
  ADD COLUMN IF NOT EXISTS theme        TEXT,
  ADD COLUMN IF NOT EXISTS segments     JSONB,
  ADD COLUMN IF NOT EXISTS monetizable  BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS reason       TEXT; -- debug admin uniquement, jamais exposé à l'utilisateur

-- Best-effort : fait migrer les contenus déjà en base (ancien schéma
-- start_seconds/end_seconds) vers un segment unique, avant de retirer les
-- anciennes colonnes. Sans effet si la table est vide (déploiement courant
-- avant toute analyse réelle).
UPDATE orphee_clipper_moments
SET format = 'solo',
    segments = jsonb_build_array(jsonb_build_object('start', start_seconds, 'end', end_seconds))
WHERE segments IS NULL AND start_seconds IS NOT NULL;

ALTER TABLE orphee_clipper_moments
  DROP CONSTRAINT IF EXISTS chk_orphee_clipper_moments_format;
ALTER TABLE orphee_clipper_moments
  ADD CONSTRAINT chk_orphee_clipper_moments_format CHECK (format IN ('solo', 'compilation', 'short'));

ALTER TABLE orphee_clipper_moments
  DROP COLUMN IF EXISTS start_seconds,
  DROP COLUMN IF EXISTS end_seconds;


-- ── Orphée — clipper IA : version du prompt utilisée par analyse ───────────

ALTER TABLE orphee_clipper_sources
  ADD COLUMN IF NOT EXISTS prompt_version TEXT;
