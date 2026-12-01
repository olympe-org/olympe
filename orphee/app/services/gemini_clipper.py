import asyncio
import time

from google import genai
from google.genai import types

from .. import admin_settings, llm_mode
from ..config import (
  GEMINI_AGENTIC_MODE, GEMINI_API_KEY, GEMINI_CALL_TIMEOUT_SECONDS, GEMINI_MODEL, GEMINI_THINKING_BUDGET,
  GEMINI_THINKING_LEVEL, SITE_LANGUAGE,
)
from . import llm_fake
from .clipper_contents import parse_contents_response
from .clipper_errors import ClipperError, map_ai_error
from .languages import language_label
from .prompts.clipper_moments import CATEGORY_LABELS, FORMATS, build_prompt

_FILE_POLL_INTERVAL = 3
_FILE_POLL_TIMEOUT = 180

# Structured output guarantees the SHAPE of the answer. Business rules (durations, segment count,
# minimum score, overlaps) are validated in clipper_contents.py. start_visual and end_visual are
# required so that Gemini looks at the exact moment again and verify has something to compare.
_SEGMENT_SCHEMA = types.Schema(
  type=types.Type.OBJECT,
  properties={
    "start":        types.Schema(type=types.Type.NUMBER),
    "end":          types.Schema(type=types.Type.NUMBER),
    "start_visual": types.Schema(type=types.Type.STRING),
    "end_visual":   types.Schema(type=types.Type.STRING),
  },
  required=["start", "end", "start_visual", "end_visual"],
)

# display_* (site language, never published) vs publish_* (publication language, for the short)
_CONTENT_SCHEMA = types.Schema(
  type=types.Type.OBJECT,
  properties={
    "format":              types.Schema(type=types.Type.STRING, enum=list(FORMATS)),
    "theme":               types.Schema(type=types.Type.STRING, nullable=True),
    "segments":            types.Schema(type=types.Type.ARRAY, items=_SEGMENT_SCHEMA),
    "category":            types.Schema(type=types.Type.STRING, enum=list(CATEGORY_LABELS.values())),
    "display_title":       types.Schema(type=types.Type.STRING),
    "display_description": types.Schema(type=types.Type.STRING),
    "publish_title":       types.Schema(type=types.Type.STRING),
    "publish_hook":        types.Schema(type=types.Type.STRING),
    "publish_description": types.Schema(type=types.Type.STRING),
    "publish_hashtags":    types.Schema(type=types.Type.ARRAY, items=types.Schema(type=types.Type.STRING)),
    "score":               types.Schema(type=types.Type.INTEGER),
    "reason":              types.Schema(type=types.Type.STRING),
  },
  required=[
    "format", "segments", "category",
    "display_title", "display_description", "publish_title", "publish_hook", "publish_description",
    "score",
  ],
)

_RESPONSE_SCHEMA = types.Schema(
  type=types.Type.OBJECT,
  properties={"contents": types.Schema(type=types.Type.ARRAY, items=_CONTENT_SCHEMA)},
  required=["contents"],
)


async def detect_contents(
  lowres_path: str,
  platform: str,
  creator: str | None,
  video_title: str | None,
  range_duration: float,
  transcript_text: str | None = None,
  chat_peaks: list[dict] | None = None,
  audio_language: str | None = None,
  thinking_level: str | None = None,
  chunk_context: tuple[float, float, float] | None = None,
) -> tuple[list[dict], int, int, int, str | None]:
  """Detects the contents of a video, or of a slice (see chunk_context), with Gemini.

  Returns (contents, input tokens, output tokens, thinking tokens, raw_text). Tokens are separate
  because output and thinking cost far more (services/pricing.py). contents[i]["category"] is the
  database key, not the label given to Gemini. An empty list is a valid result.

  raw_text: raw JSON of the last successful try, to be saved by the caller at once.
  audio_language: code of the downloaded audio track; titles, hooks and descriptions use it.
  thinking_level: overrides GEMINI_THINKING_LEVEL for this call (None keeps it).
  chunk_context: (start, end, total duration) in seconds in chunked mode, else None."""
  if llm_mode.is_fake():
    return llm_fake.detect_contents(range_duration)
  if not GEMINI_API_KEY:
    raise ClipperError("AI_UNAVAILABLE", "Détection de contenus indisponible : GEMINI_API_KEY non configurée.")
  if not GEMINI_MODEL:
    raise ClipperError("AI_UNAVAILABLE", "GEMINI_MODEL non configuré.")

  # Admin setting if ever set, else GEMINI_MODEL.
  effective_model = await admin_settings.get_effective("gemini_model", GEMINI_MODEL)

  output_language = language_label(audio_language) if audio_language else None
  site_language = language_label(SITE_LANGUAGE)
  prompt = build_prompt(
    platform, creator, video_title, range_duration, transcript_text, chat_peaks,
    output_language, site_language, chunk_context,
  )

  try:
    uploaded = await asyncio.wait_for(
      asyncio.to_thread(_upload_and_wait_active, lowres_path), timeout=GEMINI_CALL_TIMEOUT_SECONDS,
    )
    contents, input_tokens, output_tokens, thinking_tokens, raw_text = await asyncio.wait_for(
      asyncio.to_thread(_generate, uploaded, prompt, range_duration, thinking_level, effective_model),
      timeout=GEMINI_CALL_TIMEOUT_SECONDS,
    )
  except genai.errors.APIError as e:
    raise map_ai_error(str(e), "Gemini")
  except asyncio.TimeoutError:
    # asyncio.to_thread cannot be interrupted: on timeout the thread keeps running, but the caller is
    # released instead of waiting forever.
    raise ClipperError("AI_UNAVAILABLE", f"Gemini n'a pas répondu dans le délai ({GEMINI_CALL_TIMEOUT_SECONDS}s).")

  if contents is None:
    # Still invalid after a retry: raise an AI error rather than return an empty list, which would look
    # like a valid result.
    raise ClipperError("AI_UNAVAILABLE", "Gemini n'a pas renvoyé un format de réponse valide.")

  return contents, input_tokens, output_tokens, thinking_tokens, raw_text


