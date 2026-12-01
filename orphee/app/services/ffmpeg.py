import asyncio
import json
import time

from ..job_store import register_process, unregister_process, update_job
from .clipper_errors import ClipperError

# ── Primitives ────────────────────────────────────────────────────────────────

async def _run(job_id: str, *args: str, label: str = "ffmpeg") -> None:
  """Runs an ffmpeg command and raises if it fails."""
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
  """Fast cut of a local file by stream copy (no re-encoding), used when the whole video was downloaded."""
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


async def probe_duration(source: str) -> float | None:
  process = await asyncio.create_subprocess_exec(
    "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1",
    source, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
  )
  stdout, _ = await process.communicate()
  try:
    return float(stdout.decode().strip()) if process.returncode == 0 else None
  except ValueError:
    return None


async def cut_passage(job_id: str, source: str, start: float, duration: float, output_path: str,
                      audio_only: bool, reencode: bool) -> str:
  """Exactly [start, start + duration] of a local file. `reencode`: needed to start between two key
  frames (cutting a whole video); without it the streams are copied, which is enough to shorten the
  END of a file that already starts at the right place."""
  if not reencode:
    codec = ["-c", "copy"]
  elif audio_only:
    codec = ["-vn", "-c:a", "libmp3lame", "-q:a", "0"]
  else:
    codec = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k"]
  seek = ["-ss", f"{start:.3f}"] if start > 0 else []
  await _run(job_id, *seek, "-i", source, "-t", f"{duration:.3f}", *codec,
             *([] if audio_only else ["-movflags", "+faststart"]), output_path, label="cut_passage")
  await ensure_valid_media(output_path)
  return output_path


async def probe_video_stream(source: str) -> tuple[str | None, int | None]:
  """(codec, height) of the first video stream, to choose between remuxing and re-encoding."""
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


async def probe_dimensions(source: str) -> tuple[int | None, int | None]:
  """(width, height) of the first video stream AS IT IS DISPLAYED: a video marked as turned by a
  quarter (a phone's, often) has them swapped. (None, None) without a video stream or unreadable."""
  process = await asyncio.create_subprocess_exec(
    "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
    "stream=width,height:stream_tags=rotate:stream_side_data=rotation", "-of", "json", source,
    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
  )
  stdout, _ = await process.communicate()
  if process.returncode != 0:
    return None, None
  try:
    stream = json.loads(stdout)["streams"][0]
    width, height = int(stream["width"]), int(stream["height"])
  except (ValueError, KeyError, IndexError, TypeError):
    return None, None
  if width <= 0 or height <= 0:
    return None, None
  turned = [d["rotation"] for d in stream.get("side_data_list") or [] if "rotation" in d]
  rotation = turned[0] if turned else (stream.get("tags") or {}).get("rotate", 0)     # older files: a tag
  try:
    quarter = round(float(rotation) / 90) % 2 == 1
  except (TypeError, ValueError):
    quarter = False
  return (height, width) if quarter else (width, height)


async def ensure_valid_media(source: str) -> None:
  """Raises ClipperError(SOURCE_FILE_CORRUPT) unless `source` is a complete, readable media file.
  A killed merge or encode can leave a truncated file under the final name, so every function here
  that produces a reusable file calls this. A dedicated code tells corruption apart from a bug."""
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
  """Time of the last video keyframe at or before `target`, read from packet metadata (no decoding).

  A stream copy with `-ss X -c copy` always starts on the keyframe at or before X, which can be
  seconds away on files we did not encode. Knowing that position BEFORE cutting lets us ask for it
  exactly, so the cut file can start at PTS 0 without losing the real offset.

  Falls back to `target` if the probe finds nothing."""
  if target <= 0:
    return 0.0

  window_start = max(0.0, target - search_window)
  # +0.5 s: a keyframe exactly on `target` could be excluded by rounding at the window edge. Packets
  # after `target` are ignored by the filter below anyway.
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
  """720p +faststart proxy for playback and seeking in the front. Too small to reframe: renders never
  use it.

  If the source is already H.264 at 720p or less it is only remuxed. Otherwise it is re-encoded:
  "veryfast" for an H.264 source (cheap to decode), "ultrafast" for AV1 or VP9.

  threads: ffmpeg thread limit for re-encoding, as the proxy runs next to Gemini and Whisper."""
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


# Frame rate of the copy sent to Gemini: detection does not need motion, and 2 fps is much faster
# to encode and costs fewer tokens.
_GEMINI_LOWRES_FPS = 2


# Keyframe interval of the 360p copy, about 2 s. With x264's default (very long at 2 fps) a
# stream-copy cut (extract_chunk) could start minutes early; the drift must stay far below the
# overlap between slices.
_GEMINI_LOWRES_KEYFRAME_INTERVAL_FRAMES = 4


async def make_lowres_360p(job_id: str, source: str, output_path: str) -> str:
  """Low resolution, low frame rate 360p copy sent to Gemini: fewer tokens and fast to produce."""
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
  """Cuts a slice of the 360p copy by stream copy; its 2 s keyframes keep the drift negligible."""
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
  """Mono 32 kbps audio for transcription, the format services/transcribe.py expects."""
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
  """Like extract_audio_mono, for one range of a local file, so that a single extract can be
  transcribed without extracting the whole audio again."""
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
  """Silences of an audio file (silencedetect filter), used to snap boundaries when transcribe=false.
  Returns [(start, end), ...] in seconds."""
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
  """A segment plus margins cut from the 360p copy for the verify step: it only needs to be watchable."""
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
  """Thumbnail of a moment, taken at `at_seconds`."""
  await _run(
    job_id,
    "-ss", str(at_seconds),
    "-i", source,
    "-frames:v", "1",
    output_path,
    label="clipper_thumbnail",
  )
  return output_path


# ── Clip extraction for montage ───────────────────────────────────────────────

# Audio normalisation per clip and a fixed frame rate.
CLIP_LOUDNORM = "loudnorm=linear=true:I=-14"
CLIP_CRF = "14"


async def extract_clip(job_id: str, source: str, start: float, duration: float, fps: int, output_path: str) -> str:
  """Cuts [start, start+duration] of `source` into a montage-ready clip: constant `fps`, normalised
  audio (loudnorm), PTS starting at 0."""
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
