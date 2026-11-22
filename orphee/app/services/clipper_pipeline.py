import asyncio
import os
import shutil
import tempfile

from .. import admin_settings, clipper_store, task_queue
from ..storage import fsops, paths
import re

from ..config import (
  CLIPPER_ANALYSIS_MODE, CLIPPER_CHUNK_CONCURRENCY, CLIPPER_CHUNK_OVERLAP_SECONDS, CLIPPER_CHUNK_SECONDS,
  CLIPPER_MAX_ANALYSIS_SECONDS, CLIPPER_PROXY_FFMPEG_THREADS, GEMINI_MODEL, GEMINI_THINKING_LEVEL,
  GEMINI_VERIFY_MODEL, PI_CIRCUIT_BREAKER_ALERT_DEDUP_SECONDS, PI_CIRCUIT_BREAKER_OPEN_SECONDS,
  SILENCE_MIN_DURATION_SECONDS, SILENCE_NOISE_DB, SILENCE_SEARCH_WINDOW_SECONDS,
  SITE_LANGUAGE, TRANSCRIBE_MODEL, YTDLP_PROXY_PLATFORMS,
)
from . import budget, clipper_chunking, ffmpeg, gemini_clipper, gemini_verify, yt_dlp
from . import transcribe as transcribe_service
from .clipper_errors import ClipperError, error_kind_for_code, map_download_error
from .clipper_timeline import offset_contents, offset_words
from .download_strategy import estimate_format_bitrate_bps, measure_throughput_bps, pick_probe_url, should_download_whole
from .email import (
  send_clipper_analysis_failed, send_clipper_moments_ready, send_pi_circuit_breaker_alert,
)
from .languages import language_label, to_whisper_language
from .pricing import estimate_analysis_cost, estimate_verify_cost
from .prompts.clipper_moments import PROMPT_VERSION
from .recalibrate import recalibrate_moments, recalibrate_moments_by_silence

# Marge avant/après chaque segment envoyé à l'étape verify (brief qualité) —
# fixe, pas un réglage : juste de quoi donner un peu de contexte visuel
# autour d'une borne, pas une vraie fenêtre d'analyse.
VERIFY_CLIP_MARGIN_SECONDS = 1.0

from psycopg.types.json import Jsonb


def _classify_non_clipper_error(e: Exception) -> ClipperError:
  """Même règle que _tracked_critical_step pour les étapes NON critiques
  (proxy_720p/thumbnails/verify, brief phase B, tâche 3, 2026-11-18) : un
  RuntimeError (yt-dlp/ffmpeg) passe par le catalogue de motifs connus
  plutôt que de retomber sur INTERNAL, qui ne dit rien d'actionnable à
  l'admin qui diagnostique un step_failed non critique."""
  return (
    e if isinstance(e, ClipperError) else
    map_download_error(str(e)) if isinstance(e, RuntimeError) else
    ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
  )


def _fmt_hhmmss(seconds: float) -> str:
  h, rem = divmod(int(seconds), 3600)
  m, s = divmod(rem, 60)
  return f"{h:02d}:{m:02d}:{s:02d}"


def _steps_to_run(resume: dict | None, only_steps: set[str] | None) -> list[str]:
  """Quelles étapes (re)lancer. `only_steps` prime (reprise ciblée, brief
  point 4) ; sinon tout ce qui n'est pas déjà `done`/`skipped` dans `resume`,
  ou tout depuis le début pour une analyse neuve (resume=None).

  Chaque étape non faite, pas seulement la « première » suivie du reste en
  bloc (bug réel constaté, brief qualité, 2026-11-17) : depuis le
  téléchargement natif en parallèle (brief point 2), `download` (le
  téléchargement de repli, en tâche de fond) peut encore échouer alors que gemini/whisper/recalibrate/
  proxy_720p — qui viennent APRÈS dans ALL_STEPS — ont déjà réussi. L'ancien
  calcul (reprise à partir du premier pas non `done`, puis TOUT le reste de
  la liste) aurait alors inclus gemini dans steps_to_run et l'aurait fait
  rappeler (et rebillé) sur un simple /retry sans force=true, sans même que
  le garde-fou force=true s'applique (il ne regarde que `only_steps`, jamais
  rempli sur une reprise « au premier pas incomplet »)."""
  if only_steps:
    return [s for s in clipper_store.ALL_STEPS if s in only_steps]
  if not resume:
    return list(clipper_store.ALL_STEPS)
  steps_state = resume.get("steps") or {}
  done_or_skipped = {
    s for s in clipper_store.ALL_STEPS if (steps_state.get(s) or {}).get("status") in ("done", "skipped")
  }
  return [s for s in clipper_store.ALL_STEPS if s not in done_or_skipped]


async def prepare_retry(
  source_id: str, user_id: str, requested_steps: list[str] | None, force: bool,
  thinking_level: str | None = None,
) -> dict:
  """Valide et prépare une reprise (POST /clipper/sources/{id}/retry, brief
  point 4) — ne lance rien elle-même, retourne les kwargs pour
  `run_analysis` (à passer à background_tasks.add_task) + un résumé pour la
  réponse HTTP immédiate.

  thinking_level : surcharge GEMINI_THINKING_LEVEL pour ce retry seul (brief
  variabilité, suite) — sans effet si gemini n'est pas rejoué cette fois."""
  source = await clipper_store.ensure_source_in_memory(source_id)
  if source is None:
    raise ClipperError("INTERNAL", "Source introuvable.")
  if str(source.get("user_id")) != str(user_id):
    raise ClipperError("INTERNAL", "Accès refusé.")
  if source.get("status") in clipper_store.ACTIVE_STATUSES:
    raise ClipperError("INTERNAL", "Cette source est déjà en cours d'analyse.")

  only_steps = set(requested_steps) if requested_steps else None
  unknown = (only_steps or set()) - set(clipper_store.ALL_STEPS)
  if unknown:
    raise ClipperError("INTERNAL", f"Étape(s) inconnue(s) : {', '.join(sorted(unknown))}")

  steps_state = source.get("steps") or {}
  already_billed = {
    s for s in ("gemini", "whisper", "verify")
    if (steps_state.get(s) or {}).get("status") == "done"
  }
  if only_steps and not force and (only_steps & already_billed):
    raise ClipperError(
      "INTERNAL",
      "Ces étapes ont déjà un résultat en base (" + ", ".join(sorted(only_steps & already_billed)) + ") — "
      "passe force=true pour les relancer (nouveau coût Gemini/Whisper).",
    )

  steps_to_run = _steps_to_run(source, only_steps)
  new_cost_may_be_incurred = bool({"gemini", "whisper"} & set(steps_to_run))

  # Brief phase B, tâche 3, 2026-11-18 : même garde-fou que /sources (POST),
  # mais seulement si CE retry peut réellement coûter — un retry thumbnails/
  # verify-only ne doit jamais être bloqué par le disjoncteur de facturation
  # ou un plafond budgétaire qui ne le concerne pas. Vérifié AVANT le
  # update_source(status=ANALYZING) ci-dessous, pour ne jamais laisser la
  # source bloquée en "analyzing" sans aucune tâche enfilée derrière.
  if new_cost_may_be_incurred:
    await budget.assert_launch_allowed()

  # Copie avant toute écriture : `source` est le MÊME dict que celui vivant
  # dans clipper_store._sources (ensure_source_in_memory ne copie pas). Sans
  # ce snapshot, le update_source(status=ANALYZING...) ci-dessous — puis
  # chaque persistance immédiate pendant le pipeline — muterait `resume` en
  # place, et run_analysis relirait des valeurs déjà écrasées (ex. le calcul
  # "tokens déjà payés + nouveaux tokens" en force=true doublerait les
  # nouveaux tokens au lieu d'ajouter les anciens).
  resume_snapshot = dict(source)

  await clipper_store.update_source(
    source_id, status=clipper_store.ANALYZING, error=None, error_code=None,
    message="Reprise de l'analyse...",
  )

  run_kwargs = dict(
    source_id=source_id, user_id=str(source["user_id"]), url=source["url"], platform=source["platform"],
    requested_start=float(source["requested_start_seconds"]), requested_end=float(source["requested_end_seconds"]),
    channel_name=source.get("channel_name"), video_title=source.get("title"),
    audio_language=source.get("audio_language_used"), transcribe=bool(source.get("transcribe", True)),
    resume=resume_snapshot, only_steps=only_steps, thinking_level=thinking_level,
  )
  return {
    "steps_to_run": steps_to_run,
    "new_cost_may_be_incurred": new_cost_may_be_incurred,
    "run_kwargs": run_kwargs,
  }


