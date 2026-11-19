-- Robustesse clipper : suivi par étape + persistance immédiate des résultats
-- Gemini/Whisper + mode sans transcription + retry.
--
-- Déclenché par l'incident source fa203897-f342-4129-a2b7-48a5568e50bf :
-- Gemini et Whisper avaient déjà répondu (donc déjà facturés) quand l'étape
-- miniatures a planté sur un disque devenu read-only — mais rien n'était
-- persisté avant la toute fin du pipeline, donc le résultat payé a été perdu.

ALTER TABLE orphee_clipper_sources
  -- Statut par étape : { "download": {status, started_at, finished_at,
  -- error_code, message}, "lowres_audio": {...}, "gemini": {...},
  -- "whisper": {...}, "recalibrate": {...}, "thumbnails": {...},
  -- "proxy_720p": {...} }. status ∈ pending|running|done|failed|skipped.
  ADD COLUMN IF NOT EXISTS steps JSONB NOT NULL DEFAULT '{}',

  -- Avertissements non bloquants (ex. étape non critique en échec) —
  -- l'analyse reste `analyzed`, le front affiche ces messages au lieu
  -- d'échouer purement et simplement.
  ADD COLUMN IF NOT EXISTS warnings JSONB NOT NULL DEFAULT '[]',

  -- false : Gemini tourne seul, pas d'appel Whisper, recalage par silence
  -- (ffmpeg silencedetect) plutôt que par mot.
  ADD COLUMN IF NOT EXISTS transcribe BOOLEAN NOT NULL DEFAULT TRUE,

  -- Réponse Gemini brute (texte JSON tel que reçu, avant tout filtrage
  -- métier) — persistée dès réception, pour ne jamais perdre un appel payé
  -- même si une étape suivante plante.
  ADD COLUMN IF NOT EXISTS gemini_raw_text TEXT,

  -- Contenus Gemini après parsing/validation mais AVANT recalage et offset
  -- (donc encore en secondes-dans-le-fichier téléchargé) — permet à /retry
  -- de reprendre à l'étape recalage sans rappeler Gemini.
  ADD COLUMN IF NOT EXISTS gemini_contents_raw JSONB,

  -- Mots Whisper en secondes-dans-le-fichier (avant offset vers la plage
  -- demandée) — permet à /retry de reprendre après Whisper sans le rappeler.
  -- transcript_words (existant) reste la version finale (offset, utilisée
  -- par le rendu/sous-titres).
  ADD COLUMN IF NOT EXISTS transcript_words_raw JSONB;
