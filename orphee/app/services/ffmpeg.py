import asyncio
import time

from ..job_store import register_process, unregister_process, update_job
from .clipper_errors import ClipperError

# ── Primitives ────────────────────────────────────────────────────────────────

async def _run(job_id: str, *args: str, label: str = "ffmpeg") -> None:
  """Lance une commande ffmpeg et lève une erreur si elle échoue."""
  start = time.monotonic()
  process = await asyncio.create_subprocess_exec(
    "ffmpeg", "-y", *args,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
  )
  register_process(job_id, process)
  _, stderr = await process.communicate()
  unregister_process(job_id, process)
  print(f"[ffmpeg][{job_id}] {label} terminé en {time.monotonic() - start:.2f}s (code={process.returncode})")

  if process.returncode != 0:
    lines = stderr.decode().strip().splitlines() if stderr else []
    error = "\n".join(lines[-5:]) if lines else "Erreur ffmpeg inconnue"
    raise RuntimeError(f"ffmpeg a échoué : {error}")


async def cut_copy(job_id: str, source: str, start_time: str, duration: int, output_path: str) -> str:
  """Découpe rapide d'un fichier déjà en local — copie de flux, pas de
  ré-encodage. Utilisé quand on a téléchargé la vidéo entière (chemin rapide,
  non bridé) pour n'en garder que la plage demandée, sans repasser par le
  réseau ni par un encodage coûteux (déjà fait plus loin pour le proxy/lowres)."""
  update_job(job_id, message="Découpe de la plage demandée...")
  await _run(
    job_id,
    "-ss", start_time,
    "-i", source,
    "-t", str(duration),
    "-c", "copy",
    "-avoid_negative_ts", "make_zero",
    output_path,
    label="clipper_cut_copy",
  )
  await ensure_valid_media(output_path)
  return output_path


async def probe_video_stream(source: str) -> tuple[str | None, int | None]:
  """(codec, hauteur) du premier flux vidéo — pour décider remux vs ré-encodage."""
  process = await asyncio.create_subprocess_exec(
    "ffprobe", "-v", "error", "-select_streams", "v:0",
    "-show_entries", "stream=codec_name,height", "-of", "csv=p=0",
    source,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
  )
  stdout, _ = await process.communicate()
  if process.returncode != 0:
    return None, None
  parts = stdout.decode().strip().split(",")
  if len(parts) != 2:
    return None, None
  codec, height = parts
  try:
    return codec, int(height)
  except ValueError:
    return codec, None


async def ensure_valid_media(source: str) -> None:
  """Lève ClipperError(SOURCE_FILE_CORRUPT) si `source` n'est pas un fichier
  vidéo/audio lisible et complet (brief phase A, résistance, 2026-11-18 —
  un fichier tronqué laissé par une tentative tuée en plein milieu, ex.
  docker kill pendant un merge/encodage, peut rester présent sous le nom de
  sortie final : rien en amont ne vérifie son intégrité, seulement sa
  présence). ffprobe échoue proprement sur un fichier sans moov atom ou
  tronqué — appelée par CHAQUE fonction de ce module qui produit un fichier
  vidéo/audio destiné à être réutilisé plus tard (download, cut, lowres,
  proxy, extraction audio, tranches) ; voir aussi clipper_pipeline._done_and_valid
  pour la revalidation d'un fichier déjà marqué "done" avant réutilisation
  sur une reprise.

  Code dédié (pas INTERNAL) : une corruption de fichier n'a rien à voir avec
  un bug — la supervision doit pouvoir la distinguer sans lire les logs."""
  process = await asyncio.create_subprocess_exec(
    "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1",
    source,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
  )
  stdout, stderr = await process.communicate()
  if process.returncode != 0:
    error = stderr.decode(errors="replace").strip().splitlines()
    raise ClipperError(
      "SOURCE_FILE_CORRUPT",
      f"Fichier vidéo/audio invalide ou incomplet ({source}) : {error[-1] if error else 'ffprobe a échoué'}",
    )
  try:
    duration = float(stdout.decode().strip())
  except ValueError:
    raise ClipperError("SOURCE_FILE_CORRUPT", f"Fichier vidéo/audio invalide ou incomplet ({source}) : durée illisible.")
  if duration <= 0:
    raise ClipperError("SOURCE_FILE_CORRUPT", f"Fichier vidéo/audio invalide ou incomplet ({source}) : durée nulle.")