async def run_analysis(
  source_id: str, user_id: str, url: str, platform: str,
  requested_start: float, requested_end: float,
  channel_name: str | None, video_title: str | None,
  audio_language: str | None = None, transcribe: bool = True,
  resume: dict | None = None, only_steps: set[str] | None = None,
  thinking_level: str | None = None, lease: "task_queue.TaskLease | None" = None,
  attempt: int = 1, max_attempts: int = 1,
) -> None:
  """Pipeline complet d'analyse d'une source clipper — téléchargement, proxy/
  lowres/audio, Gemini + transcription en parallèle, recalage, miniatures.

  S'arrête à `analyzed` (contenus en base, éventuellement aucun) : pas de
  sélection ni de rendu ici.

  `resume`/`only_steps` : reprise via /retry (brief point 4) — chaque étape
  déjà `done` dans `resume` est réutilisée sans être rejouée (donc sans
  rappeler Gemini/Whisper), sauf si explicitement listée dans `only_steps`.

  `lease` : bail de la tâche de la file (brief phase A) dont cette exécution
  découle — `lease.task_id` signale qu'une étape forcée (force=true) vient
  de tourner (voir task_queue.mark_forced_step_done), pour qu'une reprise
  ultérieure de LA MÊME tâche ne la force plus une deuxième fois ; les 3
  champs du bail (task_id/worker_id/lease_token) fencent aussi la
  persistance par tranche Gemini (brief phase A, résistance, suite,
  2026-11-18) — une écriture tardive d'un thread resté vivant après
  l'arrêt du worker (asyncio.to_thread non interruptible) est rejetée si le
  bail a changé de main depuis. None hors contexte de file (tests, usage
  direct) — aucun effet dans ce cas.

  `attempt`/`max_attempts` : tentative courante dans la file (brief phase A,
  résistance, 2026-11-18) — décide si un échec métier est DÉFINITIF
  (dernière tentative, ou erreur `permanent`) ou juste transitoire avec une
  nouvelle tentative automatique à venir (voir _handle_failure) : seul le
  cas définitif envoie l'email d'échec et incrémente le compteur, pour ne
  pas spammer l'utilisateur à chaque tentative intermédiaire. Défauts (1/1)
  = toujours définitif, comportement inchangé hors contexte de file.
  """
  # Posé AVANT tout step_start/done/failed (brief phase A, résistance, suite,
  # 2026-11-18, point 2) : clipper_store._update_step le lit pour taguer
  # l'historique par étape (orphee_clipper_step_history) sans faire passer
  # `attempt` en paramètre explicite à travers toute la pile d'appels.
  await clipper_store.update_source(source_id, current_attempt=attempt)

  # Aucun brut 1080p n'est conservé (les rendus retéléchargent leurs segments
  # utiles en 1080p) : `source_video` est un fichier TRANSITOIRE, téléchargé
  # seulement quand une variante native 360p/720p n'est pas disponible
  # (plateformes sans variantes, vidéos verticales...) et supprimé en fin
  # d'exécution avec tout son dossier temporaire.
  work_dir = paths.tmp_dir(lease.task_id if lease is not None else source_id)
  source_video = os.path.join(work_dir, "source.mp4")
  fsops.ensure_dir(paths.source_dir(source_id))
  proxy = paths.proxy_path(source_id)
  lowres = resume.get("lowres_path") if resume else None
  lowres = lowres or paths.lowres_path(source_id)
  audio = resume.get("audio_path") if resume else None
  audio = audio or paths.audio_path(source_id)
  range_duration = requested_end - requested_start
  video_minutes = range_duration / 60

  steps_to_run = set(_steps_to_run(resume, only_steps))
  resume_steps_state = (resume or {}).get("steps") or {}
  already_analyzed = bool(resume) and resume.get("status") == clipper_store.ANALYZED

  def _already_done(step: str) -> bool:
    return resume is not None and step not in steps_to_run and (resume_steps_state.get(step) or {}).get("status") == "done"

  async def _done_and_valid(step: str, *paths: str | None) -> bool:
    """Comme _already_done, mais revalide le(s) fichier(s) persisté(s) via
    ffprobe avant de faire confiance au statut "done" (brief phase A,
    résistance, 2026-11-18) : un fichier absent ou corrompu (laissé par une
    tentative tuée en plein milieu, avant ce correctif, ou par un disque
    défaillant) ne doit JAMAIS être réutilisé tel quel — l'étape repart
    automatiquement, SANS jamais rappeler Gemini/Whisper (elles ne
    produisent aucun fichier, seulement du contenu déjà persisté en base :
    hors de portée de cette revalidation, par construction — seules
    download/lowres_audio/proxy_720p appellent cette fonction)."""
    if not _already_done(step):
      return False
    for path in paths:
      if not path:
        return False
      try:
        await ffmpeg.ensure_valid_media(path)
      except ClipperError as e:
        print(f"[clipper] source={source_id} étape '{step}' marquée done mais fichier invalide ({path}) : "
              f"{e.message} — régénération automatique.")
        await clipper_store.add_warning(
          source_id, f"Un fichier de l'étape « {step} » était corrompu ou manquant : régénéré automatiquement.",
        )
        return False
    return True

  # Tâche de fond du téléchargement de repli transitoire (YouTube seulement,
  # quand une variante native manque) : None sinon — sert aussi de garde d'annulation
  # (voir les except ci-dessous) pour ne jamais laisser un téléchargement
  # orphelin continuer après l'échec/l'annulation de toute l'analyse.
  source_task: asyncio.Task | None = None
  proxy_task: asyncio.Task | None = None
  lowres_native: str | None = None
  proxy_native: str | None = None
  # Même garde d'annulation que source_task : lancée avant les miniatures,
  # jointe juste après — ne doit jamais continuer orpheline en arrière-plan
  # si l'analyse échoue/est annulée entre les deux.
  verify_task: asyncio.Task | None = None

  # Disjoncteur Pi/proxy (brief phase B, tâche 2, 2026-11-18) — vérifié AVANT
  # le bloc try (donc PAS converti en échec de source par le except Exception
  # ci-dessous) : une tâche qui ne peut pas utiliser le proxy résidentiel
  # pour le moment doit repartir en file sans consommer de tentative ni
  # toucher au statut de la source, pas échouer. Sans objet si le
  # téléchargement n'est de toute façon pas nécessaire (déjà valide en
  # reprise) ou si cette plateforme ne passe jamais par le proxy.
  # `download` n'a plus de fichier propre : il est « fait » quand ses dérivés
  # (360p + audio, proxy 720p) sont tous présents et valides.
  lowres_audio_already_valid = await _done_and_valid(
    "lowres_audio",
    resume.get("lowres_path") if resume else None,
    resume.get("audio_path") if resume else None,
  )
  proxy_already_valid = await _done_and_valid("proxy_720p", resume.get("proxy_path") if resume else None)
  download_already_valid = _already_done("download") and lowres_audio_already_valid and proxy_already_valid
  if not download_already_valid and platform in YTDLP_PROXY_PLATFORMS and lease is not None:
    if not await task_queue.circuit_breaker_may_proceed(task_queue.RESOURCE_PI_DOWNLOAD, lease):
      raise task_queue.TaskRequeueWithoutAttempt(
        "Téléchargement via le proxy résidentiel temporairement indisponible (disjoncteur ouvert).",
        retry_delay_seconds=PI_CIRCUIT_BREAKER_OPEN_SECONDS,
      )

  try:
    # ── download ──────────────────────────────────────────────────────────
    if download_already_valid:
      pass
    elif platform == "youtube":
      # Variantes natives 360p (Gemini) et 720p (proxy) en parallèle, à la
      # bonne résolution — aucun 1080p. Si l'une n'est pas proposée pour cette
      # vidéo, un téléchargement de repli TRANSITOIRE (`source_task`) tourne
      # en tâche de fond et sert à la dériver localement. Ne retélécharge pas
      # une variante déjà valide.
      source_task, lowres_native, proxy_native = await _start_youtube_variant_downloads(
        source_id, work_dir, url, requested_start, requested_end, source_video, audio_language,
        need_lowres_native=not lowres_audio_already_valid, need_proxy_native=not proxy_already_valid,
      )
    else:
      await _tracked_critical_step(source_id, "download", _download_range(
        source_id, url, platform, requested_start, requested_end, source_video, audio_language, work_dir,
      ))

    await clipper_store.update_source(source_id, status=clipper_store.ANALYZING)

    # ── lowres_audio ──────────────────────────────────────────────────────
    # 360p + audio passent en premier, seuls, avec tous les cœurs — le proxy
    # 720p (ci-dessous) n'est lancé qu'une fois qu'ils sont prêts, pour ne
    # jamais leur faire concurrence sur le chemin critique (diagnostic de
    # contention CPU : 3 transcodages simultanés sur 4 cœurs faisaient
    # passer 360p+audio de ~65s à 166s). Sans objet si lowres_native est déjà
    # arrivé (copie, pas de réencodage).
    if lowres_audio_already_valid:
      lowres, audio = resume["lowres_path"], resume["audio_path"]
      for native in (lowres_native,):
        if native and os.path.exists(native):
          shutil.rmtree(os.path.dirname(native), ignore_errors=True)
    else:
      # Message posé seulement si cette étape va réellement tourner — sinon
      # une reprise ciblée sur une autre étape afficherait un statut trompeur
      # pour un travail en fait déjà fait (brief historique/retry, point 2).
      await clipper_store.update_source(source_id, message="Génération de la version basse résolution (360p) et extraction audio...")
      await _tracked_critical_step(source_id, "lowres_audio", _make_lowres_and_audio(
        source_id, source_task, source_video, lowres, audio, lowres_native,
      ))
      await clipper_store.update_source(source_id, lowres_path=lowres, audio_path=audio)

    # Le proxy 720p ne sert qu'au front (lecture/scrub pendant la sélection),
    # jamais à l'analyse : lancé maintenant (360p/audio déjà prêts), en
    # parallèle de Gemini/Whisper — jamais attendu avant `analyzed`, et ne
    # fait jamais échouer l'analyse si sa génération rate (étape non
    # critique). Threads limités (CLIPPER_PROXY_FFMPEG_THREADS) pour ne pas
    # concurrencer Gemini/Whisper (réseau, pas CPU, mais le conteneur reste
    # à 4 cœurs pour tout le reste) — sans objet si proxy_native est déjà
    # arrivé (juste déplacé, aucun ré-encodage).
    if not proxy_already_valid:
      proxy_task = asyncio.create_task(_run_proxy_step(source_id, source_task, source_video, proxy, proxy_native))
    elif proxy_native and os.path.exists(proxy_native):
      shutil.rmtree(os.path.dirname(proxy_native), ignore_errors=True)

    # ── gemini + whisper (parallèles, chacun suivi + persisté dès réception) ─
    gemini_already_done = _already_done("gemini") and resume.get("gemini_contents_raw") is not None
    gemini_resume = (
      (resume["gemini_contents_raw"], resume.get("gemini_input_tokens") or 0,
       resume.get("gemini_output_tokens") or 0, resume.get("gemini_thinking_tokens") or 0,
       resume.get("gemini_run_id"))
      if gemini_already_done else None
    )
    whisper_already_done = _already_done("whisper") and resume.get("transcript_words_raw") is not None
    whisper_resume = resume["transcript_words_raw"] if whisper_already_done else None

    forced_gemini_rerun = bool(only_steps and "gemini" in only_steps
                                and (resume_steps_state.get("gemini") or {}).get("status") == "done")
    forced_whisper_rerun = bool(only_steps and "whisper" in only_steps and transcribe
                                 and (resume_steps_state.get("whisper") or {}).get("status") == "done")

    gemini_will_run = gemini_resume is None
    whisper_will_run = transcribe and whisper_resume is None
    # Un des deux (re)tourne vraiment ici -> `contents`/`words` ci-dessous
    # sont FRAIS, pas réutilisés depuis `resume` : les moments déjà en base
    # (brief point 4, retry) doivent être remplacés, pas simplement patchés.
    contents_regenerated = gemini_will_run or whisper_will_run
    # verify (brief qualité) : indépendante de gemini/whisper — un retry
    # ciblé sur "verify" seule (only_steps={"verify"}) doit pouvoir la
    # relancer SANS rappeler Gemini, et inversement un retry gemini-only ne
    # la relance pas automatiquement (retriable séparément, par design).
    verify_will_run = not _already_done("verify")
    if gemini_will_run or whisper_will_run:
      if gemini_will_run and whisper_will_run:
        detect_message = "Détection des contenus (Gemini) et transcription (Whisper) en cours..."
      elif gemini_will_run:
        detect_message = "Détection des contenus (Gemini) en cours..."
      else:
        detect_message = "Transcription (Whisper) en cours..."
      await clipper_store.update_source(source_id, message=detect_message)

    contents_raw, gemini_input_tokens, gemini_output_tokens, gemini_thinking_tokens, words, gemini_run_id = await _detect_and_transcribe(
      source_id, lowres, audio, platform, channel_name, video_title, range_duration, audio_language,
      transcribe=transcribe, gemini_resume=gemini_resume, whisper_resume=whisper_resume,
      thinking_level=thinking_level, attempt=attempt, lease=lease,
    )

    if forced_gemini_rerun:
      gemini_input_tokens += resume.get("gemini_input_tokens") or 0
      gemini_output_tokens += resume.get("gemini_output_tokens") or 0
      gemini_thinking_tokens += resume.get("gemini_thinking_tokens") or 0
      await clipper_store.update_source(
        source_id, gemini_input_tokens=gemini_input_tokens, gemini_output_tokens=gemini_output_tokens,
        gemini_thinking_tokens=gemini_thinking_tokens,
        gemini_tokens=gemini_input_tokens + gemini_output_tokens + gemini_thinking_tokens,
      )
      await clipper_store.add_warning(
        source_id, "Gemini relancé manuellement (force=true) : coût supplémentaire engagé en plus de l'appel précédent.",
      )
      if lease:
        await task_queue.mark_forced_step_done(lease.task_id, "gemini")

    whisper_minutes_for_cost = 0.0
    if transcribe:
      whisper_minutes_for_cost = video_minutes
      if forced_whisper_rerun:
        prior_minutes = float(resume.get("transcribe_minutes") or 0)
        whisper_minutes_for_cost += prior_minutes
        await clipper_store.update_source(source_id, transcribe_minutes=whisper_minutes_for_cost)
        await clipper_store.add_warning(
          source_id, "Whisper relancé manuellement (force=true) : coût supplémentaire engagé en plus de l'appel précédent.",
        )
        if lease:
          await task_queue.mark_forced_step_done(lease.task_id, "whisper")

    # ── recalage (toujours recalculé depuis contents_raw/words — rapide,
    # déterministe, et doit rester cohérent même en reprise partielle) ──────
    await clipper_store.update_source(
      source_id, message="Recalage des bornes sur les mots..." if words else "Recalage des bornes...",
    )
    await clipper_store.step_start(source_id, "recalibrate")
    try:
      if words:
        contents = recalibrate_moments(contents_raw, words)
      elif not transcribe:
        silences = await ffmpeg.detect_silences(source_id, audio, SILENCE_NOISE_DB, SILENCE_MIN_DURATION_SECONDS)
        contents = recalibrate_moments_by_silence(contents_raw, silences, SILENCE_SEARCH_WINDOW_SECONDS)
      else:
        contents = contents_raw
      await clipper_store.step_done(source_id, "recalibrate")
    except asyncio.CancelledError:
      raise
    except Exception as e:
      err = (
        e if isinstance(e, ClipperError) else
        map_download_error(str(e)) if isinstance(e, RuntimeError) else
        ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
      )
      await clipper_store.step_failed(source_id, "recalibrate", err.code, err.message)
      raise err

    # verify (brief qualité, non critique) : lancée ici, AVANT l'offset, pour
    # lire les segments en secondes-dans-le-fichier (comme les miniatures) et
    # extraire les bons clips depuis `lowres` — tourne en parallèle des
    # miniatures (aucune dépendance commune), jointe juste après elles.
    verify_task = (
      asyncio.create_task(_run_verify_step(source_id, lowres, contents, audio_language)) if verify_will_run else None
    )

    # Jonction du téléchargement de repli éventuel et du proxy 720p : les
    # miniatures ci-dessous lisent le proxy (ou, à défaut, ce fichier de
    # repli) ; l'échec (et le marquage `download` en échec) est déjà géré dans
    # _start_youtube_variant_downloads si le téléchargement a vraiment échoué.
    await _settle_source_download(source_id, source_task)
    if proxy_task is not None:
      await proxy_task  # ne lève jamais (étape non critique) : les miniatures lisent le proxy

    # ── miniatures (non critique) ───────────────────────────────────────────
    await clipper_store.update_source(source_id, message="Génération des miniatures...")
    thumb_dir = paths.thumbnails_dir(source_id)
    thumb_source = next((p for p in (proxy, source_video) if os.path.isfile(p)), proxy)
    contents = await _run_thumbnails_step(source_id, thumb_source, thumb_dir, contents)

    if verify_task is not None:
      contents, verify_in_tok, verify_out_tok, verify_think_tok = await verify_task
      # Coût verify journalisé À PART de cost_estimate (même esprit que
      # pricing.estimate_verify_cost, brief qualité) mais dans le même
      # journal GLOBAL que gemini/whisper (brief phase B, tâche 3,
      # 2026-11-18) : les plafonds budgétaires couvrent explicitement
      # "Gemini + verify + Whisper", pas seulement la détection principale.
      await clipper_store.db_log_global_cost(
        "verify", await estimate_verify_cost(verify_in_tok, verify_out_tok, verify_think_tok),
      )

    # Offset APRÈS le recalage et les miniatures (qui doivent lire le proxy, donc
    # rester en secondes-dans-le-fichier) : converti ici en secondes-dans-la-
    # vidéo-source pour le stockage, cohérent avec les mots stockés pareil.
    contents = offset_contents(contents, requested_start)
    words_stored = offset_words(words, requested_start) if words else words

    cost_estimate = await estimate_analysis_cost(
      gemini_input_tokens, gemini_output_tokens, whisper_minutes_for_cost, gemini_thinking_tokens,
    )
    await clipper_store.update_source(source_id, cost_estimate=cost_estimate)
    # Journalisé qu'un appel ait réellement eu lieu — même si `contents` est
    # vide ensuite (brief phase B, tâche 3) : le plafond budgétaire porte sur
    # la DÉPENSE réelle, pas sur les analyses qui ont trouvé quelque chose.
    await clipper_store.db_log_global_cost("gemini_whisper", cost_estimate)

    if not contents:
      if not already_analyzed:
        # Résultat valide, pas un échec (brief point 2) : le coût réel (l'appel
        # a eu lieu) est loggé, mais aucun crédit n'est consommé — ni quota ni
        # bonus, jamais rien n'a été réservé à l'avance (brief quota, point 1).
        await clipper_store.db_record_empty(
          user_id, video_minutes, gemini_input_tokens, gemini_output_tokens, gemini_thinking_tokens, cost_estimate,
        )
      if contents_regenerated:
        # Ce run a vraiment rappelé Gemini/Whisper (ex. /retry force=true) et
        # n'a rien retenu cette fois : les anciens moments ne doivent plus
        # apparaître comme actifs — mais jamais supprimés (clip_settings/
        # rendus existants restent attachés à leur moment d'origine).
        await clipper_store.db_supersede_moments(source_id)
      await clipper_store.update_source(
        source_id, status=clipper_store.ANALYZED,
        message="Aucun moment assez fort trouvé dans cette vidéo.",
      )
      try:
        fsops.delete_path(paths.source_dir(source_id), "analyse sans moment : rien à conserver")
        await clipper_store.update_source(source_id, purged_at=_now_iso(), purged_reason="no_moments")
      except OSError as e:
        print(f"[clipper] source={source_id} nettoyage incomplet, purged_at non posé : {e}")
      return

    if not already_analyzed:
      await clipper_store.db_record_success(
        user_id, source_id, video_minutes, gemini_input_tokens, gemini_output_tokens, gemini_thinking_tokens,
        cost_estimate, len(contents),
      )

    # include_all=True + filtre local : un /retry verify-only doit pouvoir
    # re-vérifier un moment déjà marqué verify_rejected par un run précédent
    # (db_get_moments en vue normale l'exclurait).
    existing_moments = [
      m for m in await clipper_store.db_get_moments(source_id, include_all=True) if not m.get("superseded_at")
    ]
    if existing_moments and not contents_regenerated:
      # Reprise d'une source déjà `analyzed` sans rejouer Gemini/Whisper (ex.
      # /retry ciblé sur thumbnails, ou sur verify, seules) : les contenus
      # n'ont pas changé, on ne les recrée pas — on patche juste la
      # miniature et/ou le statut de vérification si l'un des deux vient
      # d'être (re)généré.
      for moment, content in zip(existing_moments, contents):
        new_thumb = content.get("thumbnail_path")
        if new_thumb and moment.get("thumbnail_path") != new_thumb:
          await clipper_store.db_set_moment_thumbnail(str(moment["id"]), new_thumb)
        if verify_will_run:
          await clipper_store.db_update_moment_verify(
            str(moment["id"]), content.get("verify_status", "unverified"), content.get("verify_what_happens"),
            content.get("verify_corrected_display_title"), content.get("verify_corrected_display_description"),
            content.get("verify_corrected_publish_title"), content.get("verify_corrected_publish_hook"),
            content.get("verify_corrected_publish_description"), content.get("verify_corrected_publish_hashtags"),
            content.get("verify_input_tokens") or 0, content.get("verify_output_tokens") or 0,
            content.get("verify_thinking_tokens") or 0, content.get("verify_model"),
          )
    else:
      # `contents_regenerated` : Gemini/Whisper ont vraiment retourné un
      # nouveau résultat (ex. /retry force=true, brief variabilité). Les
      # anciens moments ne doivent plus être servis comme actifs (bug
      # constaté : un run forcé facturait et persistait un nouvel appel
      # Gemini, mais les moments servis au client restaient ceux du tout
      # premier run) — mais jamais supprimés : clip_settings/rendus déjà
      # créés restent attachés à leur moment d'origine, même remplacé.
      if existing_moments:
        await clipper_store.db_supersede_moments(source_id)
      await clipper_store.db_insert_moments(source_id, contents, gemini_run_id=gemini_run_id)

    source_row = clipper_store.get_source(source_id) or {}
    await clipper_store.update_source(
      source_id, status=clipper_store.ANALYZED, message="Moments prêts.",
      transcript_words=Jsonb(words_stored) if words_stored else None,
      last_accessed_at=_now_iso(),  # départ des 48 h de rétention du proxy et de l'audio
    )
    # Le 360p n'était fait que pour Gemini (et verify) : inutile dès l'analyse
    # terminée. Un /retry qui en aurait besoin le régénère (étape lowres_audio).
    fsops.delete_quietly(lowres, "analyse terminée : 360p Gemini inutile")
    await clipper_store.update_source(source_id, lowres_path=None)
    if not already_analyzed:
      await send_clipper_moments_ready(user_id, source_id, source_row.get("title"), contents, await _project_id_of(source_id))

  except asyncio.CancelledError:
    # Le téléchargement de repli, le proxy et verify continueraient sinon en
    # tâche de fond après l'annulation de toute l'analyse.
    for background in (source_task, proxy_task, verify_task):
      if background is not None and not background.done():
        background.cancel()
    raise
  except Exception as e:
    for background in (source_task, proxy_task, verify_task):
      if background is not None and not background.done():
        background.cancel()
    err = (
      e if isinstance(e, ClipperError) else
      map_download_error(str(e)) if isinstance(e, RuntimeError) else
      ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
    )
    await _handle_failure(source_id, user_id, err, attempt, max_attempts)
  finally:
    # Le fichier source transitoire et les fragments partiels ne survivent
    # jamais à l'exécution (une reprise repart d'un dossier propre).
    fsops.delete_quietly(work_dir, "analyse terminée : dossier temporaire")


