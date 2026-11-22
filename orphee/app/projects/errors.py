"""Project errors: the shared `{code, message, action?}` contract plus the fields at fault."""
from ..montage.errors import FieldIssuesError, SceneIssue
from .constants import PROJECT_INVALID


class ProjectValidationError(FieldIssuesError):
  def __init__(self, issues: list[SceneIssue], message: str = "Le contenu envoyé est invalide."):
    super().__init__(PROJECT_INVALID, message, issues, action="Corrige les champs indiqués puis renvoie la requête.")

  @classmethod
  def single(cls, path: str, message: str) -> "ProjectValidationError":
    return cls([SceneIssue(path, message)])
