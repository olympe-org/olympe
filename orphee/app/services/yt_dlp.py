import asyncio
import json
import os
import re
import time
import urllib.parse

from ..job_store import register_process, unregister_process, update_job, DOWNLOADING
from . import ffmpeg
from .languages import language_label

_FORMAT = (
  "best[protocol*=m3u8][height<=720]"
  "/bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]"
  "/bestvideo[height<=720]+bestaudio"
  "/best[height<=720][ext=mp4]"
  "/best[height<=720]"
)


def _build_format(audio_language: str | None) -> str:
  """Format par défaut, sauf si une langue audio précise est demandée.

  Le HLS combiné ("best[protocol*=m3u8]...") ne permet pas de choisir une
  piste audio alternative — vérifié sur une vraie vidéo multi-doublage, les
  pistes de langue n'apparaissent que parmi les formats DASH séparés
  (bestvideo+bestaudio). Pour une langue précise, on saute donc directement
  cette étape, avec la même chaîne de repli que le format par défaut.
  """
  if not audio_language:
    return _FORMAT
  return (
    f"bestvideo[height<=720]+bestaudio[language={audio_language}]"
    "/bestvideo[height<=720]+bestaudio"
    "/best[height<=720][ext=mp4]"
    "/best[height<=720]"
  )


def _build_clipper_format(audio_language: str | None, max_height: int = 1080) -> str:
  """Format du clipper : la résolution prime sur le codec (la qualité du
  rendu 1080x1920 passe avant la vitesse de décodage), avec H.264 préféré à
  résolution égale — implémenté via --format-sort (_CLIPPER_FORMAT_SORT) et
  non par un filtre [vcodec=...] en cascade : un filtre figerait le choix
  AVANT le codec et retiendrait par exemple un H.264 480p plutôt qu'un AV1
  1080p, l'inverse de ce qui est demandé.

  max_height : plafond de résolution — 1080 pour le raw ; aussi réutilisé à
  360/720 pour télécharger directement les variantes Gemini/proxy en natif
  plutôt que de les réencoder localement depuis le raw (brief point 2).
  """
  if audio_language:
    return (
      f"bestvideo[height<={max_height}]+bestaudio[language={audio_language}]"
      f"/bestvideo[height<={max_height}]+bestaudio"
      f"/best[height<={max_height}][ext=mp4]"
      f"/best[height<={max_height}]"
    )
  return (
    f"bestvideo[height<={max_height}]+bestaudio"
    f"/best[protocol*=m3u8][height<={max_height}]"
    f"/bestvideo[height<={max_height}][ext=mp4]+bestaudio[ext=m4a]"
    f"/best[height<={max_height}][ext=mp4]"
    f"/best[height<={max_height}]"
  )


# "res" répété explicitement en tête (comportement par défaut de yt-dlp) pour
# qu'il prime sur "codec" ajouté juste après : un -S personnalisé s'insère
# avant les champs par défaut, donc sans le répéter ici, "codec" primerait
# sur "res" et inverserait la priorité demandée. Vérifié sur une vraie vidéo
# (q6fgVVmdpgY) que l'ordre de préférence par défaut de yt-dlp choisit l'AV1
# avant le H.264 à résolution égale (format 398 avant 136, tous deux 720p).
#
# proto: ajouté après un incident réel (brief qualité, 2026-11-17) — le raw
# 1080p d'une vidéo est tombé sur un format HLS (m3u8) qui a échoué en
# cours de téléchargement (401 sur les fragments après ~118s, jeton/signature
# expiré en route). L'ordre de préférence PAR DÉFAUT de yt-dlp pour `proto`
# est https/http > m3u8(_native) > http_dash_segments : il préfère donc le
# HLS au DASH à résolution/codec égaux, l'inverse de ce qu'on veut pour un
# téléchargement long (le DASH/progressif n'a pas ce risque de jeton qui
# expire fragment par fragment en cours de route). Vérifié contre la doc
# yt-dlp (format-sort "proto") le 2026-11-17.
_CLIPPER_FORMAT_SORT = "res,codec:avc1:vp9:av01,proto:http_dash_segments,https,m3u8_native,m3u8"