async def _tracked_critical_step(source_id: str, step: str, coro) -> None:
  """Les étapes critiques (download/lowres_audio/recalibrate/gemini/whisper)
  font échouer toute l'analyse — on marque l'étape en échec avant de
  propager, pour que `steps` reflète toujours où ça a cassé (brief point 2).

  Si `coro` renvoie une chaîne, elle devient le message de l'étape une fois
  `done` (ex. le codec du téléchargement, brief point 1) — sinon aucun
  message n'est posé."""
  await clipper_store.step_start(source_id, step)
  try:
    result = await coro
    await clipper_store.step_done(source_id, step, message=result if isinstance(result, str) else None)
  except asyncio.CancelledError:
    raise
  except Exception as e:
    # RuntimeError (ffmpeg/yt-dlp) passe par le catalogue de motifs connus
    # (brief phase A, résistance) — ex. "moov atom not found" -> code dédié
    # SOURCE_FILE_CORRUPT plutôt que INTERNAL, qui ne dit rien d'actionnable.
    err = (
      e if isinstance(e, ClipperError) else
      map_download_error(str(e)) if isinstance(e, RuntimeError) else
      ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
    )
    await clipper_store.step_failed(source_id, step, err.code, err.message)
    raise err


async def _make_lowres_and_audio(
  source_id: str, source_task: "asyncio.Task | None", source_video: str, lowres: str, audio: str,
  lowres_native: str | None = None,
) -> None:
  """360p et audio tournent en parallèle, mais chacun poste son propre
  message à sa fin — sans ça, impossible de mesurer leur durée séparément
  sur le flux SSE (les deux sont masqués derrière un seul message englobant).
  Utile aussi pour repérer une contention CPU entre les deux (ou avec le
  proxy 720p, qui tourne en même temps) : si l'un termine très en retard par
  rapport à sa durée seule mesurée en isolation, c'est le signe.

  lowres_native : fichier déjà à 360p, téléchargé nativement en parallèle du
  fichier de repli (brief point 2) — juste copié, aucun réencodage. Sert aussi de source
  pour l'extraction audio (`-vn` ne décode pas la vidéo, son coût ne dépend
  pas de la résolution de la source) : ni l'un ni l'autre n'a alors besoin
  du fichier de repli, donc pas besoin d'attendre `source_task`. Repli sur l'ancien
  réencodage local (depuis `source_video`, donc après avoir joint `source_task` s'il
  tourne encore) si ce natif n'est pas arrivé."""
  async def _lowres():
    if lowres_native and os.path.exists(lowres_native):
      shutil.copy2(lowres_native, lowres)
    else:
      if source_task is not None:
        await source_task
      await ffmpeg.make_lowres_360p(source_id, source_video, lowres)
    await clipper_store.step_progress(source_id, "lowres_audio", "lowres_360p")
    await clipper_store.update_source(source_id, message="360p : terminé.")

  async def _audio():
    audio_source = lowres_native if (lowres_native and os.path.exists(lowres_native)) else None
    if audio_source is None and source_task is not None:
      await source_task
    await ffmpeg.extract_audio_mono(source_id, audio_source or source_video, audio)
    await clipper_store.step_progress(source_id, "lowres_audio", "audio")
    await clipper_store.update_source(source_id, message="Audio : terminé.")

  await asyncio.gather(_lowres(), _audio())
  if lowres_native and os.path.exists(lowres_native):
    shutil.rmtree(os.path.dirname(lowres_native), ignore_errors=True)


