import os
import uuid
from datetime import date, datetime, timezone
from typing import Optional

import psycopg.errors

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .config import DATABASE_URL, STORAGE_ROOT

PENDING     = "pending"
DOWNLOADING = "downloading"
ANALYZING   = "analyzing"
ANALYZED    = "analyzed"
FAILED      = "failed"
CANCELLED   = "cancelled"
EXPIRED     = "expired"

ACTIVE_STATUSES = {PENDING, DOWNLOADING, ANALYZING}

# Étapes suivies (colonne `steps`, brief point 2) — ordre de résumé pour /retry.
# thumbnails/proxy_720p/verify sont non critiques (clipper_pipeline.py les
# exécute via des wrappers qui n'échouent jamais toute l'analyse) ; les
# autres le sont — SAUF `download` sur YouTube pour le raw 1080p
# spécifiquement (brief qualité, suite, 2026-11-17) : il ne sert qu'au
# montage, pas à l'analyse elle-même (Gemini/Whisper travaillent sur la
# 360p/l'audio, obtenus indépendamment en natif) ; son échec après retries
# (_download_raw_with_retries) devient un avertissement, pas une analyse en
# échec (voir _settle_raw_download). `download` reste critique pour les
# plateformes sans variantes natives (pas de 360p séparée à retomber dessus).
# verify en dernier : elle relit les contenus une fois recalage + miniatures
# + offset terminés.
ALL_STEPS = (
  "download", "lowres_audio", "gemini", "whisper", "recalibrate", "thumbnails", "proxy_720p", "verify",
)

# Sources en cours : source_id -> dict en mémoire, pour le SSE et le check
# "une seule analyse active par utilisateur" sans aller-retour DB.
# Le registre de process (register_process/unregister_process/cancel) de
# job_store est réutilisé tel quel pour le clipper : il est déjà générique
# (clé = n'importe quel id), pas la peine d'en dupliquer un.
_sources: dict[str, dict] = {}


# ── Chemins sur disque ────────────────────────────────────────────────────────

def source_dir(user_id: str, source_id: str) -> str:
  return os.path.join(STORAGE_ROOT, user_id, "clipper", source_id)

def raw_path(user_id: str, source_id: str) -> str:
  return os.path.join(source_dir(user_id, source_id), "raw.mp4")

def proxy_path(user_id: str, source_id: str) -> str:
  return os.path.join(source_dir(user_id, source_id), "proxy.mp4")

def lowres_path(user_id: str, source_id: str) -> str:
  return os.path.join(source_dir(user_id, source_id), "lowres.mp4")

def audio_path(user_id: str, source_id: str) -> str:
  return os.path.join(source_dir(user_id, source_id), "audio.mp3")

def thumbnails_dir(user_id: str, source_id: str) -> str:
  return os.path.join(source_dir(user_id, source_id), "thumbnails")


def purge_source_dir(user_id: str, source_id: str) -> bool:
  """Supprime le dossier brut/dérivés d'une source. Retourne si la
  suppression a réellement réussi — `shutil.rmtree(ignore_errors=True)` ne
  lève jamais, donc sans ce check `purged_at` pouvait être posé en base alors
  que les fichiers étaient toujours là (ex. disque read-only, incident
  fa203897) : l'appelant ne doit marquer purged_at que si True."""
  import shutil
  d = source_dir(user_id, source_id)
  if not os.path.isdir(d):
    return True
  shutil.rmtree(d, ignore_errors=True)
  return not os.path.isdir(d)


# ── État en mémoire (SSE + check actif) ─────────────────────────────────────

def _put(source: dict) -> None:
  _sources[source["source_id"]] = source

def get_source(source_id: str) -> Optional[dict]:
  return _sources.get(source_id)

def get_active_source_for_user(user_id: str) -> Optional[dict]:
  return next((s for s in _sources.values() if s["user_id"] == user_id and s["status"] in ACTIVE_STATUSES), None)

def update_source_memory(source_id: str, **kwargs) -> Optional[dict]:
  source = _sources.get(source_id)
  if not source:
    return None
  kwargs["updated_at"] = datetime.now(timezone.utc).isoformat()
  source.update(kwargs)
  return source

def drop_source_memory(source_id: str) -> None:
  _sources.pop(source_id, None)


async def ensure_source_in_memory(source_id: str) -> Optional[dict]:
  """Pour /retry : une source reprise après un redémarrage (ou simplement
  jamais chargée dans ce process) n'est pas forcément dans `_sources`. On la
  recharge depuis la DB (source de vérité) plutôt que d'échouer."""
  source = _sources.get(source_id)
  if source:
    return source
  row = await db_get_source(source_id)
  if not row:
    return None
  row["source_id"] = str(row["id"])
  row["user_id"] = str(row["user_id"])
  # Une ligne DB a des types natifs psycopg (datetime pour les colonnes
  # TIMESTAMPTZ) — le flux SSE (json.dumps sur `_sources`) attend du JSON-
  # safe comme partout ailleurs dans ce module (create_source utilise déjà
  # .isoformat()). Sans ça : "Object of type datetime is not JSON
  # serializable" dès que /retry recharge une source tombée hors mémoire.
  for key, value in row.items():
    if isinstance(value, datetime):
      row[key] = value.isoformat()
  _put(row)
  return row


# ── Suivi par étape (brief point 2) ─────────────────────────────────────────

def _blank_step() -> dict:
  return {"status": "pending", "started_at": None, "finished_at": None, "error_code": None, "message": None}

def _now_iso() -> str:
  return datetime.now(timezone.utc).isoformat()

async def _update_step(source_id: str, step: str, **fields) -> None:
  source = await ensure_source_in_memory(source_id)
  if source is None:
    return
  steps = dict(source.get("steps") or {})
  current = dict(steps.get(step) or _blank_step())
  current.update(fields)
  steps[step] = current
  await update_source(source_id, steps=Jsonb(steps))

  # Historique PAR TENTATIVE (brief phase A, résistance, suite, 2026-11-18,
  # point 2) — additif : `steps` ci-dessus reste la seule logique de reprise
  # (inchangée), cette table empile ce que chaque tentative y écrase,
  # visible admin seulement.
  await db_record_step_history(
    source_id, step, source.get("current_attempt") or 1,
    current.get("status") or "running", current.get("started_at"), current.get("finished_at"),
    current.get("error_code"), current.get("message"),
  )


async def db_record_step_history(
  source_id: str, step: str, attempt: int, status: str,
  started_at: Optional[str], finished_at: Optional[str],
  error_code: Optional[str], message: Optional[str],
) -> None:
  """UPSERT sur (source_id, step, attempt) : step_start pose la ligne,
  step_done/failed/skipped la complète — jamais deux lignes pour la même
  tentative de la même étape."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      INSERT INTO orphee_clipper_step_history
        (source_id, step, attempt, status, started_at, finished_at, error_code, message)
      VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
      ON CONFLICT (source_id, step, attempt) DO UPDATE SET
        status = EXCLUDED.status, started_at = EXCLUDED.started_at, finished_at = EXCLUDED.finished_at,
        error_code = EXCLUDED.error_code, message = EXCLUDED.message
      """,
      (source_id, step, attempt, status, started_at, finished_at, error_code, message),
    )
    await conn.commit()


