import html
import json
import re

from .prompts.clipper_moments import (
  COMPILATION_MAX_SEGMENTS, COMPILATION_MIN_SEGMENTS, COMPILATION_SEGMENT_MIN_SECONDS,
  FORMATS, LABEL_TO_CATEGORY, MIN_SCORE, MONETIZABLE_MIN_SECONDS, SHORT_MAX_SECONDS,
  SHORT_MIN_SCORE, SHORT_MIN_SECONDS, SOLO_COMPILATION_MAX_SECONDS, SOLO_COMPILATION_MIN_SECONDS,
)

# &XX (two hex digits, optional semicolon) is NOT a valid HTML entity, yet models emit it
# ("c&e9l&e9brer"): &e9 is the Latin-1 code of é. Applied AFTER html.unescape(), so that the start of
# a valid named entity is never mistaken for this broken form.
_BARE_HEX_ENTITY_RE = re.compile(r"&([0-9a-fA-F]{2});?")


def clean_model_text(text: str | None) -> str | None:
  """Decodes HTML entities in model output (detection and verify), which can contain broken ones.
  Idempotent on clean text, so it is applied to every text both models return."""
  if not text:
    return text
  text = html.unescape(text)
  return _BARE_HEX_ENTITY_RE.sub(lambda m: chr(int(m.group(1), 16)), text)


def normalize_hashtag(tag: str) -> str:
  """Ensures a leading "#" and lower case, whatever the model returned. Used for the proposed hashtags
  and for verify's corrections."""
  tag = clean_model_text(str(tag).strip()).lower()
  return tag if tag.startswith("#") else f"#{tag}"


def normalize_hashtags(tags: list | None) -> list[str]:
  """Normalises then deduplicates hashtags, keeping the order of first appearance."""
  seen: list[str] = []
  for tag in tags or []:
    normalized = normalize_hashtag(tag)
    if normalized not in seen:
      seen.append(normalized)
  return seen


def _publish_body(text: str) -> str:
  """Bounds the publication description (GENERATED_BODY_MAX), leaving room for hashtags and credits."""
  from ..publication import GENERATED_BODY_MAX, fit_text   # late import: publication.py depends on this module
  return fit_text(text, GENERATED_BODY_MAX)


def _max_hashtags() -> int:
  from ..publication import MAX_HASHTAGS
  return MAX_HASHTAGS


def parse_contents_response(raw_text: str, range_duration: float) -> list[dict] | None:
  """Parses and validates Gemini's answer (`{"contents": [...]}`).

  None: structurally invalid JSON, which makes the caller retry (gemini_clipper._generate).
  A list, even empty, is a valid answer. Individually invalid contents are dropped rather than
  failing the whole analysis."""
  try:
    data = json.loads(raw_text)
  except (json.JSONDecodeError, TypeError):
    return None

  if not isinstance(data, dict) or not isinstance(data.get("contents"), list):
    return None

  valid = [
    content for item in data["contents"]
    if (content := _validate_content(item, range_duration)) is not None
  ]

  return dedupe_overlapping_contents(valid)


def _validate_content(item, range_duration: float) -> dict | None:
  if not isinstance(item, dict):
    return None

  fmt = item.get("format")
  if fmt not in FORMATS:
    return None

  segments = _validate_segments(item.get("segments"), range_duration)
  if segments is None:
    return None

  category = LABEL_TO_CATEGORY.get(item.get("category"))
  if not category:
    return None

  if not all(item.get(k) for k in (
    "display_title", "display_description", "publish_title", "publish_hook", "publish_description",
  )):
    return None

  try:
    score = int(item["score"])
  except (TypeError, ValueError, KeyError):
    return None
  if score < MIN_SCORE:
    return None

  total_duration = sum(s["end"] - s["start"] for s in segments)

  if fmt == "solo":
    if len(segments) != 1 or not (SOLO_COMPILATION_MIN_SECONDS <= total_duration <= SOLO_COMPILATION_MAX_SECONDS):
      return None

  elif fmt == "compilation":
    if not (COMPILATION_MIN_SEGMENTS <= len(segments) <= COMPILATION_MAX_SEGMENTS):
      return None
    if any((s["end"] - s["start"]) < COMPILATION_SEGMENT_MIN_SECONDS for s in segments):
      return None
    if not (SOLO_COMPILATION_MIN_SECONDS <= total_duration <= SOLO_COMPILATION_MAX_SECONDS):
      return None

  elif fmt == "short":
    if len(segments) != 1:
      return None
    if not (SHORT_MIN_SECONDS <= total_duration <= SHORT_MAX_SECONDS):
      return None
    if score < SHORT_MIN_SCORE:
      return None

  return {
    "format": fmt,
    "theme": clean_model_text(item.get("theme")),
    "segments": segments,
    "category": category,
    "display_title": clean_model_text(str(item["display_title"])),
    "display_description": clean_model_text(str(item["display_description"])),
    "publish_title": clean_model_text(str(item["publish_title"])),
    "publish_hook": clean_model_text(str(item["publish_hook"])),
    "publish_description": _publish_body(clean_model_text(str(item["publish_description"]))),
    "publish_hashtags": normalize_hashtags(item.get("publish_hashtags", []))[:_max_hashtags()],
    "score": score,
    "reason": clean_model_text(item.get("reason")),
    "monetizable": total_duration > MONETIZABLE_MIN_SECONDS,
  }


def _validate_segments(raw_segments, range_duration: float) -> list[dict] | None:
  if not isinstance(raw_segments, list) or not raw_segments:
    return None

  segments = []
  for seg in raw_segments:
    if not isinstance(seg, dict) or "start" not in seg or "end" not in seg:
      return None
    try:
      start, end = float(seg["start"]), float(seg["end"])
    except (TypeError, ValueError):
      return None
    if end <= start or start < 0 or end > range_duration:
      return None
    # start_visual and end_visual are required: without them verify has nothing to compare with the clip.
    start_visual, end_visual = seg.get("start_visual"), seg.get("end_visual")
    if not start_visual or not end_visual:
      return None
    segments.append({
      "start": start, "end": end,
      "start_visual": clean_model_text(str(start_visual)), "end_visual": clean_model_text(str(end_visual)),
    })

  return segments


def dedupe_overlapping_contents(contents: list[dict]) -> list[dict]:
  """No passage appears in two contents: on overlap the best score wins. The result is sorted by score.
  Also used by clipper_chunking.py for the overlap between neighbouring slices."""
  ordered = sorted(contents, key=lambda c: c["score"], reverse=True)
  accepted: list[dict] = []
  accepted_ranges: list[tuple[float, float]] = []

  for content in ordered:
    ranges = [(s["start"], s["end"]) for s in content["segments"]]
    if any(_overlaps(r, a) for r in ranges for a in accepted_ranges):
      continue
    accepted.append(content)
    accepted_ranges.extend(ranges)

  return accepted


def _overlaps(a: tuple[float, float], b: tuple[float, float]) -> bool:
  return a[0] < b[1] and b[0] < a[1]
