"""The signed-in user's account: profile, password, e-mail, devices, data, credits, statistics.
Public routes of the same domain: access requests, forgotten password, e-mail confirmation.

Every error uses the catalogue body `{code, message, action?}` (orphee/docs/error_catalogue.md)."""
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse

from .. import config, media_tokens, pg
from ..account import credits, deletion, emails, stats, store
from ..account import export as data_export
from ..media_access import missing_resource
from ..storage import paths
from ..auth import create_token, hash_password, require_auth, verify_password
from ..http_errors import api_error
from .admin import require_admin
from ..account.schemas import AccessRequestBody, AccessRequestOut, ActivityOut, AdminAccessRequests, ConfirmBody, DataExportBody, DeleteBody, DownloadUrlOut, EmailBody, ExportState, ForgotBody, MessageOut, MovementsOut, PasswordBody, ProfileBody, ProfileOut, ResetBody, SessionsOut, StatsOut, TokenOut

router = APIRouter()          # mounted on /me
public = APIRouter()          # mounted at the root: no authentication

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
BCRYPT_MAX_BYTES = 72


def clean_email(value: str, code: str = "EMAIL_INVALID") -> str:
  email = (value or "").strip()
  if len(email) > 254 or not _EMAIL.match(email):
    raise api_error(422, code, "Cette adresse mail n'est pas valide.", action="Vérifie l'adresse.")
  return email


def check_new_password(password: str) -> None:
  if len(password) < config.PASSWORD_MIN_LENGTH or len(password.encode()) > BCRYPT_MAX_BYTES:
    raise api_error(422, "PASSWORD_TOO_WEAK",
                    f"Le mot de passe doit faire au moins {config.PASSWORD_MIN_LENGTH} caractères "
                    f"(et {BCRYPT_MAX_BYTES} octets au plus).", min_length=config.PASSWORD_MIN_LENGTH)


def check_current_password(user: dict, password: str) -> None:
  # 403 and not 401: a wrong password must not make the front think the session ended.
  if not verify_password(password, user["password_hash"]):
    raise api_error(403, "PASSWORD_INCORRECT", "Mot de passe incorrect.")


async def _limit(request: Request, kind: str, limit: int) -> None:
  client = request.client.host if request.client else None
  if await store.hit_rate_limit(store.client_bucket(kind, client), limit):
    raise api_error(429, "RATE_LIMITED", "Trop de tentatives. Réessaie dans une heure.")


def _invalid_link():
  return api_error(404, "ACCOUNT_LINK_INVALID", "Ce lien n'est plus valable (déjà utilisé ou expiré).",
                   action="Refais une demande.")


# ── Public: access, forgotten password, e-mail confirmation ──────────────────

_RUNS_WHEN_CLICKED = re.compile(r"(javascript|data|vbscript|file):", re.IGNORECASE)


@public.post("/access-requests", status_code=201, response_model=AccessRequestOut)
async def request_access(body: AccessRequestBody, request: Request):
  """Asks for an account (Vexia is on invitation). `409 ACCESS_ALREADY_REQUESTED`, `422 ACCESS_EMAIL_INVALID`."""
  await _limit(request, "access", config.ACCESS_REQUEST_LIMIT_PER_HOUR)
  email = clean_email(body.email, "ACCESS_EMAIL_INVALID")
  link = (body.link or "").strip()
  if _RUNS_WHEN_CLICKED.match(re.sub(r"[\x00-\x20]", "", link)):
    raise api_error(422, "ACCESS_LINK_INVALID", "Ce lien n'est pas accepté. Colle une adresse en https://, ou un pseudo.")
  row = await store.add_access_request(email, link or None)
  if row is None:
    raise api_error(409, "ACCESS_ALREADY_REQUESTED", "Une demande existe déjà pour cette adresse.")
  return row


@public.get("/admin/access-requests", response_model=AdminAccessRequests, tags=["admin"])
async def list_access_requests(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                               _: dict = Depends(require_admin)):
  rows, total = await store.list_access_requests(limit, offset)
  return {"total": total, "items": [{**r, "id": str(r["id"])} for r in rows]}


