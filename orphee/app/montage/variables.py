"""{{name}} variables in scene texts, resolved PER CLIP at render time (title in the subtitle
language, source channel...). An unknown variable is a validation error."""
import re
from dataclasses import dataclass

from .constants import VARIABLES

_VARIABLE_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


@dataclass(frozen=True)
class ClipVariables:
  """Variable values for ONE clip of the timeline."""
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
  """Length of a text without its variable tags (values are only known at render time)."""
  return len(_VARIABLE_RE.sub("", text))


def resolve(text: str, values: ClipVariables) -> str:
  """Replaces every known {{name}} by its value; the text must already be validated."""
  mapping = values.as_dict()
  return _VARIABLE_RE.sub(lambda m: mapping.get(m.group(1), ""), text)