def _json_safe_row(row: dict) -> dict:
  """Convertit les colonnes UUID/datetime d'une ligne brute en valeurs
  JSON-safe (str/isoformat) — bug réel corrigé, 2026-11-19 : ces deux types
  ne sont jamais sérialisables par json.dumps, et coupaient net le flux SSE
  admin ("Object of type UUID is not JSON serializable") dès que
  orphee_clipper_step_history ou orphee_clipper_gemini_runs avait au moins
  une ligne — jamais remarqué avant car aucun test ne pousse ces lignes
  jusqu'à une VRAIE sérialisation JSON (mocks partout ailleurs)."""
  safe = dict(row)
  for key, value in safe.items():
    if isinstance(value, uuid.UUID):
      safe[key] = str(value)
    elif isinstance(value, datetime):
      safe[key] = value.isoformat()
  return safe


async def db_get_step_history(source_id: str) -> list[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_clipper_step_history WHERE source_id = %s ORDER BY attempt, step",
        (source_id,),
      )
      rows = await cur.fetchall()
  return [_json_safe_row(r) for r in rows]

async def step_start(source_id: str, step: str) -> None:
  await _update_step(source_id, step, status="running", started_at=_now_iso(), finished_at=None, error_code=None, message=None)

async def step_done(source_id: str, step: str, message: Optional[str] = None) -> None:
  await _update_step(source_id, step, status="done", finished_at=_now_iso(), message=message)

async def step_skipped(source_id: str, step: str, message: Optional[str] = None) -> None:
  now = _now_iso()
  await _update_step(source_id, step, status="skipped", started_at=now, finished_at=now, message=message)

async def step_failed(source_id: str, step: str, error_code: str, message: str) -> None:
  await _update_step(source_id, step, status="failed", finished_at=_now_iso(), error_code=error_code, message=message)

async def step_progress(source_id: str, step: str, key: str) -> None:
  """Horodatage d'une sous-phase d'une étape (ex. 360p vs audio dans
  lowres_audio), persisté dans steps[step].progress — contrairement au champ
  `message` (transitoire, peut être écrasé par l'étape suivante avant le
  prochain sondage du flux SSE, toutes les 0.5s, et donc jamais vu côté
  client sur une sous-phase courte)."""
  source = await ensure_source_in_memory(source_id)
  if source is None:
    return
  steps = dict(source.get("steps") or {})
  current = dict(steps.get(step) or _blank_step())
  progress = dict(current.get("progress") or {})
  progress[key] = _now_iso()
  current["progress"] = progress
  steps[step] = current
  await update_source(source_id, steps=Jsonb(steps))

async def add_warning(source_id: str, message: str) -> None:
  source = await ensure_source_in_memory(source_id)
  if source is None:
    return
  warnings = list(source.get("warnings") or [])
  if message not in warnings:
    warnings.append(message)
  await update_source(source_id, warnings=Jsonb(warnings))


async def update_source(source_id: str, **kwargs) -> None:
  """Met à jour l'état en mémoire (SSE) ET en base, dans la foulée.

  Contrairement à job_store.update_job (mémoire seule, persistée en best-effort
  sur disque), une source vit plusieurs minutes à travers des étapes async
  distinctes : la DB doit rester la source de vérité en cas de redémarrage.
  """
  # Jsonb(...) (steps/warnings/gemini_contents_raw/transcript_words...) est un
  # adaptateur psycopg, pas une valeur sérialisable — en mémoire (lu plus
  # tard par le SSE -> json.dumps) il faut la valeur Python nue qu'il enrobe.
  memory_fields = {k: (v.obj if isinstance(v, Jsonb) else v) for k, v in kwargs.items()}
  update_source_memory(source_id, **memory_fields)

  db_fields = {k: v for k, v in kwargs.items() if k != "updated_at"}
  if not db_fields:
    return

  set_clause = ", ".join(f"{k} = %s" for k in db_fields)
  values = list(db_fields.values()) + [source_id]
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(f"UPDATE orphee_clipper_sources SET {set_clause} WHERE id = %s", values)
    await conn.commit()


# ── Création ──────────────────────────────────────────────────────────────────

async def create_source(
  user_id: str, url: str, source_webpage_url: str, platform: str,
  title: Optional[str], duration_seconds: Optional[int], thumbnail_url: Optional[str],
  channel_id: Optional[str], channel_name: Optional[str],
  requested_start_seconds: Optional[float], requested_end_seconds: Optional[float],
  transcribe: bool = True,
) -> dict:
  source_id = str(uuid.uuid4())
  now = datetime.now(timezone.utc).isoformat()
  steps = {step: _blank_step() for step in ALL_STEPS}

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      INSERT INTO orphee_clipper_sources (
        id, user_id, url, source_webpage_url, platform, channel_id, channel_name,
        title, duration_seconds, thumbnail_url, requested_start_seconds, requested_end_seconds,
        status, transcribe, steps
      ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s, %s)
      """,
      (source_id, user_id, url, source_webpage_url, platform, channel_id, channel_name,
       title, duration_seconds, thumbnail_url, requested_start_seconds, requested_end_seconds,
       transcribe, Jsonb(steps)),
    )
    await conn.commit()

  os.makedirs(source_dir(user_id, source_id), exist_ok=True)

  source = {
    "source_id": source_id,
    "user_id": user_id,
    "url": url,
    "platform": platform,
    "title": title,
    "duration_seconds": duration_seconds,
    "requested_start_seconds": requested_start_seconds,
    "requested_end_seconds": requested_end_seconds,
    "status": PENDING,
    "transcribe": transcribe,
    "steps": steps,
    "warnings": [],
    "message": None,
    "error": None,
    "created_at": now,
    "updated_at": now,
  }
  _put(source)
  return source


# ── Lecture DB ────────────────────────────────────────────────────────────────

async def db_get_source(source_id: str) -> Optional[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT * FROM orphee_clipper_sources WHERE id = %s", (source_id,))
      row = await cur.fetchone()
  return dict(row) if row else None


async def db_get_source_json_safe(source_id: str) -> Optional[dict]:
  """Comme db_get_source, mais sans dépendre du cache mémoire (brief phase A
  — l'analyse tourne maintenant dans un process worker séparé : le cache
  `_sources` de CE process n'est plus tenu à jour par le pipeline, donc plus
  jamais fiable pour un flux SSE lu depuis l'API). Mêmes conversions que
  `ensure_source_in_memory` (datetime -> isoformat, JSON-safe), mais relues
  en base à CHAQUE appel plutôt que mises en cache."""
  row = await db_get_source(source_id)
  if not row:
    return None
  row["source_id"] = str(row["id"])
  row["user_id"] = str(row["user_id"])
  for key, value in row.items():
    if isinstance(value, datetime):
      row[key] = value.isoformat()
  return row


async def db_get_active_source_for_user(user_id: str) -> Optional[dict]:
  """Équivalent DB de get_active_source_for_user (brief phase A) — le cache
  mémoire de l'API n'est plus tenu à jour par le pipeline (process worker
  séparé), donc plus fiable pour ce check."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_clipper_sources WHERE user_id = %s AND status = ANY(%s) "
        "ORDER BY created_at DESC LIMIT 1",
        (user_id, list(ACTIVE_STATUSES)),
      )
      row = await cur.fetchone()
  if not row:
    return None
  row["source_id"] = str(row["id"])
  return row


