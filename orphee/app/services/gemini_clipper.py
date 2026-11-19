import asyncio
import time

from google import genai
from google.genai import types

from .. import admin_settings
from ..config import (
  GEMINI_AGENTIC_MODE, GEMINI_API_KEY, GEMINI_CALL_TIMEOUT_SECONDS, GEMINI_MODEL, GEMINI_THINKING_BUDGET,
  GEMINI_THINKING_LEVEL, SITE_LANGUAGE,
)
from .clipper_contents import parse_contents_response
from .clipper_errors import ClipperError, map_ai_error
from .languages import language_label
from .prompts.clipper_moments import CATEGORY_LABELS, FORMATS, build_prompt_v4

_FILE_POLL_INTERVAL = 3
_FILE_POLL_TIMEOUT = 180

# Sortie structurée : garantit la FORME de la réponse (types, enums, champs
# requis) au niveau de l'API. Les règles métier (durées, nombre de segments,
# score minimum, chevauchements...) restent validées côté Python dans
# clipper_contents.py — le schéma ne les connaît pas.
# start_visual/end_visual (v3, brief qualité) : obligatoires — sans eux rien
# ne force Gemini à re-regarder l'instant précis plutôt qu'écrire de mémoire,
# et l'étape verify n'a rien à comparer.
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

# display_* (langue du site, historique/UI, jamais publiés) vs publish_*
# (langue de publication, destinés au short) — v3, brief qualité/langues.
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
  """Détecte les contenus (solo/short) d'une vidéo (ou tranche, voir
  chunk_context) via Gemini.

  Retourne (contents, tokens_entrée, tokens_sortie, tokens_réflexion,
  raw_text) — séparés plutôt qu'un total, le coût par token de sortie (et de
  réflexion, facturé au même tarif) étant nettement plus élevé que l'entrée
  (voir services/pricing.py). contents[i]["category"] est déjà la clé DB
  (tension/surprise/...), pas le libellé affiché à Gemini. Une liste vide
  est un résultat valide (aucun contenu assez fort), pas une erreur.

  raw_text : réponse brute (JSON texte) du dernier essai réussi — à persister
  immédiatement par l'appelant, avant toute étape suivante (brief point 1).

  audio_language : code résolu de la piste audio effectivement téléchargée —
  title/hook/description sont rédigés dans cette langue plutôt que devinés.

  thinking_level : surcharge GEMINI_THINKING_LEVEL pour CET appel seulement
  (brief variabilité, suite, 2026-11-17 — ex. scripts/clipper_test.py
  --thinking-level) — None = comportement serveur inchangé.

  chunk_context : (début, fin, durée totale), en secondes — fourni par
  clipper_chunking.py en mode CLIPPER_ANALYSIS_MODE=chunked (brief qualité,
  analyse par tranches) ; None en mode "single" (vidéo entière).
  """
  if not GEMINI_API_KEY:
    raise ClipperError("AI_UNAVAILABLE", "Détection de contenus indisponible : GEMINI_API_KEY non configurée.")
  if not GEMINI_MODEL:
    raise ClipperError("AI_UNAVAILABLE", "GEMINI_MODEL non configuré.")

  # Brief phase B, tâche 4, 2026-11-18 : réglage admin (orphee_admin_settings)
  # si réglé au moins une fois, sinon GEMINI_MODEL (comportement inchangé).
  effective_model = await admin_settings.get_effective("gemini_model", GEMINI_MODEL)

  output_language = language_label(audio_language) if audio_language else None
  site_language = language_label(SITE_LANGUAGE)
  prompt = build_prompt_v4(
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
    # asyncio.to_thread() ne peut pas être interrompu de force (brief phase
    # A, résistance, suite, 2026-11-18) : ce filet ne tue pas le thread
    # sous-jacent (il continue, orphelin), mais débloque l'appelant plutôt
    # que d'attendre indéfiniment un appel qui ne répond plus.
    raise ClipperError("AI_UNAVAILABLE", f"Gemini n'a pas répondu dans le délai ({GEMINI_CALL_TIMEOUT_SECONDS}s).")

  if contents is None:
    # Format structurellement invalide même après retry — on remonte une
    # erreur IA explicite plutôt qu'une liste vide silencieuse (qui, elle,
    # est un résultat valide quand Gemini la renvoie volontairement).
    raise ClipperError("AI_UNAVAILABLE", "Gemini n'a pas renvoyé un format de réponse valide.")

  return contents, input_tokens, output_tokens, thinking_tokens, raw_text


def _upload_and_wait_active(path: str):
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
  client = genai.Client(api_key=GEMINI_API_KEY)

  config_kwargs = {
    "response_mime_type": "application/json",
    "response_schema": _RESPONSE_SCHEMA,
    "media_resolution": "MEDIA_RESOLUTION_LOW",
  }
  if GEMINI_AGENTIC_MODE:
    # TODO: nom de paramètre à confirmer contre la doc google-genai live —
    # désactivé par défaut tant que ce n'est pas vérifié en test réel.
    config_kwargs["enable_agentic_mode"] = True

  effective_thinking_level = thinking_level_override or GEMINI_THINKING_LEVEL
  if GEMINI_THINKING_BUDGET is not None or effective_thinking_level is not None:
    # Pas de valeur par défaut devinée : si aucun des deux n'est réglé, on ne
    # construit même pas de ThinkingConfig et le modèle garde son propre défaut.
    thinking_kwargs = {}
    # thinking_budget et thinking_level sont mutuellement exclusifs côté API
    # (vérifié contre la doc Gemini 3) — une surcharge explicite de niveau
    # ignore donc GEMINI_THINKING_BUDGET plutôt que de risquer l'erreur API.
    if thinking_level_override is None and GEMINI_THINKING_BUDGET is not None:
      thinking_kwargs["thinking_budget"] = GEMINI_THINKING_BUDGET
    if effective_thinking_level is not None:
      thinking_kwargs["thinking_level"] = effective_thinking_level
    config_kwargs["thinking_config"] = types.ThinkingConfig(**thinking_kwargs)

  config = types.GenerateContentConfig(**config_kwargs)

  input_tokens, output_tokens, thinking_tokens = 0, 0, 0
  for attempt in range(2):  # 1 essai + 1 retry si le JSON est structurellement invalide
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
