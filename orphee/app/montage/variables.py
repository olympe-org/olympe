"""Variables {{nom}} dans les textes de scène — résolues PAR CLIP au rendu
(titre Gemini dans la langue des sous-titres, chaîne d'origine...). Une
variable inconnue est une erreur de validation, jamais laissée telle quelle."""
import re
from dataclasses import dataclass

from .constants import VARIABLES

_VARIABLE_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


@dataclass(frozen=True)
class ClipVariables:
  """Valeurs des variables pour UN clip de la timeline."""
  title: str = ""
  channel: str = ""
  rank: str = ""
  index: str = ""
  source_url: str = ""

  def as_dict(self) -> dict[str, str]:
    return {name: getattr(self, name) for name in VARIABLES}


def variables_in(text: str) -> list[str]:
  return [m.group(1) for m in _VARIABLE_RE.finditer(text)]


def unknown_variables(text: str) -> list[str]:
  return [name for name in variables_in(text) if name not in VARIABLES]


def has_variables(text: str) -> bool:
  return _VARIABLE_RE.search(text) is not None


def literal_length(text: str) -> int:
  """Longueur du texte sans ses balises de variables (la valeur résolue
  n'est connue qu'au rendu)."""
  return len(_VARIABLE_RE.sub("", text))


def resolve(text: str, values: ClipVariables) -> str:
  """Remplace chaque {{nom}} connu par sa valeur — suppose un texte déjà
  validé (aucune variable inconnue)."""
  mapping = values.as_dict()
  return _VARIABLE_RE.sub(lambda m: mapping.get(m.group(1), ""), text)