async def db_list_active_sources() -> list[dict]:
  """Sources restées dans un statut non terminal — utilisé à la reprise après redémarrage."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_clipper_sources WHERE status IN ('pending','downloading','analyzing')"
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def db_list_expirable_sources(raw_retention_days: int, raw_grace_hours: int) -> list[dict]:
  """Sources analysées dont le brut doit être purgé (rétention ou grâce écoulées)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT * FROM orphee_clipper_sources
        WHERE purged_at IS NULL
          AND raw_path IS NOT NULL
          AND status IN ('analyzed', 'failed')
          AND (
            created_at < now() - (%s || ' days')::interval
            OR (
              last_render_at IS NULL
              AND updated_at < now() - (%s || ' hours')::interval
            )
            OR (
              last_render_at IS NOT NULL
              AND last_render_at < now() - (%s || ' hours')::interval
            )
          )
        """,
        (raw_retention_days, raw_grace_hours, raw_grace_hours),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


# ── Moments ───────────────────────────────────────────────────────────────────

async def db_insert_moments(source_id: str, contents: list[dict], gemini_run_id: str | None = None) -> list[str]:
  """gemini_run_id : valeur par défaut, utilisée pour tout contenu qui n'a
  pas son propre `c["gemini_run_id"]` — en mode CLIPPER_ANALYSIS_MODE=chunked
  (brief qualité, analyse par tranches), chaque contenu porte le run_id de
  LA TRANCHE qui l'a produit (ils diffèrent d'un contenu à l'autre), d'où
  cette surcharge par contenu plutôt qu'une seule valeur pour tout le lot."""
  if not contents:
    return []
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    ids = []
    async with conn.cursor() as cur:
      for c in contents:
        await cur.execute(
          """
          INSERT INTO orphee_clipper_moments (
            source_id, format, theme, segments, category,
            display_title, display_description,
            publish_title, publish_hook, publish_description, publish_hashtags,
            score, reason, monetizable, thumbnail_path, gemini_run_id,
            verify_status, verify_what_happens,
            verify_corrected_display_title, verify_corrected_display_description,
            verify_corrected_publish_title, verify_corrected_publish_hook,
            verify_corrected_publish_description, verify_corrected_publish_hashtags,
            verify_input_tokens, verify_output_tokens, verify_thinking_tokens, verify_model
          ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
          )
          RETURNING id
          """,
          (
            source_id, c["format"], c.get("theme"), Jsonb(c["segments"]), c["category"],
            c["display_title"], c["display_description"],
            c["publish_title"], c.get("publish_hook"), c.get("publish_description"), c.get("publish_hashtags", []),
            c.get("score"), c.get("reason"), c.get("monetizable", False), c.get("thumbnail_path"),
            c.get("gemini_run_id", gemini_run_id),
            c.get("verify_status", "unverified"), c.get("verify_what_happens"),
            c.get("verify_corrected_display_title"), c.get("verify_corrected_display_description"),
            c.get("verify_corrected_publish_title"), c.get("verify_corrected_publish_hook"),
            c.get("verify_corrected_publish_description"), c.get("verify_corrected_publish_hashtags"),
            c.get("verify_input_tokens"), c.get("verify_output_tokens"), c.get("verify_thinking_tokens"),
            c.get("verify_model"),
          ),
        )
        row = await cur.fetchone()
        ids.append(str(row["id"]))
    await conn.commit()
  return ids


async def db_update_moment_verify(
  moment_id: str, verify_status: str, what_happens: str | None,
  corrected_display_title: str | None, corrected_display_description: str | None,
  corrected_publish_title: str | None, corrected_publish_hook: str | None,
  corrected_publish_description: str | None, corrected_publish_hashtags: list[str] | None,
  input_tokens: int, output_tokens: int, thinking_tokens: int, model: str | None,
) -> None:
  """Patch verify_* sur un moment déjà en base — retry ciblé sur `verify`
  seule (brief qualité point 2) : les segments/textes d'origine n'ont pas
  changé, seul le statut de vérification est mis à jour.

  Les 6 champs corrigés couvrent TOUS les textes proposés (display_* ET
  publish_*, brief qualité suite, 2026-11-17) — un bug réel a laissé
  display_title avec le texte erroné d'origine alors que seul publish_title
  avait été corrigé."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      UPDATE orphee_clipper_moments SET
        verify_status = %s, verify_what_happens = %s,
        verify_corrected_display_title = %s, verify_corrected_display_description = %s,
        verify_corrected_publish_title = %s, verify_corrected_publish_hook = %s,
        verify_corrected_publish_description = %s, verify_corrected_publish_hashtags = %s,
        verify_input_tokens = %s, verify_output_tokens = %s, verify_thinking_tokens = %s, verify_model = %s,
        verified_at = now()
      WHERE id = %s
      """,
      (verify_status, what_happens,
       corrected_display_title, corrected_display_description,
       corrected_publish_title, corrected_publish_hook, corrected_publish_description, corrected_publish_hashtags,
       input_tokens, output_tokens, thinking_tokens, model, moment_id),
    )
    await conn.commit()


