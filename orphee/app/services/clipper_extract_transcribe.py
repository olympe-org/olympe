"""Transcription Whisper PAR EXTRAIT sélectionné (phase C, tâche 5,
2026-11-18) — distincte de la transcription PLEINE VIDÉO faite pendant
l'analyse principale (clipper_pipeline._detect_and_transcribe, qui alimente
le recalage des bornes). Ici : un extrait précis (un `moment`), audio pris
dans l'ordre : l'audio local, le proxy local, puis — fichiers expirés — le
téléchargement du SEUL segment audio nécessaire (quelques Mo). Timestamps
recalés sur la timeline SOURCE, persistés
immédiatement, jamais rejoués si déjà faits avec la même config (brief
phase A, résistance — même esprit que les tranches Gemini).

Tout passe par services/transcribe.py (modèle isolé derrière
TRANSCRIBE_MODEL) — aucun appel OpenAI direct ici."""
import os
import shutil
import tempfile

from .. import clipper_store, task_queue
from ..config import RESOURCE_CONTENTION_RETRY_SECONDS, TRANSCRIBE_MODEL, WHISPER_PRICE_PER_MINUTE
from ..storage import fsops, paths, retention
from . import budget, ffmpeg, source_audio
from . import transcribe as transcribe_service
from .clipper_errors import ClipperError
from .clipper_timeline import offset_words
from .languages import to_whisper_language


# Colonne subtitle_language de la clé de cache : toujours NULL (= langue
# d'origine) depuis que la traduction est un service séparé.
_ORIGINAL_LANGUAGE = None


def _pick_local_source_file(moment: dict) -> str | None:
  """Priorité au fichier le plus léger déjà valide (brief : "aucun
  retéléchargement si valide") — audio.mp3 (déjà juste l'audio, le plus
  rapide à couper) puis le proxy 720p. Sans fichier local, l'appelant
  télécharge le seul segment audio nécessaire.
  L'existence du FICHIER est vérifiée ici ; son intégrité réelle (via
  ffmpeg.ensure_valid_media) est à la charge de l'appelant au moment de
  l'extraction — cohérent avec le reste du pipeline (brief phase A,
  résistance), pas revalidé deux fois."""
  for path in (moment.get("audio_path"), moment.get("proxy_path")):
    if path and os.path.exists(path):
      return path
  return None


