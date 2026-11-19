-- Bug réel constaté (brief qualité, suite, 2026-11-17) : verify ne corrigeait
-- que publish_title quand match=false, laissant display_title (langue du
-- site) avec le texte erroné d'origine. La correction doit désormais porter
-- sur TOUS les textes proposés — display_* et publish_* (hashtags inclus).

ALTER TABLE orphee_clipper_moments
  RENAME COLUMN verify_corrected_title TO verify_corrected_publish_title;
ALTER TABLE orphee_clipper_moments
  RENAME COLUMN verify_corrected_hook TO verify_corrected_publish_hook;
ALTER TABLE orphee_clipper_moments
  RENAME COLUMN verify_corrected_description TO verify_corrected_publish_description;

ALTER TABLE orphee_clipper_moments
  ADD COLUMN IF NOT EXISTS verify_corrected_display_title       TEXT,
  ADD COLUMN IF NOT EXISTS verify_corrected_display_description TEXT,
  ADD COLUMN IF NOT EXISTS verify_corrected_publish_hashtags    TEXT[];

-- Niveau de réflexion EFFECTIVEMENT utilisé pour cet appel Gemini (surcharge
-- --thinking-level de scripts/clipper_test.py ou GEMINI_THINKING_LEVEL
-- serveur) — brief variabilité, suite : permet de comparer les runs d'un
-- --repeat entre eux même si certains ont été lancés à des niveaux différents.
ALTER TABLE orphee_clipper_gemini_runs
  ADD COLUMN IF NOT EXISTS thinking_level TEXT;
