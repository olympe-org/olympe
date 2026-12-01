"""Access to clipper contents from the montage, with an ownership check."""
import uuid

from .. import clipper_store
from ..services.clipper_errors import ClipperError
from .errors import SOURCE_UNAVAILABLE


async def load_owned_moment(moment_id: str, user: dict) -> dict:
  """The content if the user owns it (an admin only gets their own); otherwise the same error as a
  missing one, so that its existence is not revealed."""
  try:
    uuid.UUID(str(moment_id))
  except ValueError:
    raise ClipperError(SOURCE_UNAVAILABLE, f"Contenu {moment_id} introuvable.")
  moment = await clipper_store.db_get_moment_for_montage(moment_id)
  if moment is None or str(moment["user_id"]) != str(user["id"]):
    raise ClipperError(SOURCE_UNAVAILABLE, f"Contenu {moment_id} introuvable.")
  return moment
