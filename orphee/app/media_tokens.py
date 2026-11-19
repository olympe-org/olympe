"""URLs signées de lecture vidéo (`<video src>` ne sait pas envoyer d'en-tête
Authorization). Le jeton est lié à l'utilisateur ET à la ressource (type + id),
expire après `storage_media_url_ttl_hours` (réglable par l'admin) et ne sert
qu'à lire : il n'ouvre aucun autre endpoint. Les lectures par ce jeton
acceptent les requêtes Range (206) et comptent comme un accès."""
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


def create_media_token(user_id: str, kind: str, resource_id: str, ttl_hours: float, token_version: Optional[int] = None) -> tuple[str, datetime]:
  expires_at = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
  token = jwt.encode(
    {"type": MEDIA_TOKEN_TYPE, "sub": str(user_id), "kind": kind, "res": str(resource_id), "tv": token_version, "exp": expires_at},
    JWT_SECRET, algorithm="HS256",
  )
  return token, expires_at


def verify_media_token(token: str, kind: str, resource_id: str) -> Optional[dict]:
  """Les claims si le jeton est valide, non expiré, du bon type ET pour CETTE
  ressource ; None sinon (un jeton d'une autre ressource ou d'un autre usage — JWT de
  session, lien de partage — est refusé)."""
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
  """Vérifie le jeton contre la ressource et son propriétaire. `user` : le
  compte désigné par le jeton (rechargé, pour que la révocation d'un compte
  ou d'une session coupe aussi les URLs déjà émises). Lève 403 sinon."""
  claims = verify_media_token(token, kind, resource_id)
  denied = HTTPException(status_code=403, detail="Lien de lecture invalide ou expiré.")
  if claims is None or user is None or str(user["id"]) != claims["sub"]:
    raise denied
  if claims.get("tv") is not None and user.get("token_version") != claims["tv"]:
    raise denied
  if str(owner_id) != claims["sub"] and not user.get("is_admin"):
    raise denied
  return claims


async def load_token_user(token: str) -> Optional[dict]:
  """Le compte désigné par un jeton (sans en vérifier la validité : c'est le
  rôle d'authorize_media_token, qui compare ensuite)."""
  try:
    sub = jwt.get_unverified_claims(token).get("sub")
  except Exception:
    return None
  return await fetch_one("SELECT * FROM orphee_users WHERE id = %s", (sub,)) if sub else None