async def find_keyframe_at_or_before(source: str, target: float, search_window: float = 30.0) -> float:
  """Position du dernier keyframe vidéo <= `target`, en lisant les
  métadonnées de paquets de `source` sur une fenêtre avant `target` (lecture
  de paquets, pas de décodage — rapide même sur un fichier long).

  brief qualité, analyse par tranches (2026-11-17) : `-ss X -i source -c
  copy` cale TOUJOURS sur le keyframe <= X, jamais après — pour la 360p
  téléchargée nativement chez YouTube, cet intervalle n'est pas sous notre
  contrôle (contrairement à notre propre réencodage, voir
  _GEMINI_LOWRES_KEYFRAME_INTERVAL_FRAMES) et peut dériver de plusieurs
  secondes. Prédire cette position AVANT de découper (plutôt que d'inspecter
  le fichier découpé après coup) permet de demander directement CETTE
  position exacte à ffmpeg, qui tombe alors dessus sans incertitude
  supplémentaire — et le fichier découpé peut donc garder des PTS à 0
  (-avoid_negative_ts make_zero, voir extract_chunk) sans perdre
  l'information de décalage réel, puisqu'elle est déjà connue d'avance ici.

  Repli sur `target` si la sonde échoue ou ne trouve rien (découpe alors non
  corrigée, jamais pire qu'avant ce correctif)."""
  if target <= 0:
    return 0.0

  window_start = max(0.0, target - search_window)
  # +0.5s : si `target` tombe pile sur un keyframe, -read_intervals peut
  # l'exclure par un arrondi de bord de fenêtre — constaté en test réel (GOP
  # 5s, target=10.0 ratait le keyframe à 10.0 et retombait sur celui à 5.0).
  # Sans conséquence sur le résultat : le filtre `t <= target` ci-dessous
  # ignore de toute façon tout paquet lu au-delà de `target`.
  read_duration = (target - window_start) + 0.5
  process = await asyncio.create_subprocess_exec(
    "ffprobe", "-v", "error", "-select_streams", "v:0",
    "-read_intervals", f"{window_start:.3f}%+{read_duration:.3f}",
    "-show_entries", "packet=pts_time,flags",
    "-of", "csv=p=0",
    source,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
  )
  stdout, _ = await process.communicate()
  if process.returncode != 0:
    return target

  best: float | None = None
  for line in stdout.decode(errors="ignore").splitlines():
    parts = line.split(",")
    if len(parts) != 2:
      continue
    pts_time_str, flags = parts
    if "K" not in flags:
      continue
    try:
      t = float(pts_time_str)
    except ValueError:
      continue
    if t <= target and (best is None or t > best):
      best = t

  return best if best is not None else target


async def make_proxy_720p(job_id: str, source: str, output_path: str, threads: int | None = None) -> str:
  """Proxy 720p +faststart : lecture/seek côté front pendant la sélection des
  moments. Pas assez défini pour recadrer la cam — le rendu final part
  toujours du raw, jamais de ce proxy.

  Lancé en parallèle du reste du pipeline (ne bloque jamais l'analyse) : si la
  source est déjà en H.264 à ≤720p, simple remux (copie de flux, quasi
  instantané) plutôt qu'un ré-encodage inutile. Sinon ré-encodage — preset
  "veryfast" si la source est H.264 (décodage bon marché, se permet un
  meilleur preset), "ultrafast" si elle demande un décodage logiciel coûteux
  (AV1/VP9, cf. diagnostic de contention CPU) pour ne pas en rajouter.

  threads : limite le nombre de threads ffmpeg du ré-encodage (ignoré pour
  le remux, qui ne fait que copier) — le proxy tourne en parallèle de
  Gemini/Whisper, pas question qu'il affame le reste du conteneur.
  """
  update_job(job_id, message="Génération du proxy de lecture...")

  codec, height = await probe_video_stream(source)
  if codec == "h264" and height is not None and height <= 720:
    await _run(job_id, "-i", source, "-c", "copy", "-movflags", "+faststart",
               output_path, label="clipper_proxy_720p_remux")
    await ensure_valid_media(output_path)
    return output_path

  preset = "veryfast" if codec == "h264" else "ultrafast"
  thread_args = ["-threads", str(threads)] if threads else []
  await _run(
    job_id,
    "-i", source,
    "-vf", "scale=-2:720",
    "-c:v", "libx264", "-preset", preset, "-crf", "23", *thread_args,
    "-c:a", "aac", "-b:a", "128k",
    "-movflags", "+faststart",
    output_path,
    label="clipper_proxy_720p",
  )
  await ensure_valid_media(output_path)
  return output_path