# Échecs considérés comme un problème du proxy/Pi résidentiel lui-même
# (brief phase B, tâche 2, 2026-11-18 : "403/429/connexion refusée/timeout
# SOCKS") — distinct de toute autre erreur de téléchargement (vidéo
# corrompue, plage non supportée...) qui ne doit JAMAIS alimenter le
# disjoncteur : une vidéo cassée répétée ouvrirait le circuit à tort et
# pénaliserait tous les autres téléchargements proxyés.
_PI_CONNECTIVITY_ERROR_PATTERN = re.compile(
  r"\b(403|429)\b|connection refused|socks\w*|timed? ?out", re.IGNORECASE,
)


async def _record_pi_download_outcome(apply_proxy: bool, ok: bool, error_message: str | None = None) -> None:
  """Alimente le disjoncteur partagé (brief phase B, tâche 2) — no-op si ce
  téléchargement précis ne passait pas par le proxy résidentiel (rien à voir
  avec le Pi). Un seul mail admin par OUVERTURE, pas par tâche repoussée
  (déduplication déjà assurée par task_queue.circuit_breaker_should_alert)."""
  if not apply_proxy:
    return
  if ok:
    await task_queue.circuit_breaker_record_success(task_queue.RESOURCE_PI_DOWNLOAD)
    return
  if not _PI_CONNECTIVITY_ERROR_PATTERN.search(error_message or ""):
    return
  result = await task_queue.circuit_breaker_record_failure(task_queue.RESOURCE_PI_DOWNLOAD)
  if result["just_opened"] and await task_queue.circuit_breaker_should_alert(
    task_queue.RESOURCE_PI_DOWNLOAD, PI_CIRCUIT_BREAKER_ALERT_DEDUP_SECONDS,
  ):
    await send_pi_circuit_breaker_alert(task_queue.RESOURCE_PI_DOWNLOAD, PI_CIRCUIT_BREAKER_OPEN_SECONDS)