@public.delete("/admin/access-requests/{request_id}", status_code=204, tags=["admin"])
async def delete_access_request(request_id: str, _: dict = Depends(require_admin)):
  """Deletes one access request, at any time (accepted or not). `404 ACCESS_REQUEST_NOT_FOUND`.
  The account created from it, if any, is not touched."""
  if not await store.delete_access_request(request_id):
    raise api_error(404, "ACCESS_REQUEST_NOT_FOUND", "Cette demande n'existe pas (ou plus).")
  return Response(status_code=204)


async def _send_reset_links(email: str) -> None:
  for user in await store.users_by_email(email):
    if await store.hit_rate_limit(f"reset-account:{user['id']}", config.PASSWORD_RESET_LIMIT_PER_HOUR):
      continue
    token = await store.create_link_token(str(user["id"]), "password_reset", config.PASSWORD_RESET_TTL_MINUTES)
    await emails.send_password_reset(
      user["email"], user["username"], f"{config.APP_URL}{config.PASSWORD_RESET_PATH}?token={token}",
      config.PASSWORD_RESET_TTL_MINUTES)


@public.post("/auth/password/forgot", status_code=202, response_model=MessageOut)
async def forgot_password(body: ForgotBody, request: Request, background: BackgroundTasks):
  """The same answer whether the address exists or not; the lookup and the mail happen after it."""
  await _limit(request, "forgot", config.PASSWORD_RESET_LIMIT_PER_HOUR)
  background.add_task(_send_reset_links, clean_email(body.email))
  return {"message": "Si un compte utilise cette adresse, un lien vient d'être envoyé."}


@public.post("/auth/password/reset", response_model=MessageOut)
async def reset_password(body: ResetBody, request: Request):
  await _limit(request, "reset", config.PASSWORD_RESET_LIMIT_PER_HOUR * 4)
  check_new_password(body.new_password)
  async with pg.transaction() as conn:
    row = await store.consume_link_token(conn, body.token, "password_reset")
    if row is None:
      raise _invalid_link()
    await conn.execute("UPDATE orphee_users SET password_hash = %s, password_changed_at = now() WHERE id = %s",
                       (hash_password(body.new_password), row["user_id"]))
    await store.end_all_sessions(conn, str(row["user_id"]))
  return {"message": "Mot de passe changé. Connecte-toi avec le nouveau."}


@public.post("/auth/email/confirm", response_model=MessageOut)
async def confirm_email(body: ConfirmBody):
  async with pg.transaction() as conn:
    row = await store.consume_link_token(conn, body.token, "email_change")
    if row is None:
      raise _invalid_link()
    taken = await (await conn.execute(
      "SELECT 1 FROM orphee_users WHERE lower(email) = lower(%s) AND id <> %s", (row["new_email"], row["user_id"]))).fetchone()
    if taken:
      raise api_error(409, "EMAIL_ALREADY_USED", "Cette adresse est déjà utilisée par un autre compte.")
    await conn.execute("UPDATE orphee_users SET email = %s WHERE id = %s", (row["new_email"], row["user_id"]))
  return {"message": "Adresse mail confirmée."}


# ── Profile, password, e-mail ────────────────────────────────────────────────

def _profile(user: dict) -> dict:
  return {"username": user["username"], "display_name": user.get("display_name"), "email": user.get("email"),
          "password_changed_at": user.get("password_changed_at")}


@router.get("/profile", response_model=ProfileOut)
async def get_profile(user: dict = Depends(require_auth)):
  return _profile(user)


@router.patch("/profile", response_model=ProfileOut)
async def patch_profile(body: ProfileBody, user: dict = Depends(require_auth)):
  """`display_name`: shown instead of the identifier; empty or null goes back to none."""
  if "display_name" not in body.model_fields_set:
    return _profile(user)
  name = " ".join((body.display_name or "").split()) or None
  await pg.fetch_one("UPDATE orphee_users SET display_name = %s WHERE id = %s RETURNING id", (name, str(user["id"])))
  return _profile({**user, "display_name": name})


@router.post("/email", status_code=202, response_model=MessageOut)
async def change_email(body: EmailBody, user: dict = Depends(require_auth)):
  """Sends a confirmation link to the NEW address; the address only changes once it is opened."""
  check_current_password(user, body.password)
  email = clean_email(body.email)
  if await store.hit_rate_limit(f"email-change:{user['id']}", config.PASSWORD_RESET_LIMIT_PER_HOUR):
    raise api_error(429, "RATE_LIMITED", "Trop de demandes. Réessaie dans une heure.")
  token = await store.create_link_token(str(user["id"]), "email_change", config.EMAIL_CHANGE_TTL_MINUTES, email)
  await emails.send_email_confirmation(
    email, user["username"], f"{config.APP_URL}{config.EMAIL_CONFIRM_PATH}?token={token}", config.EMAIL_CHANGE_TTL_MINUTES)
  return {"message": "Un lien de confirmation a été envoyé à la nouvelle adresse."}


