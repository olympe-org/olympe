import asyncio
import json

from google import genai
from google.genai import types

from .. import admin_settings
from ..config import GEMINI_API_KEY, GEMINI_CALL_TIMEOUT_SECONDS, GEMINI_VERIFY_MODEL
from .clipper_contents import clean_model_text, normalize_hashtags
from .clipper_errors import ClipperError, map_ai_error
from .gemini_clipper import _upload_and_wait_active

# Étape verify (brief qualité, 2026-11-17) : un contenu réel ("Son Avenges
# His Mom") a été associé au mauvais timecode (le cercle de feu). Cette
# étape relit chaque contenu détecté contre un clip du SEGMENT RÉEL (extrait
# depuis la 360p, +1s de marge) avec un modèle léger, distinct de
# GEMINI_MODEL — non critique, jamais bloquant pour `analyzed`.
#
# brief qualité, suite (2026-11-17) : deux runs réels ont montré verify
# RENOMMER plutôt que rejeter — une fois une scène banale (vie au
# campement) avec un titre plausible, une fois un repérage temporel décalé
# de 8 minutes (le "duel 1v1" décrit n'existait pas à ce timecode, mais
# ailleurs dans la vidéo) avec un nouveau titre tout aussi plausible. Dans
# les deux cas, verify avait un moyen d'éviter l'erreur (worth_a_clip pour
# le premier cas) mais la tentation de corriger le texte l'a emporté.
#
# Règle simplifiée (plus robuste qu'une liste de cas particuliers) :
# match=false -> TOUJOURS verify_rejected, jamais de renommage. La
# correction (verified_corrected) ne sert plus qu'à une retouche MINEURE
# quand match=true (le contenu est le bon, juste un détail imprécis).

_VERIFY_SCHEMA = types.Schema(
  type=types.Type.OBJECT,
  properties={
    "match":                         types.Schema(type=types.Type.BOOLEAN),
    # Pas dans le schéma demandé à l'origine, mais nécessaire pour détecter
    # un faux positif sans analyser du texte libre côté Python : signal
    # structuré plutôt qu'une heuristique fragile sur `what_happens`.
    "worth_a_clip":                   types.Schema(type=types.Type.BOOLEAN),
    "what_happens":                   types.Schema(type=types.Type.STRING),
    # Les 6 champs corrigés couvrent TOUJOURS TOUS les textes proposés
    # ensemble (display_* ET publish_*), jamais une partie seulement.
    "corrected_display_title":        types.Schema(type=types.Type.STRING, nullable=True),
    "corrected_display_description":  types.Schema(type=types.Type.STRING, nullable=True),
    "corrected_publish_title":        types.Schema(type=types.Type.STRING, nullable=True),
    "corrected_publish_hook":         types.Schema(type=types.Type.STRING, nullable=True),
    "corrected_publish_description":  types.Schema(type=types.Type.STRING, nullable=True),
    "corrected_publish_hashtags":     types.Schema(
      type=types.Type.ARRAY, items=types.Schema(type=types.Type.STRING), nullable=True,
    ),
  },
  required=["match", "worth_a_clip", "what_happens"],
)