async def _download_one_variant(
  source_id: str, url: str, work_dir: str,
  requested_start: float, requested_end: float, audio_language: str | None,
  apply_proxy: bool, use_whole: bool, source_duration: float | None,
  max_height: int, faststart: bool = False, label: str = "download",
) -> str:
  """Télécharge UNE variante (raw/Gemini/proxy) plafonnée à `max_height` —
  `use_whole`/`source_duration` sont décidés UNE fois en amont (partagés
  entre toutes les variantes d'une même analyse, brief point 2) pour
  qu'elles portent toutes sur exactement la même plage temporelle.

  `work_dir` est vidé avant de commencer (brief phase A, résistance) : un
  worker tué en plein téléchargement/merge peut laisser un fichier au nom
  de sortie final mais tronqué — yt-dlp ne vérifie que sa présence, pas son
  intégrité, et le réutiliserait tel quel sur la tentative suivante. Chaque
  appel à cette fonction correspond déjà à une tentative FRAÎCHE de cette
  variante (jamais appelée deux fois sur le même work_dir dans un même run),
  donc vider sans condition est toujours correct ici.
  `label` : identifie la variante dans les logs yt-dlp (raw/360p/720p),
  partagées sinon sous le même `source_id` sans distinction possible.

  Validation d'intégrité : à la charge de chaque producteur lui-même
  (yt_dlp.download, ffmpeg.cut_copy — voir ffmpeg.ensure_valid_media),
  jamais rajoutée ici en double."""
  shutil.rmtree(work_dir, ignore_errors=True)
  os.makedirs(work_dir, exist_ok=True)

  requested_seconds = requested_end - requested_start
  try:
    if use_whole:
      source_file, _sections_used = await yt_dlp.download(
        source_id, url, work_dir, faststart=faststart,
        apply_proxy=apply_proxy, allow_full_fallback=True, audio_language=audio_language,
        prefer_h264=True, max_height=max_height, label=label,
      )
      covers_whole_file = requested_start <= 0.5 and (source_duration is None or requested_end >= source_duration - 0.5)
      if not covers_whole_file:
        cut_path = os.path.join(work_dir, "cut.mp4")
        await ffmpeg.cut_copy(
          source_id, source_file, _fmt_hhmmss(requested_start), int(requested_seconds) + 2, cut_path,
        )
        os.remove(source_file)
        source_file = cut_path
    else:
      source_file, _sections_used = await yt_dlp.download(
        source_id, url, work_dir,
        start_time=_fmt_hhmmss(requested_start), duration=int(requested_seconds), faststart=faststart,
        apply_proxy=apply_proxy, allow_full_fallback=False, audio_language=audio_language,
        prefer_h264=True, max_height=max_height, label=label,
      )
  except asyncio.CancelledError:
    raise
  except Exception as e:
    await _record_pi_download_outcome(apply_proxy, ok=False, error_message=str(e))
    raise
  await _record_pi_download_outcome(apply_proxy, ok=True)
  return source_file


# Le raw est le plus long téléchargement (donc le plus exposé à une
# expiration de jeton/signature CDN en cours de route, brief qualité
# 2026-11-17 — observé : 401 sur fragments après ~118s, token HLS expiré).
# yt-dlp retente déjà chaque fragment (--fragment-retries) sur la MÊME
# extraction/les MÊMES URLs : ça ne répare pas un jeton déjà mort. Une
# extraction FRAÎCHE (nouvelle résolution d'URL, nouveau jeton) a de vraies
# chances de réussir — d'où une poignée de tentatives complètes ici, avec
# un délai entre elles.
_RAW_DOWNLOAD_MAX_ATTEMPTS = 3
_RAW_DOWNLOAD_RETRY_DELAY_SECONDS = 5.0


async def _download_raw_with_retries(
  source_id: str, url: str, work_dir: str,
  requested_start: float, requested_end: float, audio_language: str | None,
  apply_proxy: bool, use_whole: bool, source_duration: float | None,
) -> str:
  last_exc: Exception | None = None
  for attempt in range(1, _RAW_DOWNLOAD_MAX_ATTEMPTS + 1):
    try:
      return await _download_one_variant(
        source_id, url, work_dir, requested_start, requested_end, audio_language,
        apply_proxy, use_whole, source_duration, max_height=1080, faststart=False, label="raw",
      )
    except yt_dlp.RangeDownloadError:
      # Pas transitoire : la plateforme/le format ne supporte pas la coupe
      # demandée, refaire exactement la même requête ne changera rien.
      raise
    except asyncio.CancelledError:
      raise
    except Exception as e:
      last_exc = e
      if attempt == _RAW_DOWNLOAD_MAX_ATTEMPTS:
        raise
      print(
        f"[clipper] source={source_id} raw 1080p échoué (tentative {attempt}/{_RAW_DOWNLOAD_MAX_ATTEMPTS}), "
        f"nouvelle extraction dans {_RAW_DOWNLOAD_RETRY_DELAY_SECONDS:.0f}s : {e}"
      )
      # Purge les fragments partiels de la tentative précédente — une
      # extraction fraîche part d'un dossier propre, pas d'un .part-FragN
      # laissé par le jeton expiré.
      for f in os.listdir(work_dir):
        try:
          os.remove(os.path.join(work_dir, f))
        except OSError:
          pass
      await asyncio.sleep(_RAW_DOWNLOAD_RETRY_DELAY_SECONDS)
  raise last_exc  # pragma: no cover — la boucle lève toujours avant d'arriver ici


async def _download_range(
  source_id: str, url: str, platform: str,
  requested_start: float, requested_end: float, source_output: str,
  audio_language: str | None = None, work_dir: str | None = None,
) -> str | None:
  """Téléchargement simple (1 seule variante, dérivés réencodés localement
  ensuite) — chemin des plateformes sans variantes natives parallèles
  (TikTok/Instagram...) et de toute reprise ciblée sur `download` seul.

  Le fichier (1080p max) est TRANSITOIRE : `source_output` vit dans le
  dossier temporaire de l'exécution et disparaît avec lui."""
  await clipper_store.update_source(source_id, status=clipper_store.DOWNLOADING,
                                     message="Téléchargement en cours...")

  apply_proxy = platform in YTDLP_PROXY_PLATFORMS
  # Sous-dossier dédié (brief phase A, résistance) : _download_one_variant le
  # vide sans condition à chaque tentative.
  dl_dir = os.path.join(work_dir or os.path.dirname(source_output), "_dl_range")
  requested_seconds = requested_end - requested_start

  # Le bridage YouTube sur les téléchargements par plage n'a été mesuré que
  # sur YouTube (voir download_strategy.py) — on ne prend ce chemin que là,
  # pour ne rien changer au comportement des autres plateformes.
  use_whole = False
  source_duration = None
  if platform == "youtube":
    use_whole, source_duration = await _should_download_whole_video(
      url, apply_proxy, audio_language, requested_seconds,
    )

  try:
    source_file = await _download_one_variant(
      source_id, url, dl_dir, requested_start, requested_end, audio_language,
      apply_proxy, use_whole, source_duration, max_height=1080, faststart=False, label="download",
    )
  except yt_dlp.RangeDownloadError:
    raise ClipperError(
      "RANGE_UNSUPPORTED_PLATFORM",
      "Le téléchargement d'une plage de cette vidéo n'est pas possible pour le moment sur cette plateforme.",
    )
  except RuntimeError as e:
    raise map_download_error(str(e))

  os.makedirs(os.path.dirname(source_output), exist_ok=True)
  shutil.move(source_file, source_output)
  shutil.rmtree(dl_dir, ignore_errors=True)

  # Visible dans `steps.download.message` (admin ET utilisateur).
  codec, height = await ffmpeg.probe_video_stream(source_output)
  return f"Codec vidéo : {codec or '?'} ({height or '?'}p)" if codec else None


async def download_proxy_720p(
  source_id: str, url: str, platform: str, requested_start: float, requested_end: float,
  audio_language: str | None, work_dir: str, proxy_output: str,
) -> None:
  """Reconstruit le proxy 720p d'une source dont les fichiers ont expiré —
  SANS toucher au statut de la source ni rappeler Gemini/Whisper (voir
  services/source_restore.py). YouTube : variante native 720p ; repli (format
  absent, autres plateformes) : téléchargement 1080p max TRANSITOIRE dans
  `work_dir`, dont le proxy est dérivé localement."""
  apply_proxy = platform in YTDLP_PROXY_PLATFORMS
  use_whole, source_duration = False, None
  if platform == "youtube":
    use_whole, source_duration = await _should_download_whole_video(
      url, apply_proxy, audio_language, requested_end - requested_start,
    )
  os.makedirs(os.path.dirname(proxy_output), exist_ok=True)

  if platform == "youtube":
    native_dir = os.path.join(work_dir, "_dl_proxy")
    try:
      native = await _download_one_variant(
        source_id, url, native_dir, requested_start, requested_end, audio_language,
        apply_proxy, use_whole, source_duration, max_height=720, faststart=True, label="720p",
      )
      shutil.move(native, proxy_output)
      return
    except asyncio.CancelledError:
      raise
    except Exception as e:
      print(f"[clipper] source={source_id} 720p natif indisponible pour la restauration, repli transitoire : {e}")

  try:
    source_file = await _download_raw_with_retries(
      source_id, url, os.path.join(work_dir, "_dl_source"), requested_start, requested_end, audio_language,
      apply_proxy, use_whole, source_duration,
    )
  except yt_dlp.RangeDownloadError:
    raise ClipperError(
      "RANGE_UNSUPPORTED_PLATFORM",
      "Le téléchargement d'une plage de cette vidéo n'est pas possible pour le moment sur cette plateforme.",
    )
  except RuntimeError as e:
    raise map_download_error(str(e))
  await ffmpeg.make_proxy_720p(source_id, source_file, proxy_output, threads=CLIPPER_PROXY_FFMPEG_THREADS or None)


