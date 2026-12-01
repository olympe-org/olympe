"""Canned answers of the paid services in LLM_MODE=fake — deterministic, no network.

Detection and verification answers go through the SAME parsers as the real ones, so a fake run
exercises the rest of the pipeline (validation, recalibration, storage, render) unchanged."""
import json

from .clipper_contents import parse_contents_response
from .clipper_errors import ClipperError
from .prompts.clipper_moments import CATEGORY_LABELS

# Leading silence and gap between two proposed moments (seconds).
_LEAD = 2.0
_GAP = 5.0
# (format, wanted duration, minimum duration, score, title)
_MOMENTS = (
  ("solo", 70.0, 63.0, 92, "Le clutch le plus fou"),
  ("short", 30.0, 16.0, 88, "Personne n'y croyait"),
  ("short", 20.0, 16.0, 84, "La réaction du siècle"),
)

_SENTENCES = (
  "Alors là franchement je n'y croyais pas.",
  "Regarde bien ce qui se passe maintenant.",
  "C'est le moment le plus fou de la soirée !",
  "Toute l'équipe était en train de hurler.",
)
WORD_STEP_SECONDS = 0.4
WORD_LENGTH_SECONDS = 0.35


def _moments(range_duration: float) -> list[dict]:
  categories = list(CATEGORY_LABELS.values())
  contents, cursor = [], min(_LEAD, max(0.0, range_duration - 16.0))
  for index, (fmt, wanted, minimum, score, title) in enumerate(_MOMENTS):
    duration = min(wanted, range_duration - cursor)
    if duration < minimum:
      continue
    start, end = round(cursor, 3), round(cursor + duration, 3)
    contents.append({
      "format": fmt, "theme": None,
      "segments": [{"start": start, "end": min(end, range_duration),
                    "start_visual": "Plan factice de début.", "end_visual": "Plan factice de fin."}],
      "category": categories[index % len(categories)],
      "display_title": f"[factice] {title}",
      "display_description": "Moment factice généré sans appel à un fournisseur d'IA.",
      "publish_title": title,
      "publish_hook": "Attends la fin",
      "publish_description": "Un moment factice pour tester le parcours en local.",
      "publish_hashtags": ["#factice", "#test", "#clip"],
      "score": score, "reason": "Réponse factice (LLM_MODE=fake).",
    })
    cursor = end + _GAP
  return contents


def detect_contents(range_duration: float) -> tuple[list[dict], int, int, int, str]:
  raw_text = json.dumps({"contents": _moments(range_duration)}, ensure_ascii=False)
  return parse_contents_response(raw_text, range_duration), 0, 0, 0, raw_text


def verify_content() -> dict:
  return {
    "match": True, "worth_a_clip": True, "what_happens": "Vérification factice : le contenu correspond.",
    "corrected_display_title": None, "corrected_display_description": None,
    "corrected_publish_title": None, "corrected_publish_hook": None,
    "corrected_publish_description": None, "corrected_publish_hashtags": None,
    "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0,
  }


def words(duration: float) -> list[dict]:
  """Timestamped words covering `duration` seconds, as transcribe_words returns them."""
  pool = [word for sentence in _SENTENCES for word in sentence.split()]
  count = max(0, int(duration / WORD_STEP_SECONDS))
  return [
    {"word": pool[i % len(pool)], "start": round(i * WORD_STEP_SECONDS, 3),
     "end": round(i * WORD_STEP_SECONDS + WORD_LENGTH_SECONDS, 3)}
    for i in range(count)
  ]


def translate(texts: list[str], target_language: str) -> list[str]:
  """Marks each text with the target language; hashtags stay usable as hashtags."""
  if not target_language:
    raise ClipperError("AI_UNAVAILABLE", "LLM_MODE=fake : langue cible manquante pour la traduction.")
  return [text if text.startswith("#") else f"[{target_language}] {text}" for text in texts]