# fps pour la version envoyée à Gemini : un contenu réagit à l'action/au son,
# pas besoin de fluidité — 2 im/s réduit fortement le temps d'encodage et la
# taille (donc les tokens) sans perdre l'essentiel pour la détection.
_GEMINI_LOWRES_FPS = 2


# Intervalle de keyframe (en images, à _GEMINI_LOWRES_FPS) pour la 360p —
# ~2s à 2 im/s. Sans ça, le GOP par défaut de x264 (très long à 2 im/s)
# ferait dériver une découpe par copie de flux (extract_chunk, brief qualité
# analyse par tranches) de potentiellement plus d'une minute par rapport à
# la borne demandée : -ss avant -i cale sur le keyframe précédent, jamais
# après. Les tranches comptant sur un chevauchement de quelques minutes pour
# rattraper un moment à cheval, cette dérive doit rester largement inférieure.
_GEMINI_LOWRES_KEYFRAME_INTERVAL_FRAMES = 4


async def make_lowres_360p(job_id: str, source: str, output_path: str) -> str:
  """Version 360p basse résolution + basse fréquence envoyée à Gemini — moins
  de tokens, et beaucoup plus rapide à produire (ultrafast, peu d'images)."""
  update_job(job_id, message="Génération de la version basse résolution...")
  await _run(
    job_id,
    "-i", source,
    "-vf", f"fps={_GEMINI_LOWRES_FPS},scale=-2:360",
    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
    "-g", str(_GEMINI_LOWRES_KEYFRAME_INTERVAL_FRAMES),
    "-c:a", "aac", "-b:a", "64k",
    output_path,
    label="clipper_lowres_360p",
  )
  await ensure_valid_media(output_path)
  return output_path


async def extract_chunk(job_id: str, source: str, start: float, end: float, output_path: str) -> str:
  """Découpe une tranche depuis la 360p par copie de flux (brief qualité,
  analyse par tranches) — pas de réencodage : la 360p a déjà un keyframe
  tous les ~2s (voir make_lowres_360p), la dérive de -ss sur une copie de
  flux reste donc minime devant le chevauchement entre tranches voisines."""
  await _run(
    job_id,
    "-ss", f"{start:.2f}",
    "-i", source,
    "-t", f"{end - start:.2f}",
    "-c", "copy",
    "-avoid_negative_ts", "make_zero",
    output_path,
    label="clipper_chunk_extract",
  )
  await ensure_valid_media(output_path)
  return output_path


async def extract_audio_mono(job_id: str, source: str, output_path: str) -> str:
  """Audio mono 32kbps pour la transcription — format attendu par services/transcribe.py."""
  update_job(job_id, message="Extraction de l'audio...")
  await _run(
    job_id,
    "-i", source,
    "-vn", "-ac", "1", "-b:a", "32k",
    output_path,
    label="clipper_audio_extract",
  )
  await ensure_valid_media(output_path)
  return output_path


async def extract_audio_segment_mono(job_id: str, source: str, start: float, end: float, output_path: str) -> str:
  """Audio mono 32kbps d'UNE PLAGE d'un fichier déjà sur disque (brief phase
  C, tâche 5, 2026-11-18) — même format que extract_audio_mono (attendu par
  services/transcribe.py), mais sur [start, end] seulement : jamais besoin
  de retélécharger/réextraire tout le fichier pour transcrire un seul
  extrait sélectionné par l'utilisateur."""
  update_job(job_id, message="Extraction de l'audio de l'extrait...")
  await _run(
    job_id,
    "-ss", f"{start:.2f}",
    "-i", source,
    "-t", f"{end - start:.2f}",
    "-vn", "-ac", "1", "-b:a", "32k",
    "-avoid_negative_ts", "make_zero",
    output_path,
    label="clipper_extract_audio",
  )
  await ensure_valid_media(output_path)
  return output_path