def _upload_and_wait_active(path: str):
  llm_mode.ensure_real_call("Gemini, envoi d'un fichier")
  client = genai.Client(api_key=GEMINI_API_KEY)
  uploaded = client.files.upload(file=path)

  deadline = time.monotonic() + _FILE_POLL_TIMEOUT
  while uploaded.state.name == "PROCESSING":
    if time.monotonic() > deadline:
      raise ClipperError("AI_UNAVAILABLE", "Gemini n'a pas terminé de traiter la vidéo à temps.")
    time.sleep(_FILE_POLL_INTERVAL)
    uploaded = client.files.get(name=uploaded.name)

  if uploaded.state.name != "ACTIVE":
    raise ClipperError("AI_UNAVAILABLE", f"Gemini a rejeté le fichier vidéo (état : {uploaded.state.name}).")

  return uploaded


def _generate(
  uploaded_file, prompt: str, range_duration: float, thinking_level_override: str | None = None,
  model_override: str | None = None,
) -> tuple[list[dict] | None, int, int, int, str | None]:
  llm_mode.ensure_real_call("Gemini, détection de contenus")
  client = genai.Client(api_key=GEMINI_API_KEY)

  config_kwargs = {
    "response_mime_type": "application/json",
    "response_schema": _RESPONSE_SCHEMA,
    "media_resolution": "MEDIA_RESOLUTION_LOW",
  }
  if GEMINI_AGENTIC_MODE:
    # TODO: check this parameter name against the google-genai documentation before enabling it.
    config_kwargs["enable_agentic_mode"] = True

  effective_thinking_level = thinking_level_override or GEMINI_THINKING_LEVEL
  if GEMINI_THINKING_BUDGET is not None or effective_thinking_level is not None:
    # No guessed default: without either setting no ThinkingConfig is built.
    thinking_kwargs = {}
    # thinking_budget and thinking_level are exclusive in the API, so an explicit level ignores
    # GEMINI_THINKING_BUDGET.
    if thinking_level_override is None and GEMINI_THINKING_BUDGET is not None:
      thinking_kwargs["thinking_budget"] = GEMINI_THINKING_BUDGET
    if effective_thinking_level is not None:
      thinking_kwargs["thinking_level"] = effective_thinking_level
    config_kwargs["thinking_config"] = types.ThinkingConfig(**thinking_kwargs)

  config = types.GenerateContentConfig(**config_kwargs)

  input_tokens, output_tokens, thinking_tokens = 0, 0, 0
  for attempt in range(2):  # one try, plus one if the JSON is structurally invalid
    response = client.models.generate_content(
      model=model_override or GEMINI_MODEL,
      contents=[uploaded_file, prompt],
      config=config,
    )
    usage = getattr(response, "usage_metadata", None)
    input_tokens += getattr(usage, "prompt_token_count", 0) or 0
    output_tokens += getattr(usage, "candidates_token_count", 0) or 0
    thinking_tokens += getattr(usage, "thoughts_token_count", 0) or 0

    contents = parse_contents_response(response.text, range_duration)
    if contents is not None:
      return contents, input_tokens, output_tokens, thinking_tokens, response.text

    prompt = prompt + (
      "\n\nTa réponse précédente n'était pas un JSON valide selon le format demandé "
      '(objet avec une clé "contents" contenant un tableau). '
      "Réponds UNIQUEMENT avec ce JSON, sans aucun texte autour."
    )

  return None, input_tokens, output_tokens, thinking_tokens, None
