def recalibrate_moments(contents: list[dict], words: list[dict]) -> list[dict]:
  """Recale le start/end de chaque segment de chaque contenu sur les bornes de
  mots les plus proches, pour ne jamais couper au milieu d'un mot.

  contents[i]["segments"] : [{ "start", "end" }, ...] (1 à 5 selon le format).
  words : [{ "word", "start", "end" }, ...], sur la même timeline que les
  segments (secondes depuis le début du fichier fourni à Gemini).
  """
  if not words:
    return contents

  sorted_words = sorted(words, key=lambda w: w["start"])

  return [
    {
      **content,
      "segments": [
        {
          **seg,
          "start": _snap(sorted_words, seg["start"], to_end=False),
          "end":   _snap(sorted_words, seg["end"],   to_end=True),
        }
        for seg in content["segments"]
      ],
    }
    for content in contents
  ]


def _snap(words: list[dict], target: float, to_end: bool) -> float:
  # Le point tombe dans un mot : on se cale sur sa bordure (début si on ajuste
  # un start, fin si on ajuste un end), jamais au milieu.
  for w in words:
    if w["start"] <= target <= w["end"]:
      return w["end"] if to_end else w["start"]

  # Le point tombe dans un silence entre deux mots : on resserre plutôt que
  # d'inclure du silence (start -> mot suivant, end -> mot précédent).
  if to_end:
    candidates = [w["end"] for w in words if w["end"] <= target]
    return candidates[-1] if candidates else target

  candidates = [w["start"] for w in words if w["start"] >= target]
  return candidates[0] if candidates else target


def recalibrate_moments_by_silence(
  contents: list[dict], silences: list[tuple[float, float]], search_window: float,
) -> list[dict]:
  """Repli utilisé quand transcribe=false (brief point 7) : pas de mots pour
  un calage précis, on cale chaque borne sur le silence ffmpeg le plus proche
  dans une fenêtre de recherche autour de la borne brute de Gemini. Hors
  fenêtre ou si aucun silence détecté : la borne brute de Gemini est gardée
  telle quelle plutôt que de risquer un mauvais calage.
  """
  if not silences:
    return contents

  return [
    {
      **content,
      "segments": [
        {
          **seg,
          # Début de segment : on veut reprendre juste après un silence (fin
          # du silence = début du son). Fin de segment : juste avant un
          # silence (début du silence = fin du son).
          "start": _snap_to_silence(silences, seg["start"], search_window, want_silence_end=True),
          "end":   _snap_to_silence(silences, seg["end"], search_window, want_silence_end=False),
        }
        for seg in content["segments"]
      ],
    }
    for content in contents
  ]


def _snap_to_silence(
  silences: list[tuple[float, float]], target: float, window: float, want_silence_end: bool,
) -> float:
  best, best_dist = None, window
  for s_start, s_end in silences:
    candidate = s_end if want_silence_end else s_start
    dist = abs(candidate - target)
    if dist <= best_dist:
      best, best_dist = candidate, dist
  return best if best is not None else target