def _parse_seconds(time_str: str) -> float:
  parts = [float(p) for p in time_str.strip().split(":")]
  if len(parts) == 3:
    return parts[0] * 3600 + parts[1] * 60 + parts[2]
  if len(parts) == 2:
    return parts[0] * 60 + parts[1]
  return parts[0]


def _fmt_time(seconds: float) -> str:
  h = int(seconds // 3600)
  m = int((seconds % 3600) // 60)
  s = seconds % 60
  return f"{h:02d}:{m:02d}:{s:06.3f}"


# En-dessous de ce délai entre deux lignes de progression consécutives
# (ex. "[download]  12.3% of ..."), on les tait (brief phase A, résistance) —
# --newline en écrit une par fragment, illisible en pratique dès que
# --concurrent-fragments > 1. Les lignes qui ne sont PAS de la progression
# (avertissements, erreurs, "Destination:"...) sont toujours affichées.
_PROGRESS_LOG_THROTTLE_SECONDS = 5.0


async def _run_ytdlp(cmd: list[str], job_id: str, label: str | None = None) -> tuple[int, bytes]:
  """Lance yt-dlp et logge chaque ligne avec le temps écoulé, pour repérer les phases lentes.

  limit généreux (défaut asyncio : 64 KiB) : sans --newline (voir base_cmd),
  yt-dlp écrit sa barre de progression avec de simples \\r sans jamais de \\n
  tant qu'un fragment télécharge — `async for raw_line in process.stdout`
  (readline) traite alors tout ce flux comme UNE seule ligne, qui peut
  dépasser la limite par défaut sur un gros fichier (ex. 1080p entière) et
  lever LimitOverrunError ("Separator is not found..."). --newline couvre déjà
  le cas normal ; cette marge reste en garde-fou pour toute autre sortie
  non terminée (ex. téléchargeur externe ffmpeg sur une plage).

  `label` (brief phase A, résistance) : identifie la variante (raw/360p/
  720p) dans le préfixe — plusieurs téléchargements tournent en parallèle
  sous le MÊME job_id (brief point 2), sans lui on ne peut pas distinguer
  leurs lignes dans les logs.
  """
  tag = f"[yt-dlp][{job_id}]" + (f"[{label}]" if label else "")
  process = await asyncio.create_subprocess_exec(
    *cmd,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.STDOUT,
    limit=8 * 1024 * 1024,
  )
  register_process(job_id, process)

  start = time.monotonic()
  last_progress_print = -_PROGRESS_LOG_THROTTLE_SECONDS
  lines = []
  async for raw_line in process.stdout:
    line = raw_line.decode(errors="replace").rstrip()
    lines.append(line)
    elapsed = time.monotonic() - start
    if line.startswith("[download]") and "%" in line:
      if elapsed - last_progress_print < _PROGRESS_LOG_THROTTLE_SECONDS:
        continue
      last_progress_print = elapsed
    print(f"{tag}[{elapsed:6.2f}s] {line}")

  returncode = await process.wait()
  unregister_process(job_id, process)
  print(f"{tag} terminé en {time.monotonic() - start:.2f}s (code={returncode})")
  return returncode, "\n".join(lines).encode()


class RangeDownloadError(RuntimeError):
  """Le téléchargement par plage (--download-sections) a échoué.

  Distinct d'un RuntimeError générique pour que les appelants qui refusent le
  fallback vers la vidéo entière (allow_full_fallback=False) puissent le
  reconnaître et le traduire en erreur dédiée plutôt qu'en échec générique.
  """


async def download(job_id: str, url: str, output_dir: str,
                   start_time: str | None = None,
                   duration: int | None = None,
                   faststart: bool = False,
                   apply_proxy: bool = True,
                   allow_full_fallback: bool = True,
                   audio_language: str | None = None,
                   prefer_h264: bool = False,
                   max_height: int = 1080,
                   label: str | None = None,
                   audio_only: bool = False) -> tuple[str, bool]:
  """Télécharge une vidéo via yt-dlp (YouTube, Instagram, TikTok, Vimeo...).

  audio_only : ne télécharge que la piste audio (mp3), typiquement pour une
  plage courte — transcription d'un extrait dont les fichiers locaux ont
  expiré (orphee/docs/storage.md). Ignore max_height/prefer_h264.

  faststart : si True, demande à yt-dlp/ffmpeg de placer l'index du fichier
  (moov atom) au début dès l'assemblage, pour un streaming progressif
  immédiat — sans ça, le fichier doit être remuxé après coup pour avoir le
  même effet. Désactivé par défaut : n'affecte aucun appelant existant,
  à activer explicitement par les fonctionnalités qui en ont besoin.

  apply_proxy : si False, ignore YTDLP_PROXY/FFMPEG_HTTP_PROXY même si ces
  variables sont définies dans l'environnement — utilisé par le clipper pour
  les plateformes qui n'ont pas besoin du proxy résidentiel (ex. Twitch), et
  en dev local pour désactiver le proxy sans toucher à la config de prod.

  allow_full_fallback : si False, une plage qui échoue lève RangeDownloadError
  au lieu de retenter sans bornes — le clipper ne doit jamais télécharger une
  VOD entière en silence pour compenser l'échec d'une coupe.

  audio_language : code de langue (ex. "fr") à préférer pour la piste audio —
  résolu par l'appelant contre list_audio_tracks() AVANT l'appel, ce paramètre
  ne fait que construire le sélecteur de format. None = comportement par
  défaut de yt-dlp, inchangé pour tous les appelants existants.

  prefer_h264 : préfère un flux vidéo H.264 à l'AV1/VP9 (repli automatique
  si aucun n'est disponible à la résolution demandée) — utilisé par le
  clipper, dont tout le reste du pipeline (360p, audio, proxy) décode le
  brut plusieurs fois ; inchangé (False) pour les autres appelants.

  max_height : plafond de résolution (ignoré si prefer_h264=False) — 1080
  par défaut pour le raw, 360/720 pour demander directement à yt-dlp les
  variantes Gemini/proxy déjà à la bonne résolution (brief point 2).

  label : identifie la variante (raw/360p/720p) dans les logs — voir
  _run_ytdlp (brief phase A, résistance).
  """
  update_job(job_id, status=DOWNLOADING, message="Téléchargement en cours...")

  output_template = os.path.join(output_dir, "%(title)s.%(ext)s")

  if audio_only:
    format_selector = (f"bestaudio[language={audio_language}]/bestaudio/best" if audio_language else "bestaudio/best")
  else:
    format_selector = _build_clipper_format(audio_language, max_height) if prefer_h264 else _build_format(audio_language)
  base_cmd = [
    "yt-dlp",
    "-v",
    "--no-playlist",
    # Sans ça, la progression s'écrit en \r sans jamais de \n tant qu'un
    # fragment télécharge : _run_ytdlp lit ligne à ligne (readline), qui
    # traiterait tout ce flux comme une seule ligne pouvant dépasser la
    # limite du buffer sur un gros fichier (ex. 1080p entière) — vu en
    # pratique (LimitOverrunError) dès qu'on est passé au plafond 1080p.
    "--newline",
    "--format", format_selector,
    "--merge-output-format", "mp4",
    # 10 : défaut yt-dlp lui-même (le 5 précédent était une régression locale
    # sous le défaut, pas un choix délibéré). --retry-sleep : un 401/403 sur
    # fragment répété (jeton expiré en cours de route, brief qualité
    # 2026-11-17) n'est quasi jamais résolu en retentant instantanément le
    # même fragment — un petit backoff croissant laisse une chance à un
    # jeton renouvelé côté CDN avant d'abandonner (le vrai filet de sécurité
    # reste la nouvelle extraction complète côté appelant, voir
    # clipper_pipeline._download_raw_with_retries).
    "--retries", "10",
    "--fragment-retries", "10",
    "--retry-sleep", "fragment:exp=1:10",
    "--concurrent-fragments", "4",
    "--force-ipv4",
    "--output", output_template,
  ]
  if audio_only:
    base_cmd += ["--extract-audio", "--audio-format", "mp3", "--audio-quality", "5"]
  elif prefer_h264:
    base_cmd += ["--format-sort", _CLIPPER_FORMAT_SORT]

  proxy = os.getenv("YTDLP_PROXY", "") if apply_proxy else ""
  if proxy:
    base_cmd += ["--proxy", proxy]

  ffmpeg_proxy = os.getenv("FFMPEG_HTTP_PROXY", "") if apply_proxy else ""
  if ffmpeg_proxy:
    # ffmpeg (utilisé en downloader externe pour les coupes --download-sections
    # sur des formats non-HLS) ne sait pas parler SOCKS5 : on le fait passer par
    # privoxy, qui relaie vers le même proxy résidentiel.
    base_cmd += ["--downloader-args", f"ffmpeg_i:-http_proxy {ffmpeg_proxy}"]

  if faststart:
    # Deux chemins possibles selon le format choisi : le downloader externe
    # ffmpeg (coupes --download-sections sur du non-HLS) et le merger natif
    # de yt-dlp (téléchargement complet, ou HLS). On couvre les deux plutôt
    # que de deviner lequel s'applique pour cette vidéo.
    base_cmd += ["--downloader-args", "ffmpeg_o:-movflags +faststart"]
    base_cmd += ["--postprocessor-args", "Merger+ffmpeg_o:-movflags +faststart"]

  sections_args = []
  if start_time is not None and duration is not None:
    start_s = _parse_seconds(start_time)
    end_s = start_s + duration + 2
    sections_args = ["--download-sections", f"*{_fmt_time(start_s)}-{_fmt_time(end_s)}"]

  def _clear_dir():
    for f in os.listdir(output_dir):
      os.remove(os.path.join(output_dir, f))

  sections_used = False
  returncode, output = await _run_ytdlp(base_cmd + sections_args + [url], job_id, label=label)

  if returncode == 0 and sections_args:
    sections_used = True
  elif returncode != 0 and sections_args:
    if not allow_full_fallback:
      error = output.decode().strip().splitlines()[-1] if output else "Erreur inconnue"
      raise RangeDownloadError(f"Téléchargement par plage impossible : {error}")
    print("[yt-dlp] --download-sections a échoué, retry sans sections")
    _clear_dir()
    returncode, output = await _run_ytdlp(base_cmd + [url], job_id, label=label)

  if returncode != 0:
    error = output.decode().strip().splitlines()[-1] if output else "Erreur inconnue"
    raise RuntimeError(f"yt-dlp a échoué : {error}")

  extension = ".mp3" if audio_only else ".mp4"
  files = [f for f in os.listdir(output_dir) if f.endswith(extension)]
  if not files:
    raise RuntimeError(f"yt-dlp n'a produit aucun fichier {extension[1:]}.")

  result_path = os.path.join(output_dir, files[0])
  # Brief phase A, résistance, 2026-11-18 : yt-dlp ne vérifie que la
  # présence du fichier de sortie, jamais son intégrité — un merge interrompu
  # (ex. docker kill) peut laisser un fichier au nom final mais tronqué, que
  # yt-dlp (et tout appelant) traiterait comme un téléchargement réussi.
  await ffmpeg.ensure_valid_media(result_path)
  return result_path, sections_used


async def get_video_info(url: str) -> dict:
  """Récupère les métadonnées d'une vidéo (titre, durée, miniature) sans la télécharger."""
  cmd = ["yt-dlp", "--dump-json", "--no-warnings", "--no-playlist", "--skip-download"]

  proxy = os.getenv("YTDLP_PROXY", "")
  if proxy:
    cmd += ["--proxy", proxy]

  cmd.append(url)

  process = await asyncio.create_subprocess_exec(
    *cmd,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
  )
  stdout, stderr = await process.communicate()

  if process.returncode != 0:
    error = stderr.decode().strip().splitlines()[-1] if stderr else "Erreur inconnue"
    raise RuntimeError(f"yt-dlp a échoué à lire les infos de la vidéo : {error}")

  lines = stdout.decode().strip().splitlines()
  if not lines:
    raise RuntimeError("yt-dlp n'a renvoyé aucune information pour cette vidéo.")

  info = json.loads(lines[0])
  thumbnail = info.get("thumbnail")
  if not thumbnail and info.get("thumbnails"):
    thumbnail = info["thumbnails"][-1].get("url")

  return {
    "title": info.get("title"),
    "duration": info.get("duration"),
    "thumbnail": thumbnail,
    "channel": info.get("channel") or info.get("uploader"),
    "webpage_url": info.get("webpage_url"),
  }


async def get_source_info(url: str, apply_proxy: bool = True) -> dict:
  """Métadonnées étendues pour le clipper (chaîne, live, URL canonique).

  Distinct de get_video_info (utilisé par /jobs/preview et /jobs/download)
  pour ne pas changer la forme de sa réponse — le clipper a besoin de champs
  en plus (uploader, is_live, webpage_url) pour le crédit et le refus des lives.
  """
  cmd = ["yt-dlp", "--dump-json", "--no-warnings", "--no-playlist", "--skip-download"]

  proxy = os.getenv("YTDLP_PROXY", "") if apply_proxy else ""
  if proxy:
    cmd += ["--proxy", proxy]

  cmd.append(url)

  process = await asyncio.create_subprocess_exec(
    *cmd,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
  )
  stdout, stderr = await process.communicate()

  if process.returncode != 0:
    error = stderr.decode().strip().splitlines()[-1] if stderr else "Erreur inconnue"
    raise RuntimeError(f"yt-dlp a échoué à lire les infos de la vidéo : {error}")

  lines = stdout.decode().strip().splitlines()
  if not lines:
    raise RuntimeError("yt-dlp n'a renvoyé aucune information pour cette vidéo.")

  info = json.loads(lines[0])
  thumbnail = info.get("thumbnail")
  if not thumbnail and info.get("thumbnails"):
    thumbnail = info["thumbnails"][-1].get("url")

  return {
    "title":           info.get("title"),
    "duration":         info.get("duration"),
    "thumbnail":        thumbnail,
    "is_live":          bool(info.get("is_live") or info.get("live_status") == "is_live"),
    "webpage_url":      info.get("webpage_url") or url,
    "channel_id":       info.get("channel_id") or info.get("uploader_id"),
    "channel_name":     info.get("channel") or info.get("uploader"),
    "extractor":        info.get("extractor_key") or info.get("extractor"),
    "audio_tracks":     list_audio_tracks(info),
    "formats":          info.get("formats") or [],
  }


def _track_signal(fmt: dict) -> bool | None:
  """True = ce format signale 'originale', False = 'doublée', None = aucun signal.

  Trois signaux combinés (aucun n'est fiable seul, vérifié sur une vraie
  vidéo YouTube multi-doublage) : le tag `acont` dans l'URL du flux (présent
  mais url-encodé : "acont%3Doriginal%3Alang%3Den"), puis format_note.
  language_preference est traité séparément (comparaison inter-pistes), pas ici.
  """
  decoded_url = urllib.parse.unquote(fmt.get("url") or "")
  if re.search(r"acont=original", decoded_url):
    return True
  if re.search(r"acont=dubbed", decoded_url):
    return False

  note = (fmt.get("format_note") or "").lower()
  if "original" in note:
    return True
  if "dubbed" in note:
    return False

  return None


def list_audio_tracks(info: dict) -> list[dict]:
  """Pistes audio disponibles pour une vidéo, à partir des formats bruts de
  yt-dlp (--dump-json, champ `formats`). Pas de nouvel appel réseau.

  Retourne [{ "code", "label", "is_original" }, ...]. Une vidéo sans
  métadonnée de doublage (l'immense majorité, hors YouTube multi-langue)
  renvoie une seule piste avec is_original=True.
  """
  audio_formats = [
    f for f in (info.get("formats") or [])
    if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")
  ]
  if not audio_formats:
    return [{"code": None, "label": language_label(None), "is_original": True}]

  by_lang: dict[str | None, dict] = {}
  for f in audio_formats:
    code = f.get("language")
    group = by_lang.setdefault(code, {"code": code, "signal": None, "language_preference": None})
    signal = _track_signal(f)
    if signal is not None and group["signal"] is None:
      group["signal"] = signal
    pref = f.get("language_preference")
    if pref is not None and (group["language_preference"] is None or pref > group["language_preference"]):
      group["language_preference"] = pref

  if len(by_lang) == 1:
    (only,) = by_lang.values()
    return [{"code": only["code"], "label": language_label(only["code"]), "is_original": True}]

  if any(g["signal"] is not None for g in by_lang.values()):
    return [
      {"code": g["code"], "label": language_label(g["code"]), "is_original": bool(g["signal"])}
      for g in by_lang.values()
    ]

  # Dernier recours, aucune vidéo réelle testée n'est tombée dans ce cas :
  # la préférence de langue la plus haute du lot est traitée comme originale.
  prefs = [g["language_preference"] for g in by_lang.values() if g["language_preference"] is not None]
  best_pref = max(prefs) if prefs else None
  return [
    {"code": g["code"], "label": language_label(g["code"]),
     "is_original": best_pref is not None and g["language_preference"] == best_pref}
    for g in by_lang.values()
  ]


def _fmt_view_count(count) -> str | None:
  if not isinstance(count, (int, float)) or count <= 0:
    return None
  if count >= 1_000_000_000:
    return f"{count / 1_000_000_000:.1f}B views"
  if count >= 1_000_000:
    return f"{count / 1_000_000:.1f}M views"
  if count >= 1_000:
    return f"{count / 1_000:.1f}K views"
  return f"{int(count)} views"


async def search(query: str, limit: int = 10) -> list[dict]:
  """Cherche des vidéos YouTube via yt-dlp (pas de téléchargement)."""
  cmd = [
    "yt-dlp",
    f"ytsearch{limit}:{query}",
    "--flat-playlist",
    "--dump-json",
    "--no-warnings",
  ]

  proxy = os.getenv("YTDLP_PROXY", "")
  if proxy:
    cmd += ["--proxy", proxy]

  process = await asyncio.create_subprocess_exec(
    *cmd,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
  )
  stdout, stderr = await process.communicate()

  if process.returncode != 0:
    error = stderr.decode().strip().splitlines()[-1] if stderr else "Erreur inconnue"
    raise RuntimeError(f"yt-dlp search a échoué : {error}")

  results = []
  for line in stdout.decode().strip().splitlines():
    if not line:
      continue
    entry = json.loads(line)
    # Format aligné sur Invidious : le front n'a qu'un seul schéma à gérer,
    # que la recherche vienne de ce backend ou d'une instance Invidious.
    item = {
      "type": "video",
      "videoId": entry.get("id"),
      "title": entry.get("title"),
      "author": entry.get("channel") or entry.get("uploader"),
      "lengthSeconds": entry.get("duration"),
    }
    view_count_text = _fmt_view_count(entry.get("view_count"))
    if view_count_text:
      item["viewCountText"] = view_count_text
    results.append(item)

  return results
