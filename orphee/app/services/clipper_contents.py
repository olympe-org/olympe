import html
import json
import re

from .prompts.clipper_moments import (
  COMPILATION_MAX_SEGMENTS, COMPILATION_MIN_SEGMENTS, COMPILATION_SEGMENT_MIN_SECONDS,
  FORMATS, LABEL_TO_CATEGORY, MIN_SCORE, MONETIZABLE_MIN_SECONDS, SHORT_MAX_SECONDS,
  SHORT_MIN_SCORE, SHORT_MIN_SECONDS, SOLO_COMPILATION_MAX_SECONDS, SOLO_COMPILATION_MIN_SECONDS,
)

# &XX (2 chiffres hexa, "point-virgule" optionnel) — PAS une entité HTML
# valide (il manque "#"), mais constaté en pratique dans des sorties de
# modèle ("c&e9l&e9brer" pour "célébrer", brief qualité, suite,
# 2026-11-17) : &e9 est le code Latin-1 de é (0xE9), qui coïncide avec son
# code Unicode sur cette plage. Appliqué APRÈS html.unescape() (voir
# clean_model_text) pour ne jamais confondre les 2 premiers caractères
# hexadécimaux d'une entité nommée VALIDE (ex. "&eacute;" -> "ea" ressemble
# à de l'hexa) avec ce motif cassé — à ce stade, toute entité reconnue est
# déjà convertie, il ne reste que les fragments non standard.
_BARE_HEX_ENTITY_RE = re.compile(r"&([0-9a-fA-F]{2});?")


def clean_model_text(text: str | None) -> str | None:
  """Désentité une sortie de modèle (détection ET verify) — les deux
  peuvent renvoyer des entités HTML cassées/partielles dans du texte par
  ailleurs normal, alors que notre propre pipeline n'en produit jamais pour
  de l'accentué (html.escape() ne touche que &<>"'). Idempotent sur du texte
  déjà propre, donc sûr à appliquer systématiquement sur toute sortie texte
  des deux modèles."""
  if not text:
    return text
  text = html.unescape(text)
  return _BARE_HEX_ENTITY_RE.sub(lambda m: chr(int(m.group(1), 16)), text)


def normalize_hashtag(tag: str) -> str:
  """Garantit le "#" en tête et une casse cohérente (minuscules), quel que
  soit ce que le modèle a renvoyé — un run sur deux omettait le "#", et la
  casse d'un MÊME hashtag variait d'un appel à l'autre (brief qualité,
  suite, 2026-11-17, puis 2026-11-18). Utilisé pour les hashtags proposés
  par Gemini ET par les corrections de l'étape verify (gemini_verify.py)."""
  tag = clean_model_text(str(tag).strip()).lower()
  return tag if tag.startswith("#") else f"#{tag}"


def normalize_hashtags(tags: list | None) -> list[str]:
  """Normalise puis déduplique une LISTE de hashtags (brief qualité, suite,
  2026-11-18) — la casse déjà cohérente de normalize_hashtag rend la
  déduplication directe (ex. "#MrBeast" et "#mrbeast" ne doivent compter
  qu'une fois). Garde le premier ordre d'apparition."""
  seen: list[str] = []
  for tag in tags or []:
    normalized = normalize_hashtag(tag)
    if normalized not in seen:
      seen.append(normalized)
  return seen


def _publish_body(text: str) -> str:
  """Description de publication bornée (GENERATED_BODY_MAX) : le modèle suit rarement
  une limite de longueur à la lettre ; la place restante sert aux hashtags et aux crédits."""
  from ..publication import GENERATED_BODY_MAX, fit_text   # import tardif : publication.py dépend de ce module
  return fit_text(text, GENERATED_BODY_MAX)


def _max_hashtags() -> int:
  from ..publication import MAX_HASHTAGS
  return MAX_HASHTAGS


def parse_contents_response(raw_text: str, range_duration: float) -> list[dict] | None:
  """Parse et valide la réponse Gemini (nouveau schéma `{"contents": [...]}`).

  None : JSON structurellement invalide (pas de clé "contents", pas une
  liste...) — déclenche un retry côté appelant (gemini_clipper._generate).
  Une liste, vide ou non : réponse structurellement correcte. Les contenus
  individuellement invalides sont silencieusement écartés plutôt que de faire
  échouer toute l'analyse (brief point 2) — une liste vide est un résultat
  valide à part entière.
  """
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
    # start_visual/end_visual (v3) obligatoires : sans eux, l'étape verify n'a
    # rien à comparer au clip réel — un segment qui ne les fournit pas est
    # rejeté comme structurellement invalide, même logique que start/end.
    start_visual, end_visual = seg.get("start_visual"), seg.get("end_visual")
    if not start_visual or not end_visual:
      return None
    segments.append({
      "start": start, "end": end,
      "start_visual": clean_model_text(str(start_visual)), "end_visual": clean_model_text(str(end_visual)),
    })

  return segments


def dedupe_overlapping_contents(contents: list[dict]) -> list[dict]:
  """Aucun passage utilisé dans deux contenus : en cas de chevauchement, garde
  le contenu le mieux noté. Résultat déjà trié par score décroissant.

  Public (brief qualité, analyse par tranches, 2026-11-17) : réutilisée par
  clipper_chunking.py pour dédoublonner les contenus trouvés dans la zone de
  chevauchement entre deux tranches voisines — même logique, même fonction."""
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