@router.post("/password", response_model=TokenOut)
async def change_password(body: PasswordBody, request: Request, user: dict = Depends(require_auth)):
  """Changes the password and signs every OTHER device out. The answer carries the new token of this one."""
  check_current_password(user, body.current_password)
  check_new_password(body.new_password)
  async with pg.transaction() as conn:
    await conn.execute("UPDATE orphee_users SET password_hash = %s, password_changed_at = now() WHERE id = %s",
                       (hash_password(body.new_password), str(user["id"])))
    version = await store.end_all_sessions(conn, str(user["id"]))
  session = await store.create_session(str(user["id"]), request.headers.get("user-agent"), config.JWT_EXPIRE_HOURS)
  return {"access_token": create_token(str(user["id"]), user["username"], version, session), "token_type": "bearer"}


# ── Devices ──────────────────────────────────────────────────────────────────

@router.get("/sessions", response_model=SessionsOut)
async def get_sessions(user: dict = Depends(require_auth)):
  rows = await store.list_sessions(str(user["id"]))
  items = [{**r, "id": str(r["id"]), "current": str(r["id"]) == user.get("session_id")} for r in rows]
  return {"items": items, "current_listed": any(i["current"] for i in items)}


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(session_id: uuid.UUID, user: dict = Depends(require_auth)):
  if not await store.revoke_session(str(user["id"]), str(session_id)):
    raise api_error(404, "SESSION_NOT_FOUND", "Appareil introuvable.")
  return Response(status_code=204)


@router.delete("/sessions", status_code=204)
async def delete_all_sessions(user: dict = Depends(require_auth)):
  """Signs EVERY device out, this one included."""
  async with pg.transaction() as conn:
    await store.end_all_sessions(conn, str(user["id"]))
  return Response(status_code=204)


# ── My data ──────────────────────────────────────────────────────────────────

@router.get("/data-export", response_model=ExportState)
async def get_data_export(user: dict = Depends(require_auth)):
  """My latest request: `queued`, `preparing`, `ready`, `failed` or `expired` (null: never asked)."""
  return {"request": data_export.view(await data_export.latest(str(user["id"])))}


def _require_session(user: dict) -> None:
  if not user.get("session_id"):
    raise api_error(409, "SESSION_REQUIRED", "Reconnecte-toi pour continuer.",
                    action="Cette action demande une connexion récente.")


@router.post("/data-export", status_code=202, response_model=ExportState)
async def request_data_export(body: DataExportBody, user: dict = Depends(require_auth)):
  """Asks for the archive of my data (needs the current password). It is prepared in the background;
  a mail tells the account's address about the request, another one when it is ready."""
  _require_session(user)
  if await store.hit_rate_limit(f"export-password:{user['id']}", config.DATA_EXPORT_PASSWORD_TRIES_PER_HOUR):
    raise api_error(429, "RATE_LIMITED", "Trop de tentatives. Réessaie dans une heure.")
  check_current_password(user, body.password)
  try:
    row = await data_export.request(user)
  except data_export.Refused as e:
    raise api_error(e.status, e.code, e.message, **e.extra)
  return {"request": data_export.view(row)}


@router.post("/data-export/download-url", response_model=DownloadUrlOut)
async def data_export_download_url(user: dict = Depends(require_auth)):
  """A short signed address of MY ready archive, tied to this session. Signing the device out ends it."""
  _require_session(user)
  row = await data_export.latest(str(user["id"]))
  if row is None:
    raise api_error(404, "DATA_EXPORT_NOT_FOUND", "Aucune archive demandée.")
  if row["status"] == data_export.EXPIRED:
    raise api_error(410, "DATA_EXPORT_EXPIRED", "Cette archive a expiré.", action="Refais une demande.")
  if row["status"] != data_export.READY:
    raise api_error(409, "DATA_EXPORT_NOT_READY", "L'archive n'est pas disponible.", export_status=row["status"])
  export_id = str(row["id"])
  token, expires_at = media_tokens.create_media_token(
    str(user["id"]), media_tokens.KIND_DATA_EXPORT, export_id, config.DATA_EXPORT_URL_TTL_MINUTES / 60,
    user.get("token_version"), user["session_id"])
  await data_export.log(export_id, str(user["id"]), "download_url")
  return {"url": f"/me/data-export/{export_id}/file?token={token}", "expires_at": expires_at}


