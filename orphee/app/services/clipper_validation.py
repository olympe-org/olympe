from ..config import CLIPPER_MAX_ANALYSIS_SECONDS
from .clipper_errors import ClipperError


def resolve_analysis_range(
  duration: float | None, start: float | None, end: float | None,
) -> tuple[float, float]:
  """Validates and resolves the range to analyse.

  - start and end come together or not at all (ValueError).
  - Without a range, the whole video is analysed if it fits in CLIPPER_MAX_ANALYSIS_SECONDS or its
    duration is unknown (the caller decides whether to trust it), else RANGE_REQUIRED.
  - With a range, end must follow start, stay inside the video and not exceed the maximum, else
    VIDEO_TOO_LONG."""
  if (start is None) != (end is None):
    raise ValueError("start et end doivent être fournis ensemble, ou aucun des deux.")

  if start is None:
    if not duration or duration > CLIPPER_MAX_ANALYSIS_SECONDS:
      raise ClipperError(
        "RANGE_REQUIRED",
        f"Cette vidéo dépasse {CLIPPER_MAX_ANALYSIS_SECONDS // 60} minutes (ou sa durée est inconnue) : "
        "indique une plage de début et de fin.",
      )
    return 0.0, float(duration)

  if end <= start:
    raise ValueError("end doit être après start.")
  if duration is not None and end > duration:
    raise ValueError("end dépasse la durée de la vidéo source.")
  if (end - start) > CLIPPER_MAX_ANALYSIS_SECONDS:
    raise ClipperError(
      "VIDEO_TOO_LONG",
      f"La plage demandée dépasse {CLIPPER_MAX_ANALYSIS_SECONDS // 60} minutes.",
    )

  return float(start), float(end)


def resolve_audio_language(requested: str | None, tracks: list[dict]) -> tuple[str | None, bool]:
  """Resolves the audio language to download against the tracks seen by the probe.

  Returns (code, fallback). None lets yt-dlp choose (the usual case: a single track). fallback is
  True only if a requested language does not exist, in which case the original is used."""
  original = next((t for t in tracks if t.get("is_original")), tracks[0] if tracks else None)
  original_code = original["code"] if original else None

  if not requested:
    return original_code, False

  if any(t.get("code") == requested for t in tracks):
    return requested, False

  return original_code, True
