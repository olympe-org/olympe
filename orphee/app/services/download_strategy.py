import asyncio

# Bridage YouTube mesuré en conditions réelles (deux vidéos différentes,
# conversation du 2026-11-16) : ~1.7x temps réel pour un téléchargement par
# plage (ffmpeg comme downloader). Stable car imposé côté serveur YouTube,
# pas dépendant de notre connexion — contrairement à la vitesse "native".
SECTION_THROTTLE_MULTIPLIER = 1.7

# Marge fixe pour le téléchargement intégral : récupération des métadonnées,
# fusion vidéo+audio, découpe locale. Faible et stable, mesuré ~5-10s en
# pratique sur une vidéo de plusieurs centaines de Mo.
WHOLE_DOWNLOAD_OVERHEAD_SECONDS = 8.0

_PROBE_RANGE_BYTES = 2 * 1024 * 1024  # 2 Mo, assez pour une mesure fiable sans gaspiller
_PROBE_TIMEOUT_SECONDS = 8


def _is_byte_rangeable(f: dict) -> bool:
  """Vrai flux http(s) direct, pas un manifeste HLS/DASH (m3u8_native,
  http_dash_segments...) — ceux-ci annoncent un tbr/abr mais leur `url` pointe
  vers un texte de playlist, pas des octets vidéo : testé en conversation,
  ça faussait complètement l'estimation et la mesure de débit."""
  return f.get("protocol") == "https"


def estimate_format_bitrate_bps(info: dict, audio_language: str | None) -> float | None:
  """Estime le débit (octets/seconde) du couple vidéo+audio probable, à partir
  des métadonnées yt-dlp déjà récupérées (champ `formats`). Approximatif par
  nature (on n'essaie pas de reproduire exactement la sélection de yt-dlp) —
  suffisant pour la décision de stratégie, pas pour choisir le format réel.
  """
  formats = info.get("formats") or []

  video_candidates = [
    f for f in formats
    if f.get("vcodec") not in (None, "none") and f.get("acodec") in (None, "none")
    and (f.get("height") or 0) <= 720 and f.get("tbr") and _is_byte_rangeable(f)
  ]
  audio_candidates = [
    f for f in formats
    if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none") and f.get("abr")
    and _is_byte_rangeable(f)
  ]
  if audio_language:
    lang_matches = [f for f in audio_candidates if f.get("language") == audio_language]
    if lang_matches:
      audio_candidates = lang_matches

  if not video_candidates or not audio_candidates:
    return None

  video_kbps = max(f["tbr"] for f in video_candidates)
  audio_kbps = max(f["abr"] for f in audio_candidates)
  return (video_kbps + audio_kbps) * 1000 / 8


def pick_probe_url(info: dict) -> str | None:
  """URL d'un format vidéo représentatif (≤720p), pour mesurer le débit réel
  avant de décider — la vidéo est le flux le plus lourd, donc le plus
  représentatif du goulot d'étranglement réseau."""
  formats = info.get("formats") or []
  video_candidates = [
    f for f in formats
    if f.get("vcodec") not in (None, "none") and f.get("acodec") in (None, "none")
    and (f.get("height") or 0) <= 720 and f.get("tbr") and f.get("url") and _is_byte_rangeable(f)
  ]
  if not video_candidates:
    return None
  return max(video_candidates, key=lambda f: f["tbr"])["url"]


def should_download_whole(
  duration: float,
  requested_seconds: float,
  estimated_bitrate_bps: float | None,
  measured_throughput_bps: float | None,
  max_analysis_seconds: float,
) -> bool:
  """Décide s'il faut télécharger la vidéo entière (puis couper localement)
  plutôt que demander juste la plage (bridée côté YouTube).

  Jamais au-delà de max_analysis_seconds, quoi qu'indique le calcul — garde-
  fou disque/bande passante, indépendant de la vitesse mesurée.
  """
  if duration is None or duration > max_analysis_seconds:
    return False
  if not estimated_bitrate_bps or not measured_throughput_bps:
    return False  # mesure indisponible : on ne devine pas, on reste sur le chemin existant

  time_whole = (estimated_bitrate_bps * duration) / measured_throughput_bps + WHOLE_DOWNLOAD_OVERHEAD_SECONDS
  time_section = requested_seconds / SECTION_THROTTLE_MULTIPLIER
  return time_whole < time_section


async def measure_throughput_bps(url: str, proxy: str | None) -> float | None:
  """Mesure le débit réel (octets/seconde) sur ce chemin réseau précis (même
  proxy que le vrai téléchargement), via un petit échantillon de 2 Mo. None
  si la mesure échoue — l'appelant doit alors rester sur le chemin existant,
  jamais deviner une valeur par défaut.
  """
  cmd = [
    "curl", "-s", "-o", "/dev/null", "-w", "%{speed_download}",
    "--max-time", str(_PROBE_TIMEOUT_SECONDS),
    "-r", f"0-{_PROBE_RANGE_BYTES - 1}",
  ]
  if proxy:
    cmd += ["--proxy", proxy]
  cmd.append(url)

  try:
    process = await asyncio.create_subprocess_exec(
      *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await asyncio.wait_for(process.communicate(), timeout=_PROBE_TIMEOUT_SECONDS + 2)
  except (asyncio.TimeoutError, OSError):
    return None

  try:
    speed = float(stdout.decode().strip())
  except ValueError:
    return None
  return speed if speed > 0 else None
