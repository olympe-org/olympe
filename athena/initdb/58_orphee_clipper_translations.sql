-- ── Orphée — clipper IA : traductions de contenu (place réservée) ───────────
--
-- Pas de service de traduction pour l'instant (viendra après la phase 4,
-- rendu) — juste la forme des données pour ne pas bloquer ce chantier plus
-- tard : une traduction par (contenu, langue), sous-titres avec leurs propres
-- timecodes (indépendants de transcript_words, pour pouvoir être édités à la
-- main sans toucher à la transcription d'origine) + les champs texte traduits.

CREATE TABLE IF NOT EXISTS orphee_clipper_translations (
  id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  content_id UUID NOT NULL REFERENCES orphee_clipper_moments(id) ON DELETE CASCADE,
  language   TEXT NOT NULL, -- code cible (ex. "en", "es") — jamais la langue d'origine

  phrases     JSONB NOT NULL DEFAULT '[]', -- [{ "start", "end", "text" }, ...] sous-titres traduits
  title       TEXT,
  hook        TEXT,
  description TEXT,
  hashtags    TEXT[] NOT NULL DEFAULT '{}',

  edited BOOLEAN NOT NULL DEFAULT FALSE, -- corrigé à la main après la traduction automatique

  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_orphee_clipper_translations ON orphee_clipper_translations(content_id, language);

DROP TRIGGER IF EXISTS trg_orphee_clipper_translations_updated ON orphee_clipper_translations;
CREATE TRIGGER trg_orphee_clipper_translations_updated
BEFORE UPDATE ON orphee_clipper_translations
FOR EACH ROW EXECUTE FUNCTION set_updated_at();