async def _start_youtube_variant_downloads(
  source_id: str, work_dir: str, url: str,
  requested_start: float, requested_end: float, source_output: str, audio_language: str | None,
  need_lowres_native: bool = True, need_proxy_native: bool = True,
) -> tuple["asyncio.Task | None", str | None, str | None]:
  """Télécharge nativement les deux variantes utiles, en parallèle : 360p
  pour Gemini et 720p pour le proxy, directement à la bonne résolution
  plutôt que par réencodage local (gain mesuré : ~105s de réencodage 360p
  évités). AUCUN 1080p en cas normal : les rendus retéléchargent leurs
  segments utiles en 1080p.

  Repli si YouTube ne propose pas l'un de ces formats pour cette vidéo
  (ex. vidéo verticale : « height<=720 » n'en retient aucun) : un
  téléchargement 1080p max TRANSITOIRE (`source_output`, dans le dossier
  temporaire) démarre en tâche de fond ; l'appelant en dérive la variante
  manquante, puis tout le dossier est supprimé. Retourne
  (tâche de repli ou None, 360p natif, 720p natif).

  need_lowres_native/need_proxy_native : False si cette variante est déjà
  valide côté appelant — évite de la retélécharger pour la jeter."""
  await clipper_store.update_source(source_id, status=clipper_store.DOWNLOADING, message="Téléchargement en cours...")
  await clipper_store.step_start(source_id, "download")

  apply_proxy = "youtube" in YTDLP_PROXY_PLATFORMS
  requested_seconds = requested_end - requested_start
  use_whole, source_duration = await _should_download_whole_video(url, apply_proxy, audio_language, requested_seconds)

  raw_dir = os.path.join(work_dir, "_dl_raw")
  low_dir = os.path.join(work_dir, "_dl_low")
  proxy_dir = os.path.join(work_dir, "_dl_proxy")
  dirs_needed = []
  if need_lowres_native:
    dirs_needed.append(low_dir)
  if need_proxy_native:
    dirs_needed.append(proxy_dir)
  for d in dirs_needed:
    os.makedirs(d, exist_ok=True)

  async def _best_effort(dir_: str, max_height: int, faststart: bool, label: str) -> str | None:
    try:
      return await _download_one_variant(
        source_id, url, dir_, requested_start, requested_end, audio_language,
        apply_proxy, use_whole, source_duration, max_height=max_height, faststart=faststart, label=label,
      )
    except Exception as e:
      print(f"[clipper] source={source_id} variante {max_height}p indisponible nativement, repli sur réencodage local : {e}")
      shutil.rmtree(dir_, ignore_errors=True)
      return None

  async def _skip(dir_: str) -> None:
    shutil.rmtree(dir_, ignore_errors=True)
    return None

  lowres_native, proxy_native = await asyncio.gather(
    _best_effort(low_dir, 360, False, label="360p") if need_lowres_native else _skip(low_dir),
    _best_effort(proxy_dir, 720, True, label="720p") if need_proxy_native else _skip(proxy_dir),
  )

  needs_fallback = (need_lowres_native and lowres_native is None) or (need_proxy_native and proxy_native is None)
  if not needs_fallback:
    await clipper_store.step_done(source_id, "download", message="Variantes natives 360p/720p.")
    return None, lowres_native, proxy_native

  async def _source_and_place() -> None:
    os.makedirs(raw_dir, exist_ok=True)
    try:
      source_file = await _download_raw_with_retries(
        source_id, url, raw_dir, requested_start, requested_end, audio_language,
        apply_proxy, use_whole, source_duration,
      )
    except asyncio.CancelledError:
      raise
    except Exception as e:
      err = (
        ClipperError(
          "RANGE_UNSUPPORTED_PLATFORM",
          "Le téléchargement d'une plage de cette vidéo n'est pas possible pour le moment sur cette plateforme.",
        ) if isinstance(e, yt_dlp.RangeDownloadError) else
        map_download_error(str(e)) if isinstance(e, RuntimeError) else
        ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
      )
      await clipper_store.step_failed(source_id, "download", err.code, err.message)
      raise err
    os.makedirs(os.path.dirname(source_output), exist_ok=True)
    shutil.move(source_file, source_output)
    shutil.rmtree(raw_dir, ignore_errors=True)

  return asyncio.create_task(_source_and_place()), lowres_native, proxy_native


async def _settle_source_download(source_id: str, source_task: "asyncio.Task | None") -> None:
  """Joint le téléchargement de repli (transitoire) s'il a été lancé.

  NON CRITIQUE ici : les étapes qui en dépendent (360p, proxy) le joignent
  elles-mêmes et font échouer l'analyse ou posent leur propre avertissement ;
  cette jonction ne sert qu'à ne jamais laisser la tâche orpheline et à
  marquer `download` terminé. Une erreur est déjà marquée sur l'étape
  (step_failed) dans _start_youtube_variant_downloads."""
  if source_task is None:
    return
  try:
    await source_task
  except asyncio.CancelledError:
    raise
  except Exception as e:
    message = e.message if isinstance(e, ClipperError) else (str(e) or "Erreur interne inattendue.")
    print(f"[clipper] source={source_id} téléchargement de repli indisponible (non bloquant ici) : {message}")
    return
  await clipper_store.step_done(source_id, "download", message="Téléchargement de repli (transitoire).")


async def _should_download_whole_video(
  url: str, apply_proxy: bool, audio_language: str | None, requested_seconds: float,
) -> tuple[bool, float | None]:
  """Décide, pour YouTube, s'il faut télécharger la vidéo entière (rapide,
  non bridé) et couper localement plutôt que demander juste la plage (bridée
  à ~1.7x). Toute mesure manquante -> on reste sur le chemin existant.

  Retourne (use_whole, durée totale connue ou None)."""
  try:
    info = await yt_dlp.get_source_info(url, apply_proxy=apply_proxy)
  except RuntimeError:
    return False, None

  duration = info.get("duration")
  probe_url = pick_probe_url(info)
  if not duration or not probe_url:
    return False, duration

  bitrate = estimate_format_bitrate_bps(info, audio_language)
  proxy = os.getenv("YTDLP_PROXY", "") if apply_proxy else ""
  throughput = await measure_throughput_bps(probe_url, proxy or None)

  use_whole = should_download_whole(duration, requested_seconds, bitrate, throughput, CLIPPER_MAX_ANALYSIS_SECONDS)
  return use_whole, duration


async def _run_proxy_step(
  source_id: str, source_task: "asyncio.Task | None", source_video: str, proxy: str, proxy_native: str | None = None,
) -> bool:
  """Étape non critique (brief point 3) — une erreur ici ne fait jamais
  échouer l'analyse, juste un avertissement affiché au lieu du proxy.

  Tourne en tâche de fond, jamais attendue par le flux principal (brief,
  point 2 — `analyzed` ne doit jamais dépendre d'elle) : se persiste donc
  elle-même ici plutôt que de compter sur l'appelant pour récupérer son
  résultat après coup.

  proxy_native : fichier 720p déjà téléchargé nativement en parallèle du 360p
  (brief point 2) — juste déplacé, aucun réencodage/remux. Repli sur
  l'ancien réencodage (depuis `source_video`, donc après avoir joint `source_task` s'il
  tourne encore) si ce natif n'est pas arrivé."""
  await clipper_store.step_start(source_id, "proxy_720p")
  try:
    if proxy_native and os.path.exists(proxy_native):
      os.makedirs(os.path.dirname(proxy), exist_ok=True)
      shutil.move(proxy_native, proxy)
      shutil.rmtree(os.path.dirname(proxy_native), ignore_errors=True)
    else:
      if source_task is not None:
        await source_task
      await ffmpeg.make_proxy_720p(source_id, source_video, proxy, threads=CLIPPER_PROXY_FFMPEG_THREADS or None)
    await clipper_store.update_source(source_id, proxy_path=proxy)
    await clipper_store.step_done(source_id, "proxy_720p")
    return True
  except Exception as e:
    err = _classify_non_clipper_error(e)
    await clipper_store.step_failed(source_id, "proxy_720p", err.code, err.message)
    await clipper_store.add_warning(source_id, "Aperçu vidéo (lecture/scrub) indisponible pour cette analyse.")
    print(f"[clipper] source={source_id} proxy 720p non généré (non bloquant) : {e}")
    return False


async def _run_thumbnails_step(source_id: str, video: str, thumb_dir: str, contents: list[dict]) -> list[dict]:
  """Étape non critique (brief point 3) — une erreur ici laisse l'analyse
  `analyzed` avec un avertissement, les contenus restent utilisables sans
  miniature (le front affiche un placeholder)."""
  await clipper_store.step_start(source_id, "thumbnails")
  try:
    os.makedirs(thumb_dir, exist_ok=True)
    thumb_paths = [os.path.join(thumb_dir, f"content_{i}.jpg") for i in range(len(contents))]
    await asyncio.gather(*(
      ffmpeg.extract_frame(source_id, video, content["segments"][0]["start"] + 2, p)
      for content, p in zip(contents, thumb_paths)
    ))
    for content, p in zip(contents, thumb_paths):
      content["thumbnail_path"] = p
    await clipper_store.step_done(source_id, "thumbnails")
  except asyncio.CancelledError:
    raise
  except Exception as e:
    err = _classify_non_clipper_error(e)
    await clipper_store.step_failed(source_id, "thumbnails", err.code, err.message)
    await clipper_store.add_warning(source_id, "Miniatures indisponibles pour cette analyse.")
    print(f"[clipper] source={source_id} miniatures non générées (non bloquant) : {e}")
  return contents