async def detect_silences(job_id: str, audio_path: str, noise_db: str, min_duration: float) -> list[tuple[float, float]]:
  """Détecte les silences d'un fichier audio via le filtre silencedetect —
  utilisé pour le recalage des bornes quand transcribe=false (pas de mots,
  brief point 7). Retourne [(start, end), ...] en secondes."""
  process = await asyncio.create_subprocess_exec(
    "ffmpeg", "-i", audio_path,
    "-af", f"silencedetect=noise={noise_db}:d={min_duration}",
    "-f", "null", "-",
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
  )
  register_process(job_id, process)
  _, stderr = await process.communicate()
  unregister_process(job_id, process)

  silences: list[tuple[float, float]] = []
  start: float | None = None
  for line in stderr.decode(errors="ignore").splitlines():
    if "silence_start" in line:
      try:
        start = float(line.rsplit("silence_start:", 1)[1].strip())
      except (ValueError, IndexError):
        start = None
    elif "silence_end" in line and start is not None:
      try:
        end = float(line.rsplit("silence_end:", 1)[1].split("|")[0].strip())
        silences.append((start, end))
      except (ValueError, IndexError):
        pass
      start = None
  return silences


async def extract_verify_clip(
  job_id: str, source: str, start: float, end: float, margin: float, output_path: str,
) -> str:
  """Extrait un segment (+marge avant/après) depuis la 360p pour l'étape
  verify (brief qualité) — un modèle léger regarde ce clip pour confirmer que
  le texte proposé correspond bien à ce qui s'y passe. Réencodage ultrafast,
  même esprit que make_lowres_360p : la source est déjà basse résolution, pas
  besoin de précision de montage ici, juste quelque chose de regardable."""
  clip_start = max(0.0, start - margin)
  duration = (end - start) + 2 * margin
  await _run(
    job_id,
    "-ss", f"{clip_start:.2f}",
    "-i", source,
    "-t", f"{duration:.2f}",
    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
    "-c:a", "aac", "-b:a", "64k",
    output_path,
    label="clipper_verify_clip",
  )
  await ensure_valid_media(output_path)
  return output_path


async def extract_frame(job_id: str, source: str, at_seconds: float, output_path: str) -> str:
  """Miniature d'un moment, prise à `at_seconds`."""
  await _run(
    job_id,
    "-ss", str(at_seconds),
    "-i", source,
    "-frames:v", "1",
    output_path,
    label="clipper_thumbnail",
  )
  return output_path


async def remux_faststart(job_id: str, source: str, output_path: str) -> str:
  """Remux rapide (copie de flux, pas de ré-encodage) pour activer le streaming
  progressif — déplace l'index du fichier (moov atom) au début."""
  update_job(job_id, message="Finalisation...")
  await _run(
    job_id,
    "-i", source,
    "-c", "copy",
    "-movflags", "+faststart",
    output_path,
    label="remux_faststart",
  )
  return output_path


# ── Extraction d'un clip pour le montage ──────────────────────────────────────

# Normalisation audio par clip et cadence fixe (réglages historiques).
CLIP_LOUDNORM = "loudnorm=linear=true:I=-14"
CLIP_CRF = "14"


async def extract_clip(job_id: str, source: str, start: float, duration: float, fps: int, output_path: str) -> str:
  """Découpe [start, start+duration] de `source` en un clip prêt pour le
  montage : cadence constante `fps`, audio normalisé (loudnorm), PTS à 0."""
  await _run(
    job_id,
    "-ss", f"{start:.3f}",
    "-i", source,
    "-t", f"{duration:.3f}",
    "-c:v", "libx264", "-preset", "veryfast", "-crf", CLIP_CRF,
    "-r", str(fps), "-fps_mode", "cfr",
    "-af", CLIP_LOUDNORM,
    "-c:a", "aac",
    "-avoid_negative_ts", "make_zero",
    output_path,
    label="extract_clip",
  )
  await ensure_valid_media(output_path)
  return output_path