async def db_supersede_moments(source_id: str) -> None:
  """Marque les moments actifs comme remplacés au lieu de les supprimer — un
  run Gemini rejoué (force=true) ne doit jamais faire perdre l'historique
  utilisateur : clip_settings et rendus restent attachés à leur moment
  d'origine (orphee_jobs.moment_id), même superseded."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "UPDATE orphee_clipper_moments SET superseded_at = now() WHERE source_id = %s AND superseded_at IS NULL",
      (source_id,),
    )
    await conn.commit()


async def db_get_moments(source_id: str, include_all: bool = False) -> list[dict]:
  """Par défaut, seulement les moments actifs (superseded_at IS NULL) et pas
  rejetés par verify (verify_status != 'verify_rejected', brief qualité
  point 2 : un faux positif détecté par verify ne doit plus être montré à
  l'utilisateur). `include_all=True` : vue admin/historique, tous les runs
  et tous les statuts de vérification."""
  where = (
    "source_id = %s" if include_all
    else "source_id = %s AND superseded_at IS NULL AND verify_status != 'verify_rejected'"
  )
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        f"SELECT * FROM orphee_clipper_moments WHERE {where} ORDER BY score DESC NULLS LAST, created_at ASC",
        (source_id,),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def db_get_rejected_moments(source_id: str) -> list[dict]:
  """Contenus écartés par verify (verify_status = 'verify_rejected') —
  JAMAIS cachés à l'utilisateur (brief qualité, suite, 2026-11-17) : exposés
  à part (vue `rejected_moments`) pour une section repliée côté front,
  sélectionnables comme un contenu normal."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT * FROM orphee_clipper_moments
        WHERE source_id = %s AND superseded_at IS NULL AND verify_status = 'verify_rejected'
        ORDER BY score DESC NULLS LAST, created_at ASC
        """,
        (source_id,),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def db_get_moment_with_owner(moment_id: str) -> Optional[dict]:
  """Pour servir une miniature (GET /clipper/moments/{id}/thumbnail) : il
  faut le propriétaire (check d'accès) et le statut purge de la source, sans
  recharger toute la source pour ça."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT m.id, m.thumbnail_path, s.user_id, s.purged_at
        FROM orphee_clipper_moments m JOIN orphee_clipper_sources s ON s.id = m.source_id
        WHERE m.id = %s
        """,
        (moment_id,),
      )
      row = await cur.fetchone()
  return dict(row) if row else None


async def db_get_moment_for_transcription(moment_id: str) -> Optional[dict]:
  """Tout ce qu'il faut pour transcrire UN extrait (phase C, tâche 5,
  2026-11-18) : bornes du moment (timeline SOURCE, absolue) + les chemins/
  état de la source dont il dépend (fichiers locaux déjà sur disque,
  requested_start pour convertir vers les coordonnées FICHIER).

  start_seconds/end_seconds dérivés de `segments` (un moment peut avoir
  PLUSIEURS segments, ex. format "compilation" — brief qualité) : la plage
  couverte est [min(start), max(end)] sur tous ses segments, pas juste le
  premier — une approximation volontaire (couvre aussi l'éventuel écart
  entre segments) plutôt qu'une transcription segment par segment, hors
  scope de la tâche 5 sous contrainte de temps."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT
          m.id AS moment_id, m.segments,
          s.id AS source_id, s.user_id, s.purged_at,
          s.raw_path, s.lowres_path, s.audio_path,
          s.requested_start_seconds, s.audio_language_used
        FROM orphee_clipper_moments m JOIN orphee_clipper_sources s ON s.id = m.source_id
        WHERE m.id = %s
        """,
        (moment_id,),
      )
      row = await cur.fetchone()
  if row is None:
    return None
  result = dict(row)
  segments = result.pop("segments") or []
  result["start_seconds"] = min((s["start"] for s in segments), default=None)
  result["end_seconds"] = max((s["end"] for s in segments), default=None)
  return result


async def db_get_moment_for_montage(moment_id: str) -> Optional[dict]:
  """Un contenu et ce que le montage doit savoir de sa source : propriétaire,
  URL/chaîne (crédits, variables), fichiers locaux et décalage de la plage
  analysée (fichier -> timeline source), langue audio."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT m.*,
          s.user_id, s.url, s.source_webpage_url, s.platform, s.channel_id, s.channel_name,
          s.title AS source_title, s.raw_path, s.proxy_path, s.requested_start_seconds,
          s.requested_end_seconds, s.audio_language_used, s.purged_at
        FROM orphee_clipper_moments m JOIN orphee_clipper_sources s ON s.id = m.source_id
        WHERE m.id = %s
        """,
        (moment_id,),
      )
      row = await cur.fetchone()
  return dict(row) if row else None


async def db_get_extract_transcript(
  moment_id: str, start_seconds: float, end_seconds: float, subtitle_language: Optional[str], transcribe_model: str,
) -> Optional[dict]:
  """Cache exact (phase C, tâche 5) — même moment, même plage, même langue
  cible, même modèle. coalesce(..., '') côté lecture pour matcher l'index
  unique côté écriture (NULL = langue d'origine, voir la migration)."""
  start_seconds, end_seconds = round(float(start_seconds), 3), round(float(end_seconds), 3)  # NUMERIC(.., 3)
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT * FROM orphee_clipper_extract_transcripts
        WHERE moment_id = %s AND start_seconds = %s AND end_seconds = %s
          AND coalesce(subtitle_language, '') = coalesce(%s, '') AND transcribe_model = %s
        """,
        (moment_id, start_seconds, end_seconds, subtitle_language, transcribe_model),
      )
      row = await cur.fetchone()
  return dict(row) if row else None


async def db_create_extract_transcript_pending(
  moment_id: str, start_seconds: float, end_seconds: float, subtitle_language: Optional[str], transcribe_model: str,
) -> str:
  """Pose la ligne 'pending' avant tout appel Whisper (brief phase A,
  résistance, point 1 — même esprit que les tranches Gemini) : une tentative
  interrompue en plein appel reste visible admin comme potentiellement
  facturée, jamais silencieusement perdue. Idempotent sur la clé de cache
  (ON CONFLICT -> renvoie la ligne déjà existante, quel que soit son
  statut — l'appelant revérifie toujours son statut avant de rappeler Whisper)."""
  start_seconds, end_seconds = round(float(start_seconds), 3), round(float(end_seconds), 3)  # NUMERIC(.., 3)
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        INSERT INTO orphee_clipper_extract_transcripts
          (moment_id, start_seconds, end_seconds, subtitle_language, transcribe_model, status)
        VALUES (%s, %s, %s, %s, %s, 'pending')
        ON CONFLICT (moment_id, start_seconds, end_seconds, (coalesce(subtitle_language, '')), transcribe_model)
        DO UPDATE SET status = orphee_clipper_extract_transcripts.status
        RETURNING id
        """,
        (moment_id, start_seconds, end_seconds, subtitle_language, transcribe_model),
      )
      row = await cur.fetchone()
    await conn.commit()
  return str(row["id"])


async def db_finish_extract_transcript(
  extract_transcript_id: str, words: list[dict], minutes_transcribed: float, cost_estimate: float,
) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      UPDATE orphee_clipper_extract_transcripts SET
        status = 'done', words = %s, minutes_transcribed = %s, cost_estimate = %s, finished_at = now()
      WHERE id = %s
      """,
      (Jsonb(words), minutes_transcribed, cost_estimate, extract_transcript_id),
    )
    await conn.commit()


async def db_fail_extract_transcript(extract_transcript_id: str, error: str, error_code: str) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "UPDATE orphee_clipper_extract_transcripts SET status = 'failed', error = %s, error_code = %s, finished_at = now() "
      "WHERE id = %s",
      (error, error_code, extract_transcript_id),
    )
    await conn.commit()


async def db_get_extract_transcripts_for_source(source_id: str) -> list[dict]:
  """Admin seulement (coûts inclus) — brief phase C, tâche 5 : visibilité
  des transcriptions par extrait pour une source, jamais exposée côté
  utilisateur telle quelle (voir routers/admin_clipper.py)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT t.* FROM orphee_clipper_extract_transcripts t
        JOIN orphee_clipper_moments m ON m.id = t.moment_id
        WHERE m.source_id = %s ORDER BY t.created_at DESC
        """,
        (source_id,),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def db_set_moment_thumbnail(moment_id: str, thumbnail_path: str) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "UPDATE orphee_clipper_moments SET thumbnail_path = %s WHERE id = %s",
      (thumbnail_path, moment_id),
    )
    await conn.commit()


# ── Historique des appels Gemini (brief variabilité) ────────────────────────
# orphee_clipper_sources.gemini_raw_text/gemini_contents_raw sont écrasés à
# chaque appel (y compris un /retry force=true) — cette table garde CHAQUE
# run, pour pouvoir comparer les réponses brutes entre elles après coup
# (ex. scripts/clipper_test.py --repeat).

