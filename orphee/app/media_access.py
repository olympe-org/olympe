"""Access control shared by the file URLs (videos, thumbnails, proxy).

Every file URL accepts TWO modes, never a third:
- `Authorization: Bearer <session JWT>`: a programmatic call (`fetch`);
- `?token=<media token>`: a signed URL for `<video src>` / `<img src>`, which cannot send headers.
  The token is tied to the user AND to the resource (type + id), see media_tokens.py, and only reads.

The public share link (`/shared/{token}`) is a different mechanism, stored in the database and
revocable (videos/shares.py): it opens NONE of these URLs."""
from typing import Optional

import psycopg
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from . import media_tokens
from .auth import require_auth


def missing_resource(token: Optional[str], kind: str, resource_id: str, message: str) -> HTTPException:
  """The answer for a resource that does not exist, made identical to the one for a resource that is
  someone else's: an invalid token gets 403 either way, so it cannot be used to test identifiers."""
  if token and media_tokens.verify_media_token(token, kind, resource_id) is None:
    return HTTPException(status_code=403, detail="Lien de lecture invalide ou expiré.")
  return HTTPException(status_code=404, detail=message)


async def authorize_file_request(
  token: Optional[str], credentials: Optional[HTTPAuthorizationCredentials], conn: psycopg.AsyncConnection,
  kind: str, resource_id: str, owner_id: str,
) -> bool:
  """Authorize reading resource `resource_id` (owned by `owner_id`).

  Returns True when access is by token (inline reading) and False when it is by JWT.
  403: invalid or expired token, or a token for another resource or account.
  401: neither token nor JWT. 404: another account's JWT (the resource's existence is not revealed)."""
  if token:
    media_tokens.authorize_media_token(token, kind, resource_id, owner_id, await media_tokens.load_token_user(token))
    return True

  if not credentials:
    raise HTTPException(status_code=401, detail="Authentification requise.")
  user = await require_auth(credentials, conn)
  if str(owner_id) != str(user["id"]):            # administrators included: see routers/admin_user_content.py
    raise HTTPException(status_code=404, detail="Introuvable.")
  return False
