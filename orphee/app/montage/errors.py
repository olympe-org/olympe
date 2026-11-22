"""Montage errors: the same `{code, message, action?}` contract as the clipper
(see orphee/docs/error_catalogue.md), plus the list of fields at fault."""
from dataclasses import asdict, dataclass

from ..services.clipper_errors import ClipperError

SCENE_INVALID = "SCENE_INVALID"
RENDER_FAILED = "RENDER_FAILED"
RENDERS_DISABLED = "RENDERS_DISABLED"
SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"


@dataclass(frozen=True)
class SceneIssue:
  """One located problem; `path` looks like `timeline[2].slots[0].crop`."""
  path: str
  message: str

  def to_dict(self) -> dict:
    return asdict(self)


class FieldIssuesError(ClipperError):
  """A business error that lists every field at fault in its body (`errors: [{path, message}]`).

  Base of the scene, project and publication validation errors."""

  def __init__(self, code: str, message: str, issues: list[SceneIssue], action: str):
    super().__init__(code, message, action=action)
    self.issues = issues

  def to_dict(self) -> dict:
    return {**super().to_dict(), "errors": [issue.to_dict() for issue in self.issues]}


class SceneValidationError(FieldIssuesError):
  def __init__(self, issues: list[SceneIssue]):
    super().__init__(
      SCENE_INVALID, f"La scène contient {len(issues)} erreur(s).", issues,
      action="Corrige les champs indiqués puis renvoie la scène.",
    )
