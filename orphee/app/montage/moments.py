"""Accès aux contenus clipper depuis le montage, avec contrôle de propriété."""
import uuid

from .. import clipper_store
from ..services.clipper_errors import ClipperError
from .errors import SOURCE_UNAVAILABLE


async def load_owned_moment(moment_id: str, user: dict) -> dict:
  """Le contenu, s'il appartient à l'utilisateur (ou admin) — sinon même
  erreur qu'un contenu inexistant (on ne révèle pas son existence)."""
  try:
    uuid.UUID(str(moment_id))
  except ValueError:
    raise ClipperError(SOURCE_UNAVAILABLE, f"Contenu {moment_id} introuvable.")
  moment = await clipper_store.db_get_moment_for_montage(moment_id)
  if moment is None or (str(moment["user_id"]) != str(user["id"]) and not user["is_admin"]):
    raise ClipperError(SOURCE_UNAVAILABLE, f"Contenu {moment_id} introuvable.")
  return moment