async def transcribe_extract(
  moment_id: str, start: float | None = None, end: float | None = None,
  lease: "task_queue.TaskLease | None" = None,
) -> dict:
  """Transcrit (ou relit depuis le cache) un extrait d'un moment, TOUJOURS
  dans la langue audio d'origine — une langue de sous-titres différente est
  obtenue ensuite par traduction (montage/translations.py), jamais par
  Whisper. [start, end] (timeline source) : bornes du clip monté ; par
  défaut celles du moment. Retourne la ligne orphee_clipper_extract_transcripts
  (status='done' si déjà en cache ou si cet appel vient de réussir)."""
  moment = await clipper_store.db_get_moment_for_transcription(moment_id)
  if moment is None:
    raise ClipperError("INTERNAL", "Moment introuvable.")
  await retention.touch_source(str(moment["source_id"]))  # dernier accès : garde le proxy/audio 48 h de plus

  original_language = moment.get("audio_language_used")
  start_abs = float(start if start is not None else moment["start_seconds"])
  end_abs = float(end if end is not None else moment["end_seconds"])
  # Clé de cache : les colonnes start/end_seconds sont des NUMERIC(.., 3). Une
  # borne à plus de 3 décimales (ex. 849.017233, bornes d'une scène) est stockée
  # arrondie et la recherche par égalité exacte ne la retrouvait JAMAIS -> cache
  # toujours raté, Whisper refacturé à chaque tentative. La clé est donc la
  # milliseconde ; l'audio et les décalages de mots gardent les bornes EXACTES
  # (sinon le 1er mot passerait sous le début du clip et serait filtré).
  key_start, key_end = round(start_abs, 3), round(end_abs, 3)
  requested_start = float(moment["requested_start_seconds"] or 0.0)
  file_start = start_abs - requested_start
  file_end = end_abs - requested_start

  existing = await clipper_store.db_get_extract_transcript(moment_id, key_start, key_end, _ORIGINAL_LANGUAGE, TRANSCRIBE_MODEL)
  if existing is not None and existing["status"] == "done":
    return existing  # brief : jamais retranscrit avec la même config

  record_id = existing["id"] if existing is not None else await clipper_store.db_create_extract_transcript_pending(
    moment_id, key_start, key_end, _ORIGINAL_LANGUAGE, TRANSCRIBE_MODEL,
  )

  source_file = _pick_local_source_file(moment)
  work_dir = tempfile.mkdtemp(prefix="clipper_extract_audio_")
  try:
    audio_segment = os.path.join(work_dir, "segment.mp3")
    if source_file is not None:
      try:
        await ffmpeg.ensure_valid_media(source_file)
      except ClipperError as e:
        await clipper_store.db_fail_extract_transcript(record_id, e.message, e.code)
        raise
    try:
      if source_file is not None:
        await ffmpeg.extract_audio_segment_mono(moment_id, source_file, file_start, file_end, audio_segment)
      else:
        # Fichiers expirés (ou jamais produits) : seul le segment audio utile
        # est téléchargé — jamais la vidéo, jamais d'attente d'une restauration.
        audio_segment = await source_audio.download_audio_segment(
          moment_id, moment.get("source_webpage_url") or moment["url"], moment.get("platform") or "",
          start_abs, end_abs, paths.tmp_dir(lease.task_id if lease is not None else f"extract-{moment_id}"),
          audio_language=original_language, lease=lease,
        )
      # Créneau global "transcription" (brief phase B, tâche 2) — attend un
      # créneau libre plutôt que de lancer Whisper sans borne de concurrence
      # réelle, tous workers confondus. Sans objet hors contexte de file
      # (lease=None, tests/usage direct) : comportement inchangé.
      if lease is not None:
        async with task_queue.resource_slot(task_queue.RESOURCE_TRANSCRIPTION, lease, RESOURCE_CONTENTION_RETRY_SECONDS):
          words_relative = await transcribe_service.transcribe_words(
            audio_segment, language=to_whisper_language(original_language),
          )
      else:
        words_relative = await transcribe_service.transcribe_words(
          audio_segment, language=to_whisper_language(original_language),
        )
    except task_queue.TaskRequeueWithoutAttempt:
      raise  # contention passagère (créneau plein, disjoncteur ouvert) : ni échec ni transcription ratée
    except Exception as e:
      err = e if isinstance(e, ClipperError) else ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
      await clipper_store.db_fail_extract_transcript(record_id, err.message, err.code)
      if isinstance(err, ClipperError) and err.is_payment_exhausted:
        await budget.handle_billing_exhausted(err.message)
      raise err
  finally:
    shutil.rmtree(work_dir, ignore_errors=True)
    if source_file is None:
      fsops.delete_quietly(paths.tmp_dir(lease.task_id if lease is not None else f"extract-{moment_id}"),
                           "transcription d'extrait terminée : segment audio temporaire")

  words_absolute = offset_words(words_relative, start_abs)
  minutes_transcribed = (end_abs - start_abs) / 60
  cost_estimate = minutes_transcribed * WHISPER_PRICE_PER_MINUTE

  await clipper_store.db_finish_extract_transcript(record_id, words_absolute, minutes_transcribed, cost_estimate)
  # Journal global (brief phase B, tâche 3) — cette dépense compte pour les
  # plafonds budgétaires au même titre que la détection/le verify.
  await clipper_store.db_log_global_cost("whisper_extract", cost_estimate)

  record = await clipper_store.db_get_extract_transcript(moment_id, key_start, key_end, _ORIGINAL_LANGUAGE, TRANSCRIBE_MODEL)
  if record is not None:
    return record
  # Relecture vide (ne doit plus arriver) : la transcription vient d'être écrite
  # et payée, on renvoie ce qu'on a en main plutôt que de perdre le résultat.
  return {
    "id": record_id, "moment_id": moment_id, "start_seconds": key_start, "end_seconds": key_end, "status": "done",
    "words": words_absolute, "minutes_transcribed": minutes_transcribed, "cost_estimate": cost_estimate,
  }
