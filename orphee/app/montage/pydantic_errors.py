"""Traduction des erreurs de structure Pydantic en SceneIssue (chemin au
format `timeline[2].slots[0].crop`, message en français)."""
from pydantic import ValidationError

from .errors import SceneIssue

# Champs portant une union discriminée : Pydantic insère la valeur du tag
# dans le chemin (ex. ("background", "color", "color")) — on la retire.
_UNION_FIELDS = {"timing", "background", "source"}
_UNION_LISTS = {"components"}
_TAGS = {"always", "range", "first_seconds", "blur", "color", "ranked_list", "moment", "url"}

_MESSAGES = {
  "missing": "Champ obligatoire.",
  "extra_forbidden": "Champ inconnu.",
  "string_pattern_mismatch": "Couleur invalide (format attendu : 0xRRGGBB).",
  "union_tag_not_found": "Champ « type » obligatoire.",
  "int_parsing": "Nombre entier attendu.",
  "int_type": "Nombre entier attendu.",
  "int_from_float": "Nombre entier attendu.",
  "float_parsing": "Nombre attendu.",
  "float_type": "Nombre attendu.",
  "bool_parsing": "Booléen attendu (true/false).",
  "bool_type": "Booléen attendu (true/false).",
  "string_type": "Texte attendu.",
  "list_type": "Liste attendue.",
  "model_type": "Objet attendu.",
  "model_attributes_type": "Objet attendu.",
  "dict_type": "Objet attendu.",
}

_BOUND_MESSAGES = {
  "greater_than": ("gt", "Doit être strictement supérieur à {}."),
  "greater_than_equal": ("ge", "Doit être supérieur ou égal à {}."),
  "less_than": ("lt", "Doit être strictement inférieur à {}."),
  "less_than_equal": ("le", "Doit être inférieur ou égal à {}."),
  "too_short": ("min_length", "Au moins {} élément(s) attendu(s)."),
  "too_long": ("max_length", "Au plus {} élément(s) autorisé(s)."),
  "string_too_short": ("min_length", "Texte trop court (minimum {} caractère(s))."),
  "string_too_long": ("max_length", "Texte trop long (maximum {} caractères)."),
}


def format_path(loc: tuple) -> str:
  parts: list[str] = []
  previous: list = []
  for element in loc:
    is_union_tag = isinstance(element, str) and element in _TAGS and previous and (
      previous[-1] in _UNION_FIELDS
      or (isinstance(previous[-1], int) and len(previous) > 1 and previous[-2] in _UNION_LISTS)
    )
    previous.append(element)
    if is_union_tag:
      continue
    if isinstance(element, int):
      parts.append(f"[{element}]")
    else:
      parts.append(f".{element}" if parts else str(element))
  return "".join(parts)


def _message(error: dict) -> str:
  kind = error["type"]
  ctx = error.get("ctx") or {}
  if kind in _MESSAGES:
    return _MESSAGES[kind]
  if kind in _BOUND_MESSAGES:
    key, template = _BOUND_MESSAGES[kind]
    return template.format(ctx.get(key))
  if kind == "literal_error":
    return f"Valeur non autorisée (attendu : {ctx.get('expected')})."
  if kind == "union_tag_invalid":
    return f"Type inconnu (attendu : {ctx.get('expected_tags')})."
  return "Valeur invalide."


def issues_from_validation_error(error: ValidationError) -> list[SceneIssue]:
  return [SceneIssue(path=format_path(tuple(e["loc"])), message=_message(e)) for e in error.errors()]
