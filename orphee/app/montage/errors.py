"""Erreurs du montage — même contrat que le catalogue d'erreurs clipper
({code, message, action?}), avec en plus la liste des champs fautifs pour
une scène invalide. Voir orphee/docs/error_catalogue.md."""
from dataclasses import asdict, dataclass

from ..services.clipper_errors import ClipperError

SCENE_INVALID = "SCENE_INVALID"
RENDER_FAILED = "RENDER_FAILED"
RENDERS_DISABLED = "RENDERS_DISABLED"
SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"


@dataclass(frozen=True)
class SceneIssue:
  """Un problème localisé : `path` au format `timeline[2].slots[0].crop`."""
  path: str
  message: str

  def to_dict(self) -> dict:
    return asdict(self)


class SceneValidationError(ClipperError):
  def __init__(self, issues: list[SceneIssue]):
    super().__init__(
      SCENE_INVALID, f"La scène contient {len(issues)} erreur(s).",
      action="Corrige les champs indiqués puis renvoie la scène.",
    )
    self.issues = issues

  def to_dict(self) -> dict:
    return {**super().to_dict(), "errors": [issue.to_dict() for issue in self.issues]}