async def db_insert_gemini_run(
  source_id: str, raw_text: str | None, contents_raw, input_tokens: int, output_tokens: int,
  thinking_tokens: int, gemini_model: str | None, prompt_version: str | None,
  thinking_level: str | None = None,
  chunk_index: int | None = None, chunk_start_seconds: float | None = None, chunk_end_seconds: float | None = None,
) -> str:
  """Retourne l'id du run inséré — à rattacher aux moments qu'il produit
  (orphee_clipper_moments.gemini_run_id) et à garder sur la source
  (gemini_run_id) pour qu'une reprise qui ne rejoue pas Gemini sache à quel
  run les moments recalculés doivent rester rattachés.

  thinking_level : niveau EFFECTIVEMENT utilisé pour cet appel (surcharge
  --thinking-level ou GEMINI_THINKING_LEVEL serveur, brief variabilité
  suite) — None si ni l'un ni l'autre n'était réglé (défaut du modèle).

  chunk_index/chunk_start_seconds/chunk_end_seconds : renseignés en mode
  CLIPPER_ANALYSIS_MODE=chunked (brief qualité, analyse par tranches) — un
  appel = une tranche, jamais regroupées. None en mode "single"."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    cur = await conn.execute(
      """
      INSERT INTO orphee_clipper_gemini_runs (
        source_id, raw_text, contents_raw, input_tokens, output_tokens, thinking_tokens,
        gemini_model, prompt_version, thinking_level, chunk_index, chunk_start_seconds, chunk_end_seconds
      ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
      RETURNING id
      """,
      (source_id, raw_text, Jsonb(contents_raw), input_tokens, output_tokens, thinking_tokens,
       gemini_model, prompt_version, thinking_level, chunk_index, chunk_start_seconds, chunk_end_seconds),
    )
    row = await cur.fetchone()
    await conn.commit()
  return str(row["id"])


async def db_get_gemini_runs(source_id: str) -> list[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_clipper_gemini_runs WHERE source_id = %s ORDER BY created_at ASC",
        (source_id,),
      )
      rows = await cur.fetchall()
  return [_json_safe_row(r) for r in rows]


# ── Persistance Gemini PAR TRANCHE, dès qu'une tranche termine (brief phase
# A, résistance, suite, 2026-11-18) : une ligne 'started' avant l'appel, mise
# à jour en 'done'/'failed' après — un worker tué en plein appel laisse la
# ligne en 'started', visible admin comme potentiellement facturée sans
# résultat récupéré. La reprise ne relit que les tranches 'done'. ──────────

async def db_start_gemini_chunk_run(
  source_id: str, chunk_index: int, attempt: int, chunk_start_seconds: float, chunk_end_seconds: float,
  gemini_model: str | None, prompt_version: str | None, thinking_level: str | None,
  audio_language: str | None = None,
) -> str:
  """Connexion dédiée à CET appel (brief phase A, résistance, suite,
  2026-11-18, point 2) : appelée depuis plusieurs tranches en parallèle
  (concurrency borné par CLIPPER_CHUNK_CONCURRENCY), chaque appel ouvre et
  referme sa PROPRE connexion — jamais partagée entre coroutines
  concurrentes, donc sûr sans verrou explicite (même motif que tout le
  reste de ce module)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    cur = await conn.execute(
      """
      INSERT INTO orphee_clipper_gemini_runs (
        source_id, chunk_index, attempt, status, chunk_start_seconds, chunk_end_seconds,
        gemini_model, prompt_version, thinking_level, audio_language
      ) VALUES (%s, %s, %s, 'started', %s, %s, %s, %s, %s, %s)
      RETURNING id
      """,
      (source_id, chunk_index, attempt, chunk_start_seconds, chunk_end_seconds,
       gemini_model, prompt_version, thinking_level, audio_language),
    )
    row = await cur.fetchone()
    await conn.commit()
  return str(row["id"])


async def db_finish_gemini_chunk_run(
  run_id: str, raw_text: str | None, contents_raw, input_tokens: int, output_tokens: int, thinking_tokens: int,
  task_id: str | None = None, worker_id: str | None = None, lease_token: int | None = None,
) -> bool:
  """Fencée sur le bail de la TÂCHE quand `task_id` est fourni (brief phase
  A, résistance, suite, 2026-11-18) : un thread resté vivant après l'arrêt
  propre de son worker (asyncio.to_thread ne peut pas être interrompu de
  force) peut terminer son appel Gemini APRÈS que la tâche a déjà été
  reprise par un autre worker — cette écriture tardive ne doit alors PAS
  être appliquée. Le sous-requête EXISTS vérifie que orphee_tasks porte
  encore CE lease_token au moment de l'écriture — sinon 0 ligne affectée,
  silencieusement ignoré. `task_id=None` (appel direct hors file, tests) ->
  pas de fencing, écriture inconditionnelle, comportement inchangé. Retourne
  si l'écriture a bien été appliquée (pour logguer le cas contraire)."""
  fence_sql = (
    "AND EXISTS (SELECT 1 FROM orphee_tasks WHERE id = %(task_id)s AND locked_by = %(worker_id)s AND lease_token = %(lease_token)s)"
    if task_id is not None else ""
  )
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    cur = await conn.execute(
      f"""
      UPDATE orphee_clipper_gemini_runs SET
        status = 'done', raw_text = %(raw_text)s, contents_raw = %(contents_raw)s,
        input_tokens = %(input_tokens)s, output_tokens = %(output_tokens)s, thinking_tokens = %(thinking_tokens)s,
        finished_at = now()
      WHERE id = %(run_id)s {fence_sql}
      RETURNING id
      """,
      {
        "raw_text": raw_text, "contents_raw": Jsonb(contents_raw), "input_tokens": input_tokens,
        "output_tokens": output_tokens, "thinking_tokens": thinking_tokens, "run_id": run_id,
        "task_id": task_id, "worker_id": worker_id, "lease_token": lease_token,
      },
    )
    ok = (await cur.fetchone()) is not None
    await conn.commit()
  return ok


async def db_fail_gemini_chunk_run(
  run_id: str, error: str,
  task_id: str | None = None, worker_id: str | None = None, lease_token: int | None = None,
) -> bool:
  """Même garde que db_finish_gemini_chunk_run (fencée sur le bail si
  `task_id` est fourni, inconditionnelle sinon)."""
  fence_sql = (
    "AND EXISTS (SELECT 1 FROM orphee_tasks WHERE id = %(task_id)s AND locked_by = %(worker_id)s AND lease_token = %(lease_token)s)"
    if task_id is not None else ""
  )
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    cur = await conn.execute(
      f"""
      UPDATE orphee_clipper_gemini_runs SET status = 'failed', error = %(error)s, finished_at = now()
      WHERE id = %(run_id)s {fence_sql}
      RETURNING id
      """,
      {"error": error, "run_id": run_id, "task_id": task_id, "worker_id": worker_id, "lease_token": lease_token},
    )
    ok = (await cur.fetchone()) is not None
    await conn.commit()
  return ok


async def db_get_done_gemini_chunks(source_id: str) -> dict[int, dict]:
  """Tranches déjà réussies pour cette source, quelle que soit la tentative
  qui les a produites — la reprise ne doit rappeler Gemini QUE sur les
  tranches absentes d'ici. S'il existe plusieurs lignes 'done' pour le même
  chunk_index (ne devrait pas arriver, mais défensif), garde la plus récente."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT DISTINCT ON (chunk_index) *
        FROM orphee_clipper_gemini_runs
        WHERE source_id = %s AND chunk_index IS NOT NULL AND status = 'done'
        ORDER BY chunk_index, created_at DESC
        """,
        (source_id,),
      )
      rows = await cur.fetchall()
  return {r["chunk_index"]: dict(r) for r in rows}


# ── Crédits : quota de période + bonus (orphee_users / orphee_clipper_usage) ──
#
# Pas de réservation/remboursement : seule une analyse RÉUSSIE avec du
# contenu consomme du crédit (brief point 1). Le quota de la période est
# consommé en premier, le bonus ensuite. Le solde bonus vit sur le compte
# (orphee_users.clipper_bonus_credits) et ne se réinitialise jamais ; seule
# la quantité de bonus consommée PENDANT cette période est gardée dans
# orphee_clipper_usage.bonus_consumed (point 2 du brief).

