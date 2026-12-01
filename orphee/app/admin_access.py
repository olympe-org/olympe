"""The journal of administrators' access to other accounts, and the lookup of a target account."""
import uuid
from typing import Optional

from . import pg


async def get_account(user_id: str) -> Optional[dict]:
  try:
    uuid.UUID(str(user_id))
  except ValueError:
    return None
  return await pg.fetch_one("SELECT * FROM orphee_users WHERE id = %s", (user_id,))


async def record(admin: dict, target: dict, action: str, resource_id: Optional[str] = None) -> None:
  """Raises when it cannot be written: the caller must then answer nothing."""
  await pg.fetch_one(
    "INSERT INTO orphee_admin_access_log (admin_user_id, user_id, resource_id, action) VALUES (%s, %s, %s, %s) "
    "RETURNING id", (str(admin["id"]), str(target["id"]), resource_id, action))
