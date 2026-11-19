from ..config import CLIPPER_MAX_ANALYSIS_SECONDS
from .clipper_errors import ClipperError


def resolve_analysis_range(
  duration: float | None, start: float | None, end: float | None,
) -> tuple[float, float]:
  """Valide et résout la plage à analyser.

  - start/end doivent être fournis ensemble, ou aucun des deux (ValueError).
  - Sans plage : la vidéo entière est analysée si elle fait ≤
    CLIPPER_MAX_ANALYSIS_SECONDS (ou si sa durée est inconnue — on laisse
    passer, c'est à l'appelant de décider s'il fait confiance à `duration`),
    sinon RANGE_REQUIRED.
  - Avec plage : end doit être après start, dans la vidéo, et ne pas dépasser
    CLIPPER_MAX_ANALYSIS_SECONDS, sinon VIDEO_TOO_LONG.
  """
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
  """Résout la langue audio à télécharger contre la liste vue au probe.

  Retourne (code_utilisé, fallback). code_utilisé=None signifie "laisser
  yt-dlp choisir son défaut" (pas de filtre de langue au téléchargement) —
  le cas normal pour la quasi-totalité des vidéos, qui n'ont qu'une piste.
  fallback=True seulement si une langue précise a été demandée mais n'existe
  pas parmi les pistes connues : on retombe sur l'originale et on le signale.
  """
  original = next((t for t in tracks if t.get("is_original")), tracks[0] if tracks else None)
  original_code = original["code"] if original else None

  if not requested:
    return original_code, False

  if any(t.get("code") == requested for t in tracks):
    return requested, False

  return original_code, True