def _build_verify_prompt(
  segments_visual: list[tuple[str, str]],
  display_title: str, display_description: str | None,
  publish_title: str, publish_hook: str | None, publish_description: str | None,
  publish_hashtags: list[str] | None,
  site_language: str | None, output_language: str | None,
) -> str:
  segments_desc = "\n".join(
    f"- Segment {i + 1} : au début, {sv or '(non précisé)'} ; à la fin, {ev or '(non précisé)'}."
    for i, (sv, ev) in enumerate(segments_visual)
  )
  site_lang = site_language or "français"
  pub_lang = output_language or "la langue de la vidéo"
  hashtags_txt = ", ".join(publish_hashtags) if publish_hashtags else "(aucun)"

  return f"""Tu vérifies la fiabilité d'un extrait vidéo proposé par une première analyse automatique, avant qu'il ne soit montré à un utilisateur.

# Ce qui a été proposé pour cet extrait
- Titre affichage ({site_lang}, usage interne) : {display_title}
- Description affichage ({site_lang}, usage interne) : {display_description or "(absente)"}
- Titre à publier ({pub_lang}) : {publish_title}
- Accroche à publier ({pub_lang}) : {publish_hook or "(absente)"}
- Description à publier ({pub_lang}) : {publish_description or "(absente)"}
- Hashtags à publier : {hashtags_txt}

# Ce que la première analyse dit avoir vu/entendu à chaque borne
{segments_desc}

# Les extraits vidéo ci-joints
Les clips joints correspondent à ces segments, dans le même ordre, avec environ 1 seconde de marge avant/après chaque borne.

# Ta tâche
1. Regarde et écoute vraiment chaque clip.
2. `what_happens` : décris en français, en une ou deux phrases concrètes, ce qui se passe RÉELLEMENT dans ces clips (qui, quoi, où) — même si ça correspond aux textes proposés.
3. `match` : est-ce que les textes proposés décrivent bien CE que tu viens de voir, au bon endroit de la vidéo (pas un autre moment, même proche ou plausible) ? false si l'un d'eux est factuellement faux OU si ce que tu vois est en réalité un AUTRE moment de la vidéo (mauvais repérage temporel) — même si le texte proposé serait exact ailleurs.
4. `worth_a_clip` : indépendamment de `match`, ce que montrent ces clips a-t-il une vraie valeur EN SOI (action, émotion marquée, punchline, retournement, enjeu réel) ? Une scène banale sans enjeu (repas, attente, discussion sans rien de marquant, déplacement, installation) est `false` — même si tu pourrais lui trouver un titre juste et correctement rédigé.
5. Si `match` est false, OU si `worth_a_clip` est false : laisse TOUS les champs `corrected_*` vides (null). NE RENOMME PAS, NE CORRIGE RIEN — ce contenu ne sera pas montré à l'utilisateur, quoi que tu pourrais écrire à la place. C'est la règle qui prime sur toutes les autres : en cas de doute, rejette plutôt que de corriger.
6. Seulement si `match` est true ET `worth_a_clip` est true : si un détail précis est imprécis (ex. un nom, un lieu, un chiffre, une réplique legèrement fausse) alors que le contenu reste fondamentalement le bon, corrige UNIQUEMENT ce qui doit l'être — `corrected_display_title`/`corrected_display_description` en {site_lang}, `corrected_publish_title`/`corrected_publish_hook`/`corrected_publish_description` en {pub_lang}, `corrected_publish_hashtags` (3 à 6, CHACUN préfixé par "#" sans espace, ex. "#clutch") dans {pub_lang} — laisse null les champs déjà exacts. Si tout est déjà exact, laisse TOUS les champs `corrected_*` vides (null).

Réponds UNIQUEMENT avec un JSON valide, sans texte autour ni bloc de code :
{{"match": true, "worth_a_clip": true, "what_happens": "...", "corrected_display_title": null, "corrected_display_description": null, "corrected_publish_title": null, "corrected_publish_hook": null, "corrected_publish_description": null, "corrected_publish_hashtags": null}}"""


async def verify_content(
  clip_paths: list[str],
  segments_visual: list[tuple[str, str]],
  display_title: str, display_description: str | None,
  publish_title: str, publish_hook: str | None, publish_description: str | None,
  publish_hashtags: list[str] | None = None,
  site_language: str | None = None, output_language: str | None = None,
) -> dict:
  """Vérifie un contenu contre des clips de ses segments réels.

  Retourne {match, worth_a_clip, what_happens, corrected_display_title,
  corrected_display_description, corrected_publish_title,
  corrected_publish_hook, corrected_publish_description,
  corrected_publish_hashtags, input_tokens, output_tokens, thinking_tokens}
  — ClipperError si GEMINI_VERIFY_MODEL n'a pas renvoyé un format de réponse
  valide après retry (l'appelant doit traiter ça comme un échec non
  bloquant, voir clipper_pipeline._run_verify_step).
  """
  if not GEMINI_API_KEY:
    raise ClipperError("AI_UNAVAILABLE", "Vérification indisponible : GEMINI_API_KEY non configurée.")
  if not GEMINI_VERIFY_MODEL:
    raise ClipperError("AI_UNAVAILABLE", "GEMINI_VERIFY_MODEL non configuré.")

  # Brief phase B, tâche 4, 2026-11-18 : réglage admin si réglé, sinon
  # GEMINI_VERIFY_MODEL (comportement inchangé).
  effective_model = await admin_settings.get_effective("gemini_verify_model", GEMINI_VERIFY_MODEL)

  prompt = _build_verify_prompt(
    segments_visual, display_title, display_description,
    publish_title, publish_hook, publish_description, publish_hashtags,
    site_language, output_language,
  )

  try:
    uploaded = [
      await asyncio.wait_for(asyncio.to_thread(_upload_and_wait_active, p), timeout=GEMINI_CALL_TIMEOUT_SECONDS)
      for p in clip_paths
    ]
    data, input_tokens, output_tokens, thinking_tokens = await asyncio.wait_for(
      asyncio.to_thread(_generate, uploaded, prompt, effective_model), timeout=GEMINI_CALL_TIMEOUT_SECONDS,
    )
  except genai.errors.APIError as e:
    raise map_ai_error(str(e), "Gemini (verify)")
  except asyncio.TimeoutError:
    # Filet de sécurité (brief phase A, résistance, suite, 2026-11-18) — voir
    # gemini_clipper.detect_contents, même raisonnement.
    raise ClipperError("AI_UNAVAILABLE", f"Gemini (verify) n'a pas répondu dans le délai ({GEMINI_CALL_TIMEOUT_SECONDS}s).")

  if data is None:
    raise ClipperError("AI_UNAVAILABLE", "La vérification n'a pas renvoyé un format de réponse valide.")

  data["input_tokens"] = input_tokens
  data["output_tokens"] = output_tokens
  data["thinking_tokens"] = thinking_tokens
  return data