async def _run_verify_step(
  source_id: str, lowres: str, contents: list[dict], audio_language: str | None = None,
) -> tuple[list[dict], int, int, int]:
  """Étape non critique (brief qualité, 2026-11-17) : relit chaque contenu
  contre un clip de ses VRAIS segments (extraits de la 360p, +marge) avec un
  modèle léger, en parallèle — attrape un texte associé au mauvais timecode
  (constaté : "Son Avenges His Mom" placé sur le cercle de feu). Un contenu
  dont la vérification échoue reste `unverified`, jamais bloquant.

  Retourne (contents mutés avec verify_*, tokens entrée/sortie/réflexion
  CUMULÉS sur cette étape — pour affichage seulement, jamais mélangés à
  cost_estimate)."""
  if not contents:
    await clipper_store.step_skipped(source_id, "verify", "Aucun contenu à vérifier.")
    return contents, 0, 0, 0

  output_language = language_label(audio_language) if audio_language else None
  site_language = language_label(SITE_LANGUAGE)
  # Brief phase B, tâche 4, 2026-11-18 : réglage admin si réglé (même
  # resolution que celle faite par gemini_verify.verify_content lui-même
  # pour l'appel réel — juste la valeur affichée/persistée ici).
  effective_verify_model = await admin_settings.get_effective("gemini_verify_model", GEMINI_VERIFY_MODEL)

  await clipper_store.step_start(source_id, "verify")
  work_dir = tempfile.mkdtemp(prefix="clipper_verify_")
  try:
    results = await asyncio.gather(*(
      _verify_one_content(source_id, lowres, work_dir, i, content, site_language, output_language)
      for i, content in enumerate(contents)
    ))
    total_in = total_out = total_think = 0
    for content, (status, what_happens, corrected, in_tok, out_tok, think_tok) in zip(contents, results):
      content["verify_status"] = status
      content["verify_what_happens"] = what_happens
      content["verify_corrected_display_title"] = corrected.get("display_title")
      content["verify_corrected_display_description"] = corrected.get("display_description")
      content["verify_corrected_publish_title"] = corrected.get("publish_title")
      content["verify_corrected_publish_hook"] = corrected.get("publish_hook")
      content["verify_corrected_publish_description"] = corrected.get("publish_description")
      content["verify_corrected_publish_hashtags"] = corrected.get("publish_hashtags")
      content["verify_input_tokens"] = in_tok
      content["verify_output_tokens"] = out_tok
      content["verify_thinking_tokens"] = think_tok
      content["verify_model"] = effective_verify_model
      total_in += in_tok
      total_out += out_tok
      total_think += think_tok
    await clipper_store.step_done(source_id, "verify")
    return contents, total_in, total_out, total_think
  except asyncio.CancelledError:
    raise
  except Exception as e:
    err = _classify_non_clipper_error(e)
    await clipper_store.step_failed(source_id, "verify", err.code, err.message)
    await clipper_store.add_warning(source_id, "Vérification visuelle indisponible pour cette analyse.")
    print(f"[clipper] source={source_id} vérification non effectuée (non bloquant) : {e}")
    return contents, 0, 0, 0
  finally:
    shutil.rmtree(work_dir, ignore_errors=True)


async def _verify_one_content(
  source_id: str, lowres: str, work_dir: str, idx: int, content: dict,
  site_language: str | None, output_language: str | None,
) -> tuple[str, str | None, dict, int, int, int]:
  """(verify_status, what_happens, {display_title, display_description,
  publish_title, publish_hook, publish_description, publish_hashtags}
  corrigés, tokens entrée/sortie/réflexion) — n'échoue jamais : une erreur
  ici (réseau, quota...) laisse ce contenu `unverified` sans faire planter
  les autres (asyncio.gather de _run_verify_step)."""
  try:
    clip_paths = []
    for j, seg in enumerate(content["segments"]):
      clip_path = os.path.join(work_dir, f"content_{idx}_seg_{j}.mp4")
      await ffmpeg.extract_verify_clip(
        source_id, lowres, seg["start"], seg["end"], VERIFY_CLIP_MARGIN_SECONDS, clip_path,
      )
      clip_paths.append(clip_path)

    segments_visual = [(seg.get("start_visual") or "", seg.get("end_visual") or "") for seg in content["segments"]]
    result = await gemini_verify.verify_content(
      clip_paths, segments_visual,
      content["display_title"], content.get("display_description"),
      content["publish_title"], content.get("publish_hook"), content.get("publish_description"),
      content.get("publish_hashtags"),
      site_language=site_language, output_language=output_language,
    )
  except asyncio.CancelledError:
    raise
  except Exception as e:
    print(f"[clipper] source={source_id} verify du contenu {idx} indisponible (non bloquant) : {e}")
    return "unverified", None, {}, 0, 0, 0

  # Règle simplifiée (brief qualité, suite, 2026-11-17 — deux runs réels ont
  # montré verify RENOMMER plutôt que rejeter, une fois une scène banale,
  # une fois un repérage temporel décalé de 8 min) : match=false ou
  # worth_a_clip=false -> TOUJOURS rejeté, jamais de renommage/correction.
  # verified_corrected ne sert plus qu'à une retouche MINEURE d'un détail
  # quand match=true (le contenu est le bon, juste imprécis sur un point).
  if not result["match"] or not result.get("worth_a_clip", True):
    status, corrected = "verify_rejected", {}
  else:
    raw_corrected = {
      "display_title": result.get("corrected_display_title"),
      "display_description": result.get("corrected_display_description"),
      "publish_title": result.get("corrected_publish_title"),
      "publish_hook": result.get("corrected_publish_hook"),
      "publish_description": result.get("corrected_publish_description"),
      "publish_hashtags": result.get("corrected_publish_hashtags"),
    }
    # verified_corrected seulement si au moins un détail a vraiment été
    # retouché — sinon rien à distinguer de "verified", et {} (pas un dict
    # tout-à-None) signale clairement "rien à appliquer" en aval.
    if any(raw_corrected.values()):
      status, corrected = "verified_corrected", raw_corrected
    else:
      status, corrected = "verified", {}

  return (
    status, result.get("what_happens"), corrected,
    result.get("input_tokens", 0), result.get("output_tokens", 0), result.get("thinking_tokens", 0),
  )


