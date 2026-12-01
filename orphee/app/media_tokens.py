"""Signed video URLs, since `<video src>` cannot send an Authorization header. The token is tied to
the user AND the resource, expires after `storage_media_url_ttl_hours` and only allows reading: it
opens no other endpoint. Reads accept Range requests and count as an access."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException
from jose import jwt

from .config import JWT_SECRET
from .pg import fetch_one

MEDIA_TOKEN_TYPE = "media"
KIND_SOURCE_PROXY = "source_proxy"
KIND_RENDER_FILE = "render_file"
KIND_JOB_FILE = "job_file"
KIND_RENDER_THUMBNAIL = "render_thumbnail"
KIND_MOMENT_THUMBNAIL = "moment_thumbnail"
KIND_JOB_THUMBNAIL = "job_thumbnail"
KIND_FILMSTRIP = "filmstrip"
KIND_DATA_EXPORT = "data_export"


def _encode(user_id: str, kind: str, resource_id: str, token_version: Optional[int], expires_at: datetime,
            session_id: Optional[str] = None, admin_of: Optional[str] = None) -> str:
  claims = {"type": MEDIA_TOKEN_TYPE, "sub": str(user_id), "kind": kind, "res": str(resource_id), "tv": token_version,
            "exp": expires_at}
  if session_id:
    claims["sid"] = session_id        # signing this device out also ends its addresses
  if admin_of:
    claims["adm"], claims["own"] = True, str(admin_of)   # an administrator reading THAT account
  return jwt.encode(claims, JWT_SECRET, algorithm="HS256")


def create_media_token(user_id: str, kind: str, resource_id: str, ttl_hours: float, token_version: Optional[int] = None,
                       session_id: Optional[str] = None) -> tuple[str, datetime]:
  """A token for the user's OWN resource."""
  expires_at = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
  return _encode(user_id, kind, resource_id, token_version, expires_at, session_id), expires_at


@dataclass(frozen=True)
class MediaSigner:
  """Signs, in a row, the image URLs of one response (a list's thumbnails) for ONE user.

  One expiry date for the whole response (`expires_at`, to send back to the front) and no extra call
  per thumbnail. Same token and guarantees as the video playback URLs."""
  user_id: str
  token_version: Optional[int]
  expires_at: datetime
  session_id: Optional[str] = None
  admin_of: Optional[str] = None     # set only by the admin routes, see for_admin

  @classmethod
  def create(cls, user: dict, ttl_hours: float) -> "MediaSigner":
    return cls(str(user["id"]), user.get("token_version"), datetime.now(timezone.utc) + timedelta(hours=ttl_hours),
               user.get("session_id"))

  @classmethod
  def for_admin(cls, admin: dict, owner_id: str, ttl_minutes: float) -> "MediaSigner":
    """Addresses of ANOTHER account's files. Only routers/admin_user_content.py calls this."""
    return cls(str(admin["id"]), admin.get("token_version"),
               datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes), admin.get("session_id"), str(owner_id))

  def url(self, kind: str, resource_id: str, url_path: str) -> str:
    token = _encode(self.user_id, kind, resource_id, self.token_version, self.expires_at, self.session_id, self.admin_of)
    return f"{url_path}?token={token}"

  def render_thumbnail(self, render_id: str) -> str:
    return self.url(KIND_RENDER_THUMBNAIL, render_id, f"/montage/videos/{render_id}/thumbnail")

  def job_thumbnail(self, job_id: str) -> str:
    return self.url(KIND_JOB_THUMBNAIL, job_id, f"/jobs/{job_id}/thumbnail")

  def filmstrip(self, source_id: str) -> str:
    return self.url(KIND_FILMSTRIP, source_id, f"/clipper/sources/{source_id}/filmstrip/image")

  def moment_thumbnail(self, moment_id: str) -> str:
    return self.url(KIND_MOMENT_THUMBNAIL, moment_id, f"/clipper/moments/{moment_id}/thumbnail")


async def signer_for(user: dict) -> MediaSigner:
  """A signer for the current user; the lifetime is the `storage_media_url_ttl_hours` setting."""
  from .storage.settings import load_policy
  return MediaSigner.create(user, (await load_policy()).media_url_ttl_hours)


def verify_media_token(token: str, kind: str, resource_id: str) -> Optional[dict]:
  """The claims if the token is valid, unexpired, of the right type and for THIS resource; else None
  (a session JWT or a share link is refused)."""
  try:
    claims = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
  except Exception:
    return None
  if claims.get("type") != MEDIA_TOKEN_TYPE or claims.get("kind") != kind or claims.get("res") != str(resource_id):
    return None
  return claims if claims.get("sub") else None


def media_url_response(url_path: str, token: str, expires_at: datetime) -> dict:
  return {"url": f"{url_path}?token={token}", "expires_at": expires_at.isoformat()}


def authorize_media_token(token: str, kind: str, resource_id: str, owner_id: str, user: Optional[dict]) -> dict:
  """Checks the token against the resource and its owner. `user`: the account named by the token,
  reloaded so that revoking an account or session also kills issued URLs. Raises 403 otherwise."""
  claims = verify_media_token(token, kind, resource_id)
  denied = HTTPException(status_code=403, detail="Lien de lecture invalide ou expiré.")
  if claims is None or user is None or str(user["id"]) != claims["sub"]:
    raise denied
  if claims.get("tv") is not None and user.get("token_version") != claims["tv"]:
    raise denied
  if claims.get("adm"):
    # Issued by an admin route: the holder must STILL be an administrator, for that very account.
    if not user.get("is_admin") or claims.get("own") != str(owner_id):
      raise denied
  elif str(owner_id) != claims["sub"]:
    raise denied            # without the admin mark, a token only opens its holder's resources
  return claims


def is_admin_view(token: Optional[str]) -> bool:
  """For an ALREADY AUTHORIZED token: an administrator reading someone else's file."""
  if not token:
    return False
  try:
    claims = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
  except Exception:
    return False
  return bool(claims.get("adm")) and claims.get("own") != claims.get("sub")


async def load_token_user(token: str) -> Optional[dict]:
  """The account named by a token, without validating it (authorize_media_token does)."""
  try:
    claims = jwt.get_unverified_claims(token)       # only to know whom and which session to load
    sub, session_id = claims.get("sub"), claims.get("sid")
  except Exception:
    return None
  if not sub:
    return None
  if session_id:
    open_session = await fetch_one(
      "SELECT 1 AS ok FROM orphee_sessions WHERE id::text = %s AND user_id::text = %s AND revoked_at IS NULL "
      "AND expires_at > now()", (str(session_id), str(sub)))
    if open_session is None:
      return None                                   # that device was signed out
  return await fetch_one("SELECT * FROM orphee_users WHERE id = %s", (sub,))