@router.get("/data-export/{export_id}/file", response_class=FileResponse,
            responses={200: {"content": {"application/zip": {}}}})
async def download_data_export(export_id: uuid.UUID, token: str = Query(..., min_length=1)):
  """The ZIP, through the address given by `download-url` only. No administrator access."""
  export_id = str(export_id)
  row = await pg.fetch_one("SELECT * FROM orphee_data_exports WHERE id = %s", (export_id,))
  if row is None:
    raise missing_resource(token, media_tokens.KIND_DATA_EXPORT, export_id, "Archive introuvable.")
  claims = media_tokens.authorize_media_token(
    token, media_tokens.KIND_DATA_EXPORT, export_id, row["user_id"], await media_tokens.load_token_user(token))
  if claims.get("adm") or not claims.get("sid"):
    raise HTTPException(status_code=403, detail="Lien de lecture invalide ou expiré.")
  row = await data_export.refresh(row)
  path = paths.export_path(str(row["user_id"]), export_id)
  if row["status"] != data_export.READY or not os.path.isfile(path):
    raise api_error(410, "DATA_EXPORT_EXPIRED", "Cette archive n'est plus disponible.", action="Refais une demande.")
  await data_export.log(export_id, str(row["user_id"]), "downloaded")
  return FileResponse(path, media_type="application/zip",
                      filename=f"mes-donnees-{row['ready_at']:%Y-%m-%d}.zip", headers={"Cache-Control": "no-store"})


@router.delete("/account", status_code=204)
async def delete_my_account(body: DeleteBody, user: dict = Depends(require_auth)):
  """Immediate and irreversible: the account, its videos and files, projects and history. Needs the
  password. Only anonymous monthly statistics and the proof of the deletion remain."""
  check_current_password(user, body.password)
  if user["is_admin"]:
    raise api_error(409, "ACCOUNT_DELETION_REFUSED", "Un compte administrateur ne se supprime pas depuis cette page.")
  try:
    await deletion.delete_account(str(user["id"]))
  except deletion.AccountNotFound:
    pass                                          # already erased
  except deletion.AccountBusy:
    raise api_error(409, "ACCOUNT_BUSY", "Des tâches sont en cours ou en attente sur ce compte.",
                    action="Attends leur fin ou annule-les, puis recommence.")
  return Response(status_code=204)


# ── Credits and statistics ───────────────────────────────────────────────────

@router.get("/credits/history", response_model=MovementsOut)
async def credit_history(limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
                         user: dict = Depends(require_auth)):
  rows, total = await credits.list_movements(str(user["id"]), limit, offset)
  return {"total": total, "items": [credits.movement_view(r) for r in rows]}


@router.get("/credits/history.csv", response_class=Response,
            responses={200: {"content": {"text/csv": {}}, "description": "CSV, UTF-8 with BOM, ';' separator"}})
async def credit_history_csv(user: dict = Depends(require_auth)):
  rows, _ = await credits.list_movements(str(user["id"]), None)
  return Response(credits.to_csv(rows), media_type="text/csv; charset=utf-8",
                  headers={"Content-Disposition": 'attachment; filename="credits.csv"'})


@router.get("/stats", response_model=StatsOut)
async def get_stats(period: Literal["all", "30d"] = Query("all"), user: dict = Depends(require_auth)):
  """`all` (since the beginning) or the last 30 days. `storage` is always what is on the server now."""
  return await stats.summary(str(user["id"]), period, datetime.now(timezone.utc))


@router.get("/stats/activity", response_model=ActivityOut)
async def get_activity(days: Literal["7", "30", "90"] = Query("30"), user: dict = Depends(require_auth)):
  count = int(days)
  return {"days": count, "timezone": stats.TIMEZONE,
          "series": await stats.activity(str(user["id"]), count, datetime.now(timezone.utc))}