def current_period(today: Optional[date] = None) -> tuple[date, date]:
  """Période d'usage courante — calendaire pour l'instant (period_end exclu).
  À remplacer par la date d'ancrage de l'abonnement de l'utilisateur quand
  les abonnements existeront, sans changer la forme des tables.

  today : injectable pour les tests, sinon date du jour."""
  today = today or date.today()
  start = today.replace(day=1)
  end = date(start.year + 1, 1, 1) if start.month == 12 else date(start.year, start.month + 1, 1)
  return start, end


async def db_get_quota_and_remaining(user_id: str) -> dict:
  """Quota/bonus/consommés/restants pour la période courante — utilisé pour
  le check au lancement ET pour l'affichage utilisateur (jamais de tokens/coût
  ici, voir le tableau de visibilité du brief)."""
  period_start, period_end = current_period()
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT clipper_monthly_quota, clipper_bonus_credits FROM orphee_users WHERE id = %s", (user_id,),
      )
      user_row = await cur.fetchone()
      await cur.execute(
        "SELECT analyses_succeeded, clips_generated, minutes_analyzed FROM orphee_clipper_usage "
        "WHERE user_id = %s AND period_start = %s",
        (user_id, period_start),
      )
      usage_row = await cur.fetchone()

  quota = user_row["clipper_monthly_quota"] if user_row else 0
  bonus = user_row["clipper_bonus_credits"] if user_row else 0
  succeeded = usage_row["analyses_succeeded"] if usage_row else 0
  clips_generated = usage_row["clips_generated"] if usage_row else 0
  minutes_analyzed = float(usage_row["minutes_analyzed"]) if usage_row else 0.0

  return {
    "period_start": period_start,
    "period_end": period_end,
    "quota": quota,
    "bonus": bonus,
    "analyses_succeeded": succeeded,
    "clips_generated": clips_generated,
    "minutes_analyzed": minutes_analyzed,
    "remaining": max(0, quota - succeeded) + bonus,
  }


async def db_record_launch(user_id: str) -> None:
  """Compteur statistique (lancées) — n'affecte jamais le quota."""
  period_start, period_end = current_period()
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      INSERT INTO orphee_clipper_usage (user_id, period_start, period_end, analyses_launched)
      VALUES (%s, %s, %s, 1)
      ON CONFLICT (user_id, period_start)
      DO UPDATE SET analyses_launched = orphee_clipper_usage.analyses_launched + 1
      """,
      (user_id, period_start, period_end),
    )
    await conn.commit()


async def db_record_failure(user_id: str) -> None:
  """Compteur statistique (échouées) — n'affecte jamais le quota ni le coût
  (le pipeline ne facture que ce qui a réellement atteint Gemini/Whisper)."""
  period_start, period_end = current_period()
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      INSERT INTO orphee_clipper_usage (user_id, period_start, period_end, analyses_failed)
      VALUES (%s, %s, %s, 1)
      ON CONFLICT (user_id, period_start)
      DO UPDATE SET analyses_failed = orphee_clipper_usage.analyses_failed + 1
      """,
      (user_id, period_start, period_end),
    )
    await conn.commit()


async def db_record_empty(
  user_id: str, minutes_analyzed: float, gemini_input_tokens: int, gemini_output_tokens: int,
  gemini_thinking_tokens: int, cost_estimate: float,
) -> None:
  """Résultat vide : coût réel loggé (l'appel a eu lieu), mais aucun crédit
  consommé — ni quota ni bonus (brief point 2 du message précédent)."""
  period_start, period_end = current_period()
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      INSERT INTO orphee_clipper_usage (
        user_id, period_start, period_end, analyses_empty,
        minutes_analyzed, gemini_input_tokens, gemini_output_tokens, gemini_thinking_tokens, cost_estimate
      ) VALUES (%s, %s, %s, 1, %s, %s, %s, %s, %s)
      ON CONFLICT (user_id, period_start) DO UPDATE SET
        analyses_empty         = orphee_clipper_usage.analyses_empty + 1,
        minutes_analyzed       = orphee_clipper_usage.minutes_analyzed + EXCLUDED.minutes_analyzed,
        gemini_input_tokens    = orphee_clipper_usage.gemini_input_tokens + EXCLUDED.gemini_input_tokens,
        gemini_output_tokens   = orphee_clipper_usage.gemini_output_tokens + EXCLUDED.gemini_output_tokens,
        gemini_thinking_tokens = orphee_clipper_usage.gemini_thinking_tokens + EXCLUDED.gemini_thinking_tokens,
        cost_estimate          = orphee_clipper_usage.cost_estimate + EXCLUDED.cost_estimate
      """,
      (user_id, period_start, period_end, minutes_analyzed, gemini_input_tokens,
       gemini_output_tokens, gemini_thinking_tokens, cost_estimate),
    )
    await conn.commit()


async def db_record_success(
  user_id: str, source_id: str, minutes_analyzed: float, gemini_input_tokens: int, gemini_output_tokens: int,
  gemini_thinking_tokens: int, cost_estimate: float, contents_count: int,
) -> None:
  """Analyse réussie avec du contenu : seul cas qui consomme du crédit — le
  quota de la période d'abord, le bonus ensuite (brief point 1).

  Idempotent par source_id (brief phase A, point 8) : la file d'attente peut
  ré-exécuter la même analyse (échec transitoire relancé, reprise après mort
  du worker) — credit_consumed_at garde qu'une SEULE exécution, quel que
  soit le nombre de tentatives, consomme réellement le crédit."""
  period_start, period_end = current_period()
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "UPDATE orphee_clipper_sources SET credit_consumed_at = now() "
        "WHERE id = %s AND credit_consumed_at IS NULL RETURNING id",
        (source_id,),
      )
      if (await cur.fetchone()) is None:
        return  # déjà consommé par une exécution précédente de cette source

      # FOR UPDATE : décision quota-vs-bonus atomique (filet de sécurité —
      # en pratique une seule analyse tourne à la fois par compte).
      await cur.execute(
        "SELECT clipper_monthly_quota FROM orphee_users WHERE id = %s FOR UPDATE", (user_id,),
      )
      user_row = await cur.fetchone()
      quota = user_row["clipper_monthly_quota"] if user_row else 0

      await cur.execute(
        """
        INSERT INTO orphee_clipper_usage (user_id, period_start, period_end)
        VALUES (%s, %s, %s)
        ON CONFLICT (user_id, period_start) DO NOTHING
        """,
        (user_id, period_start, period_end),
      )
      await cur.execute(
        "SELECT analyses_succeeded FROM orphee_clipper_usage WHERE user_id = %s AND period_start = %s FOR UPDATE",
        (user_id, period_start),
      )
      usage_row = await cur.fetchone()
      draws_from_bonus = usage_row["analyses_succeeded"] >= quota

      if draws_from_bonus:
        await cur.execute(
          """
          UPDATE orphee_users SET clipper_bonus_credits = clipper_bonus_credits - 1
          WHERE id = %s AND clipper_bonus_credits > 0
          RETURNING clipper_bonus_credits
          """,
          (user_id,),
        )
        if not await cur.fetchone():
          # Solde bonus déjà à 0 malgré le check au lancement (course rare) —
          # l'analyse a déjà eu lieu et coûté de l'argent, on ne la perd pas :
          # on ne décrémente juste pas un solde qui n'existe pas.
          draws_from_bonus = False

      await cur.execute(
        """
        UPDATE orphee_clipper_usage SET
          analyses_succeeded    = analyses_succeeded + 1,
          bonus_consumed         = bonus_consumed + %s,
          minutes_analyzed       = minutes_analyzed + %s,
          gemini_input_tokens    = gemini_input_tokens + %s,
          gemini_output_tokens   = gemini_output_tokens + %s,
          gemini_thinking_tokens = gemini_thinking_tokens + %s,
          cost_estimate          = cost_estimate + %s,
          contents_proposed      = contents_proposed + %s
        WHERE user_id = %s AND period_start = %s
        """,
        (1 if draws_from_bonus else 0, minutes_analyzed, gemini_input_tokens, gemini_output_tokens,
         gemini_thinking_tokens, cost_estimate, contents_count, user_id, period_start),
      )
    await conn.commit()


async def db_grant_bonus_credits(user_id: str, admin_user_id: str, delta: int, reason: str) -> int:
  """Ajuste le solde bonus (positif ou négatif) et journalise dans la même
  transaction. Refuse un solde négatif (CHECK en base, converti en ValueError)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    try:
      async with conn.cursor() as cur:
        await cur.execute(
          "UPDATE orphee_users SET clipper_bonus_credits = clipper_bonus_credits + %s WHERE id = %s "
          "RETURNING clipper_bonus_credits",
          (delta, user_id),
        )
        row = await cur.fetchone()
        if not row:
          raise ValueError("Utilisateur introuvable.")
        new_balance = row["clipper_bonus_credits"]

        await cur.execute(
          "INSERT INTO orphee_clipper_credit_adjustments (user_id, delta, reason, granted_by) VALUES (%s, %s, %s, %s)",
          (user_id, delta, reason, admin_user_id),
        )
      await conn.commit()
    except psycopg.errors.CheckViolation:
      await conn.rollback()
      raise ValueError("Solde bonus insuffisant pour ce retrait.")
  return new_balance