def _generate(uploaded_files: list, prompt: str, model_override: str | None = None) -> tuple[dict | None, int, int, int]:
  client = genai.Client(api_key=GEMINI_API_KEY)
  config = types.GenerateContentConfig(
    response_mime_type="application/json",
    response_schema=_VERIFY_SCHEMA,
    media_resolution="MEDIA_RESOLUTION_LOW",
  )

  input_tokens, output_tokens, thinking_tokens = 0, 0, 0
  prompt_text = prompt
  for attempt in range(2):  # 1 essai + 1 retry si le JSON est structurellement invalide
    response = client.models.generate_content(
      model=model_override or GEMINI_VERIFY_MODEL,
      contents=[*uploaded_files, prompt_text],
      config=config,
    )
    usage = getattr(response, "usage_metadata", None)
    input_tokens += getattr(usage, "prompt_token_count", 0) or 0
    output_tokens += getattr(usage, "candidates_token_count", 0) or 0
    thinking_tokens += getattr(usage, "thoughts_token_count", 0) or 0

    data = _parse_verify_response(response.text)
    if data is not None:
      return data, input_tokens, output_tokens, thinking_tokens

    prompt_text = prompt + (
      "\n\nTa réponse précédente n'était pas un JSON valide selon le format demandé "
      '(objet avec "match", "worth_a_clip" et "what_happens"). '
      "Réponds UNIQUEMENT avec ce JSON, sans aucun texte autour."
    )

  return None, input_tokens, output_tokens, thinking_tokens


def _parse_verify_response(raw_text: str) -> dict | None:
  try:
    data = json.loads(raw_text)
  except (json.JSONDecodeError, TypeError):
    return None
  if not isinstance(data, dict) or not all(k in data for k in ("match", "worth_a_clip", "what_happens")):
    return None

  hashtags = data.get("corrected_publish_hashtags")
  return {
    "match": bool(data["match"]),
    "worth_a_clip": bool(data["worth_a_clip"]),
    "what_happens": clean_model_text(str(data["what_happens"])),
    "corrected_display_title": (
      clean_model_text(str(data["corrected_display_title"])) if data.get("corrected_display_title") else None
    ),
    "corrected_display_description": (
      clean_model_text(str(data["corrected_display_description"]))
      if data.get("corrected_display_description") else None
    ),
    "corrected_publish_title": (
      clean_model_text(str(data["corrected_publish_title"])) if data.get("corrected_publish_title") else None
    ),
    "corrected_publish_hook": (
      clean_model_text(str(data["corrected_publish_hook"])) if data.get("corrected_publish_hook") else None
    ),
    "corrected_publish_description": (
      clean_model_text(str(data["corrected_publish_description"]))
      if data.get("corrected_publish_description") else None
    ),
    "corrected_publish_hashtags": (
      normalize_hashtags(hashtags) if isinstance(hashtags, list) and hashtags else None
    ),
  }
