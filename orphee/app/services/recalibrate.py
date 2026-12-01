def recalibrate_moments(contents: list[dict], words: list[dict]) -> list[dict]:
  """Snaps each segment's start and end to the nearest word boundary, so that no word is cut.

  contents[i]["segments"]: [{"start", "end"}]; words: [{"word", "start", "end"}] on the same
  timeline (seconds from the start of the file given to Gemini)."""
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
  # Inside a word: snap to its edge (its start for a start, its end for an end).
  for w in words:
    if w["start"] <= target <= w["end"]:
      return w["end"] if to_end else w["start"]

  # In a silence between two words: tighten rather than keep the silence.
  if to_end:
    candidates = [w["end"] for w in words if w["end"] <= target]
    return candidates[-1] if candidates else target

  candidates = [w["start"] for w in words if w["start"] >= target]
  return candidates[0] if candidates else target


def recalibrate_moments_by_silence(
  contents: list[dict], silences: list[tuple[float, float]], search_window: float,
) -> list[dict]:
  """Used when transcribe=false: each boundary snaps to the nearest ffmpeg silence within a window.
  Outside it, or without any silence, Gemini's boundary is kept."""
  if not silences:
    return contents

  return [
    {
      **content,
      "segments": [
        {
          **seg,
          # A segment start resumes right after a silence (its end); a segment end stops right before one
          # (its start).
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