async def db_list_credit_adjustments(user_id: str) -> list[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_clipper_credit_adjustments WHERE user_id = %s ORDER BY created_at DESC",
        (user_id,),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


_STATS_FIELDS = (
  "analyses_launched", "analyses_succeeded", "analyses_failed", "analyses_empty",
  "bonus_consumed", "contents_proposed", "contents_selected", "clips_generated",
  "minutes_analyzed", "gemini_input_tokens", "gemini_output_tokens", "gemini_thinking_tokens",
  "cost_estimate",
)


async def db_get_usage_stats(user_id: str, current_period_only: bool) -> dict:
  """Agrégats pour l'admin (vue par compte) — période courante ou depuis le
  début. Jamais appelée pour une réponse utilisateur (tokens/coûts dedans)."""
  sums = ", ".join(f"COALESCE(SUM({f}), 0) AS {f}" for f in _STATS_FIELDS)

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      if current_period_only:
        period_start, _ = current_period()
        await cur.execute(
          f"SELECT {sums} FROM orphee_clipper_usage WHERE user_id = %s AND period_start = %s",
          (user_id, period_start),
        )
      else:
        await cur.execute(f"SELECT {sums} FROM orphee_clipper_usage WHERE user_id = %s", (user_id,))
      row = await cur.fetchone()

  stats = dict(row) if row else {f: 0 for f in _STATS_FIELDS}
  stats["minutes_analyzed"] = float(stats["minutes_analyzed"])
  stats["cost_estimate"] = float(stats["cost_estimate"])
  return stats


async def db_get_global_usage_stats(current_period_only: bool) -> dict:
  """Mêmes agrégats, tous comptes confondus — vue admin globale."""
  sums = ", ".join(f"COALESCE(SUM({f}), 0) AS {f}" for f in _STATS_FIELDS)

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      if current_period_only:
        period_start, _ = current_period()
        await cur.execute(f"SELECT {sums} FROM orphee_clipper_usage WHERE period_start = %s", (period_start,))
      else:
        await cur.execute(f"SELECT {sums} FROM orphee_clipper_usage")
      row = await cur.fetchone()

  stats = dict(row) if row else {f: 0 for f in _STATS_FIELDS}
  stats["minutes_analyzed"] = float(stats["minutes_analyzed"])
  stats["cost_estimate"] = float(stats["cost_estimate"])
  return stats


def _verify_rate(rejected: int, corrected: int, evaluated: int) -> dict:
  return {
    "evaluated": evaluated, "rejected": rejected, "corrected": corrected,
    "rejection_rate": (rejected / evaluated) if evaluated else None,
    "correction_rate": (corrected / evaluated) if evaluated else None,
  }


async def db_get_verify_stats(user_id: Optional[str], current_period_only: bool) -> dict:
  """Taux de rejet/correction de verify (brief qualité, suite) — requêté
  live depuis orphee_clipper_moments plutôt qu'un compteur dénormalisé :
  un /retry force=true sur verify seule n'a aucun crochet naturel dans
  db_record_success/empty pour incrémenter un tel compteur, et ventiler par
  version de prompt (db_get_verify_stats_by_prompt_version) demanderait une
  dimension supplémentaire sur orphee_clipper_usage.

  `evaluated` exclut volontairement 'unverified' (verify jamais tourné/en
  échec) du dénominateur : sinon un run sans verify disponible diluerait les
  taux au lieu de simplement ne pas y contribuer. user_id=None : vue globale."""
  where = ["m.verify_status IN ('verified', 'verified_corrected', 'verify_rejected')"]
  params: list = []
  if user_id is not None:
    where.append("s.user_id = %s")
    params.append(user_id)
  if current_period_only:
    period_start, period_end = current_period()
    where.append("m.created_at >= %s AND m.created_at < %s")
    params.extend([period_start, period_end])
  where_sql = " AND ".join(where)

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        f"""
        SELECT
          COUNT(*) AS evaluated,
          COUNT(*) FILTER (WHERE m.verify_status = 'verify_rejected')   AS rejected,
          COUNT(*) FILTER (WHERE m.verify_status = 'verified_corrected') AS corrected
        FROM orphee_clipper_moments m JOIN orphee_clipper_sources s ON s.id = m.source_id
        WHERE {where_sql}
        """,
        params,
      )
      row = await cur.fetchone()

  return _verify_rate(row["rejected"] or 0, row["corrected"] or 0, row["evaluated"] or 0)


async def db_get_verify_stats_by_prompt_version(current_period_only: bool) -> list[dict]:
  """Même ventilation que db_get_verify_stats, groupée par version de
  prompt — vue admin globale, pour comparer la qualité de détection d'une
  version de prompt à l'autre."""
  where = ["m.verify_status IN ('verified', 'verified_corrected', 'verify_rejected')"]
  params: list = []
  if current_period_only:
    period_start, period_end = current_period()
    where.append("m.created_at >= %s AND m.created_at < %s")
    params.extend([period_start, period_end])
  where_sql = " AND ".join(where)

  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        f"""
        SELECT
          s.prompt_version,
          COUNT(*) AS evaluated,
          COUNT(*) FILTER (WHERE m.verify_status = 'verify_rejected')    AS rejected,
          COUNT(*) FILTER (WHERE m.verify_status = 'verified_corrected') AS corrected
        FROM orphee_clipper_moments m JOIN orphee_clipper_sources s ON s.id = m.source_id
        WHERE {where_sql}
        GROUP BY s.prompt_version
        ORDER BY s.prompt_version
        """,
        params,
      )
      rows = await cur.fetchall()

  return [
    {"prompt_version": r["prompt_version"], **_verify_rate(r["rejected"] or 0, r["corrected"] or 0, r["evaluated"] or 0)}
    for r in rows
  ]