async def _detect_and_transcribe(
  source_id: str, lowres: str, audio: str, platform: str,
  channel_name: str | None, video_title: str | None, range_duration: float,
  audio_language: str | None = None, transcribe: bool = True,
  gemini_resume: tuple[list[dict], int, int, int, str | None] | None = None,
  whisper_resume: list[dict] | None = None,
  thinking_level: str | None = None, attempt: int = 1,
  lease: "task_queue.TaskLease | None" = None,
) -> tuple[list[dict], int, int, int, list[dict], str | None]:
  async def _gemini_and_reset():
    if gemini_resume is not None:
      return gemini_resume

    await clipper_store.step_start(source_id, "gemini")
    chunk_results: list[dict] | None = None
    # Brief phase B, tâche 4, 2026-11-18 : réglages admin si réglés, sinon la
    # config env inchangée — résolus UNE fois ici, pour les deux modes
    # (chunked et single), jamais une 2e fois en aval avec un résultat
    # potentiellement différent (même piège que celui déjà corrigé une fois
    # pour effective_thinking_level sur le cache de reprise par tranche,
    # voir le commentaire sur clipper_model/gemini_model plus bas).
    effective_thinking_level = thinking_level or await admin_settings.get_effective(
      "clipper_thinking_level", GEMINI_THINKING_LEVEL,
    )
    effective_model = await admin_settings.get_effective("gemini_model", GEMINI_MODEL)
    try:
      if CLIPPER_ANALYSIS_MODE == "chunked":
        # Un appel Gemini par tranche plutôt qu'un seul sur la vidéo entière
        # (brief qualité, analyse par tranches, 2026-11-17) — voir
        # clipper_chunking.py. raw_text reste None ici : pas UN texte brut
        # unique en mode chunked, un par tranche (voir plus bas, gemini_runs).
        # Persistance PAR TRANCHE dès qu'elle termine, pas en lot à la fin
        # (brief phase A, résistance, suite, 2026-11-18, point 1) : une
        # tranche déjà 'done' (et dont la config correspond exactement —
        # voir clipper_chunking._cached_chunk_is_reusable) n'est pas
        # rejouée ; une tranche interrompue (process tué en plein appel)
        # reste visible admin comme potentiellement facturée.
        effective_chunk_seconds = await admin_settings.get_effective("clipper_chunk_seconds", CLIPPER_CHUNK_SECONDS)
        effective_chunk_overlap = await admin_settings.get_effective(
          "clipper_chunk_overlap_seconds", CLIPPER_CHUNK_OVERLAP_SECONDS,
        )
        effective_concurrency = await admin_settings.get_effective(
          "clipper_chunk_concurrency", CLIPPER_CHUNK_CONCURRENCY,
        )
        already_done_chunks = await clipper_store.db_get_done_gemini_chunks(source_id)

        async def _on_chunk_start(chunk_index: int, chunk_start: float, chunk_end: float) -> str:
          return await clipper_store.db_start_gemini_chunk_run(
            source_id, chunk_index, attempt, chunk_start, chunk_end,
            effective_model, PROMPT_VERSION, effective_thinking_level, audio_language,
          )

        async def _on_chunk_done(run_id, raw_text, contents, in_tok, out_tok, think_tok) -> None:
          # Fencée sur le bail (brief phase A, résistance, suite,
          # 2026-11-18) : si cette tâche a changé de main depuis (ex. un
          # thread resté vivant après l'arrêt propre de SON worker, qui
          # finit son appel Gemini après coup), cette écriture est
          # silencieusement ignorée plutôt que d'écraser ce qu'un autre
          # worker a déjà produit pour cette même tranche. lease=None (hors
          # file, tests) -> pas de fencing, comportement inchangé.
          ok = await clipper_store.db_finish_gemini_chunk_run(
            run_id, raw_text, contents, in_tok, out_tok, think_tok,
            task_id=lease.task_id if lease else None,
            worker_id=lease.worker_id if lease else None,
            lease_token=lease.lease_token if lease else None,
          )
          if lease and not ok:
            print(f"[clipper] source={source_id} run={run_id} : écriture tardive ignorée (bail déjà repris par un autre worker).")

        async def _on_chunk_failed(run_id, error) -> None:
          await clipper_store.db_fail_gemini_chunk_run(
            run_id, error,
            task_id=lease.task_id if lease else None,
            worker_id=lease.worker_id if lease else None,
            lease_token=lease.lease_token if lease else None,
          )

        work_dir = tempfile.mkdtemp(prefix="clipper_chunks_")
        try:
          contents, input_tokens, output_tokens, thinking_tokens, chunk_results = (
            await clipper_chunking.detect_contents_chunked(
              source_id, lowres, work_dir, platform, channel_name, video_title, range_duration,
              # effective_thinking_level (déjà résolu), PAS le thinking_level
              # brut (brief phase A, résistance, suite, 2026-11-18) : bug réel
              # confirmé (source a8a26057) — une tranche 'done' avec
              # thinking_level=None (jamais explicitement surchargé) ne
              # correspondait jamais à la valeur RÉSOLUE ("MEDIUM") stockée
              # par _on_chunk_start, donc rejouée à chaque reprise malgré une
              # config en réalité identique. Ce module forwarde ensuite cette
              # même valeur à gemini_clipper.detect_contents pour les tranches
              # réellement rejouées — résolution déjà faite une fois ici,
              # jamais une 2e fois en aval avec un résultat différent.
              audio_language=audio_language, thinking_level=effective_thinking_level,
              chunk_seconds=effective_chunk_seconds, overlap_seconds=effective_chunk_overlap,
              concurrency=effective_concurrency,
              gemini_model=effective_model, prompt_version=PROMPT_VERSION,
              already_done_chunks=already_done_chunks,
              on_chunk_start=_on_chunk_start, on_chunk_done=_on_chunk_done, on_chunk_failed=_on_chunk_failed,
            )
          )
        finally:
          shutil.rmtree(work_dir, ignore_errors=True)
        raw_text = None
      else:
        contents, input_tokens, output_tokens, thinking_tokens, raw_text = await gemini_clipper.detect_contents(
          lowres, platform, channel_name, video_title, range_duration, audio_language=audio_language,
          thinking_level=effective_thinking_level,
        )
    except asyncio.CancelledError:
      raise
    except Exception as e:
      err = e if isinstance(e, ClipperError) else ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
      await clipper_store.step_failed(source_id, "gemini", err.code, err.message)
      if isinstance(err, ClipperError) and err.is_payment_exhausted:
        await budget.handle_billing_exhausted(err.message)
      raise err

    # Historique (brief variabilité) — gemini_raw_text ci-dessous est écrasé
    # au prochain appel (ex. /retry force=true) : sans cette table, aucune
    # trace des runs précédents ne survit pour comparer leurs réponses
    # brutes. En mode chunked, UNE LIGNE PAR TRANCHE (jamais regroupées,
    # brief point 1), déjà persistée par tranche ci-dessus (_on_chunk_done/
    # failed) — ici on ne fait plus que retrouver les run_id déjà créés
    # pour retaguer chaque contenu fusionné avec celui de SA tranche
    # d'origine (gemini_run_id par CONTENU, pas un seul partagé).
    if chunk_results is not None:
      run_id_by_chunk: dict[int, str] = {r["chunk_index"]: r["run_id"] for r in chunk_results}
      # dedupe_overlapping_contents (dans detect_contents_chunked) renvoie
      # les MÊMES objets dict que ceux de chaque tranche, jamais des copies —
      # l'identité suffit à retrouver, pour un contenu retenu après
      # dédoublonnage, la tranche qui l'a vraiment produit.
      chunk_of_id = {id(item): r["chunk_index"] for r in chunk_results for item in r["contents"]}
      for c in contents:
        chunk_idx = chunk_of_id.get(id(c))
        if chunk_idx is not None:
          c["gemini_run_id"] = run_id_by_chunk[chunk_idx]
      gemini_run_id = None  # pas de run partagé pour tout le lot — voir c["gemini_run_id"] par contenu
    else:
      gemini_run_id = await clipper_store.db_insert_gemini_run(
        source_id, raw_text, contents, input_tokens, output_tokens, thinking_tokens,
        effective_model, PROMPT_VERSION, effective_thinking_level,
      )

    # Persistance immédiate (brief point 1) — avant recalage/miniatures, pour
    # ne jamais perdre un appel déjà facturé si une étape suivante plante.
    await clipper_store.update_source(
      source_id,
      gemini_raw_text=raw_text, gemini_contents_raw=Jsonb(contents),
      gemini_model=effective_model, prompt_version=PROMPT_VERSION,
      gemini_input_tokens=input_tokens, gemini_output_tokens=output_tokens, gemini_thinking_tokens=thinking_tokens,
      gemini_tokens=input_tokens + output_tokens + thinking_tokens, gemini_run_id=gemini_run_id,
    )
    # Un appel Gemini réussi signifie que le solde est de nouveau crédité :
    # on réarme l'alerte admin pour la prochaine panne éventuelle.
    await clipper_store.set_gemini_alert_sent(False)
    await clipper_store.step_done(source_id, "gemini")
    # Message dédié dès que Gemini termine, indépendamment de Whisper (les
    # deux tournent en parallèle) — permet au script de mesurer leurs durées
    # séparément.
    await clipper_store.update_source(source_id, message="Gemini : détection terminée.")
    return contents, input_tokens, output_tokens, thinking_tokens, gemini_run_id

  async def _transcribe_and_notify():
    if not transcribe:
      await clipper_store.step_skipped(source_id, "whisper", "transcribe=false — Gemini seul, recalage par silence.")
      return []
    if whisper_resume is not None:
      return whisper_resume

    await clipper_store.step_start(source_id, "whisper")
    try:
      words = await transcribe_service.transcribe_words(audio, language=to_whisper_language(audio_language))
    except asyncio.CancelledError:
      raise
    except Exception as e:
      err = e if isinstance(e, ClipperError) else ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
      await clipper_store.step_failed(source_id, "whisper", err.code, err.message)
      if err.is_payment_exhausted:
        await budget.handle_billing_exhausted(err.message)
      raise err

    # Persistance immédiate (brief point 1), même logique que Gemini.
    await clipper_store.update_source(
      source_id, transcript_words_raw=Jsonb(words),
      transcribe_model=TRANSCRIBE_MODEL, transcribe_minutes=range_duration / 60,
    )
    await clipper_store.step_done(source_id, "whisper")
    await clipper_store.update_source(source_id, message="Whisper : transcription terminée.")
    return words

  gemini_result, transcribe_result = await asyncio.gather(
    _gemini_and_reset(),
    _transcribe_and_notify(),
    return_exceptions=True,
  )

  if isinstance(gemini_result, BaseException) and not isinstance(gemini_result, asyncio.CancelledError):
    raise gemini_result

  if isinstance(transcribe_result, BaseException) and not isinstance(transcribe_result, asyncio.CancelledError):
    raise transcribe_result

  contents, input_tokens, output_tokens, thinking_tokens, gemini_run_id = gemini_result
  words = transcribe_result
  return contents, input_tokens, output_tokens, thinking_tokens, words, gemini_run_id




async def _handle_failure(source_id: str, user_id: str, err: ClipperError, attempt: int = 1, max_attempts: int = 1) -> None:
  """Email + compteur d'échec UNIQUEMENT si cet échec est DÉFINITIF (brief
  phase A, résistance, 2026-11-18) : dernière tentative épuisée, ou code
  `permanent` (relancer la même requête n'aboutirait pas davantage) — une
  tentative intermédiaire transitoire ne doit jamais spammer l'utilisateur,
  juste rester visible comme un retry en cours."""
  is_final = attempt >= max_attempts or error_kind_for_code(err.code) == "permanent"

  if not is_final:
    print(f"[clipper] source={source_id} échec transitoire (tentative {attempt}/{max_attempts}), "
          f"nouvelle tentative automatique attendue [{err.code}]: {err.message}")
    await clipper_store.update_source(
      source_id, status=clipper_store.ANALYZING,
      message=f"Nouvelle tentative en cours ({attempt}/{max_attempts})...",
      error=err.message, error_code=err.code,
    )
    return

  print(f"[clipper] source={source_id} FAILED [{err.code}]: {err.message}")
  await clipper_store.update_source(source_id, status=clipper_store.FAILED, error=err.message, error_code=err.code)
  await clipper_store.db_record_failure(user_id)

  # Pas de purge immédiate (brief point 5) : les fichiers restent disponibles
  # pour /retry pendant RAW_GRACE_HOURS, le balayage périodique
  # (_raw_purge_loop, main.py) s'en charge une fois le délai écoulé.

  source = clipper_store.get_source(source_id) or {}
  await send_clipper_analysis_failed(user_id, source_id, source.get("title"), err.message, await _project_id_of(source_id))


async def _project_id_of(source_id: str) -> str | None:
  """The project the analysis was launched from (for the emails' deep link), read from the database:
  the source's in-memory copy does not carry it."""
  try:
    row = await clipper_store.db_get_source(source_id)
  except Exception as e:  # an email link is never a reason to make the analysis fail
    print(f"[clipper] source={source_id} projet introuvable pour le lien du mail : {e!r}")
    return None
  return str(row["project_id"]) if row and row.get("project_id") else None


def _now_iso() -> str:
  from datetime import datetime, timezone
  return datetime.now(timezone.utc).isoformat()
