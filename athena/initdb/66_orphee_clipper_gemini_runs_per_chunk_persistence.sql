-- Persistance par tranche, dès qu'une tranche termine (brief phase A,
-- résistance, suite, 2026-11-18) : auparavant orphee_clipper_gemini_runs
-- n'était écrite qu'EN LOT, une fois TOUTES les tranches terminées — un
-- worker tué en cours de route ne laissait aucune trace d'un appel
-- possiblement déjà facturé, et la reprise ne pouvait pas savoir quelles
-- tranches avaient déjà réussi.

ALTER TABLE orphee_clipper_gemini_runs
  ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'done'
    CHECK (status IN ('started', 'done', 'failed')),
  ADD COLUMN IF NOT EXISTS attempt INTEGER,
  ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS error TEXT;

-- Lignes historiques (avant cette migration) : toutes représentent un appel
-- déjà réussi -> finished_at = created_at, par défaut 'done' (déjà posé ci-dessus).
UPDATE orphee_clipper_gemini_runs SET finished_at = created_at WHERE finished_at IS NULL;

-- Reprise : "quelles tranches de cette source ont déjà réussi ?" — un seul
-- index, le statut est très sélectif (peu de 'started'/'failed' comparé à 'done').
CREATE INDEX IF NOT EXISTS idx_orphee_clipper_gemini_runs_source_chunk_status
  ON orphee_clipper_gemini_runs(source_id, chunk_index, status);