async def db_rank_users_by_cost(current_period_only: bool, limit: int = 20) -> list[dict]:
  """Classement des comptes par coût — vue admin globale."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      if current_period_only:
        period_start, _ = current_period()
        await cur.execute(
          """
          SELECT u.id AS user_id, u.username, cu.cost_estimate, cu.analyses_succeeded
          FROM orphee_clipper_usage cu JOIN orphee_users u ON u.id = cu.user_id
          WHERE cu.period_start = %s
          ORDER BY cu.cost_estimate DESC LIMIT %s
          """,
          (period_start, limit),
        )
      else:
        await cur.execute(
          """
          SELECT u.id AS user_id, u.username, SUM(cu.cost_estimate) AS cost_estimate,
                 SUM(cu.analyses_succeeded) AS analyses_succeeded
          FROM orphee_clipper_usage cu JOIN orphee_users u ON u.id = cu.user_id
          GROUP BY u.id, u.username
          ORDER BY cost_estimate DESC LIMIT %s
          """,
          (limit,),
        )
      rows = await cur.fetchall()
  return [{**dict(r), "user_id": str(r["user_id"]), "cost_estimate": float(r["cost_estimate"])} for r in rows]


async def db_list_sources_for_user(user_id: str, limit: int = 20, offset: int = 0) -> list[dict]:
  """Dernières analyses d'un compte — vue admin par compte (liste cliquable
  vers le détail, déjà couvert par GET /clipper/sources/{id})."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT id, url, title, status, created_at, requested_start_seconds, requested_end_seconds,
               prompt_version, gemini_model, gemini_input_tokens, gemini_output_tokens,
               gemini_thinking_tokens, cost_estimate, error_code
        FROM orphee_clipper_sources
        WHERE user_id = %s
        ORDER BY created_at DESC
        LIMIT %s OFFSET %s
        """,
        (user_id, limit, offset),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def db_list_history(user_id: str, limit: int = 20, offset: int = 0) -> list[dict]:
  """Historique paginé d'un compte (GET /clipper/history, et sa variante
  admin pour un autre compte) — une ligne par source, avec le nombre de
  contenus et la miniature du mieux noté (si elle existe encore)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        """
        SELECT
          s.id, s.url, s.title, s.platform, s.status, s.created_at, s.purged_at,
          s.transcribe, s.warnings, s.requested_start_seconds, s.requested_end_seconds,
          s.prompt_version, s.gemini_model, s.gemini_input_tokens, s.gemini_output_tokens,
          s.gemini_thinking_tokens, s.cost_estimate, s.error_code,
          COUNT(m.id) AS contents_count,
          (ARRAY_AGG(m.id ORDER BY m.score DESC NULLS LAST))[1] AS top_moment_id,
          (ARRAY_AGG(m.thumbnail_path ORDER BY m.score DESC NULLS LAST))[1] AS top_thumbnail_path
        FROM orphee_clipper_sources s
        LEFT JOIN orphee_clipper_moments m ON m.source_id = s.id
        WHERE s.user_id = %s
        GROUP BY s.id
        ORDER BY s.created_at DESC
        LIMIT %s OFFSET %s
        """,
        (user_id, limit, offset),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def db_count_history(user_id: str) -> int:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT COUNT(*) AS n FROM orphee_clipper_sources WHERE user_id = %s", (user_id,))
      row = await cur.fetchone()
  return row["n"] if row else 0


async def db_recover_interrupted_sources() -> int:
  """Repasse en FAILED les sources restées actives — même logique que
  job_store.db_recover_interrupted_jobs (brief point 9). Plus de quota à
  rendre : rien n'est jamais consommé avant un succès réel."""
  active = await db_list_active_sources()
  for source in active:
    await update_source(
      str(source["id"]), status=FAILED, error="Le traitement a été interrompu, relance-le.",
      error_code="INTERNAL",
    )
    await db_record_failure(str(source["user_id"]))
  return len(active)


# ── Alerte admin unique (Gemini 402) ─────────────────────────────────────────

async def gemini_alert_already_sent() -> bool:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT gemini_alert_sent FROM orphee_metrics LIMIT 1")
      row = await cur.fetchone()
  return bool(row and row.get("gemini_alert_sent"))

async def set_gemini_alert_sent(value: bool) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute("UPDATE orphee_metrics SET gemini_alert_sent = %s", (value,))
    await conn.commit()


# ── Disjoncteur de facturation (brief phase B, tâche 3, 2026-11-18) ────────
#
# Jamais réarmé automatiquement (même par un appel Gemini/Whisper qui
# réussirait ailleurs) : seule une action admin explicite (db_rearm_
# billing_kill_switch) referme le disjoncteur — un solde IA peut rester
# instable un moment, une réussite isolée ne le prouve pas.

async def db_is_billing_kill_switch_active() -> bool:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT billing_kill_switch_active FROM orphee_metrics LIMIT 1")
      row = await cur.fetchone()
  return bool(row and row.get("billing_kill_switch_active"))


async def db_activate_billing_kill_switch(reason: str) -> None:
  """Idempotent — n'écrase pas opened_at/reason d'une ouverture déjà en
  cours (brief phase B, tâche 3) : le PREMIER déclenchement fait foi pour
  l'admin qui diagnostique, pas le dernier appel Gemini/Whisper en échec."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      UPDATE orphee_metrics SET
        billing_kill_switch_active = TRUE,
        billing_kill_switch_reason = COALESCE(billing_kill_switch_reason, %s),
        billing_kill_switch_opened_at = COALESCE(billing_kill_switch_opened_at, now())
      """,
      (reason,),
    )
    await conn.commit()


async def db_rearm_billing_kill_switch(admin_user_id: str) -> None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      """
      UPDATE orphee_metrics SET
        billing_kill_switch_active = FALSE,
        billing_kill_switch_reason = NULL,
        billing_kill_switch_opened_at = NULL,
        billing_kill_switch_rearmed_by = %s,
        billing_kill_switch_rearmed_at = now()
      """,
      (admin_user_id,),
    )
    await conn.commit()


async def db_get_billing_kill_switch_state() -> dict:
  """Détail complet — admin seulement (vue /admin/clipper)."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT billing_kill_switch_active, billing_kill_switch_reason, billing_kill_switch_opened_at, "
        "billing_kill_switch_rearmed_by, billing_kill_switch_rearmed_at FROM orphee_metrics LIMIT 1",
      )
      row = await cur.fetchone()
  return dict(row) if row else {}


# ── Journal global des coûts IA réels (brief phase B, tâche 3, 2026-11-18) —
# seule source fiable pour les plafonds budgétaires journalier/mensuel
# globaux (orphee_clipper_usage est bucketé par utilisateur+mois, pas
# adapté à une somme globale par jour). ─────────────────────────────────────

async def db_log_global_cost(source: str, usd_amount: float) -> None:
  if usd_amount <= 0:
    return
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_global_cost_log (source, usd_amount) VALUES (%s, %s)", (source, usd_amount),
    )
    await conn.commit()


async def db_get_global_cost_since(since: datetime) -> float:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT coalesce(sum(usd_amount), 0) AS total FROM orphee_global_cost_log WHERE occurred_at >= %s", (since,))
      row = await cur.fetchone()
  return float(row["total"])
