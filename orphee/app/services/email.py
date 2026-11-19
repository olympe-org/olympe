import asyncio
import html
import os
from datetime import datetime, timedelta, timezone

import psycopg
import resend
from jose import jwt
from psycopg.rows import dict_row

from ..config import API_URL, APP_URL, DATABASE_URL, JWT_SECRET, RESEND_API_KEY, RESEND_FROM

_DL_TOKEN_HOURS = 48
_TMPL_DIR = os.path.join(os.path.dirname(__file__), "templates")


def _load_template(name: str, **kwargs) -> str:
  with open(os.path.join(_TMPL_DIR, name), encoding="utf-8") as f:
    out = f.read()
  for key, value in kwargs.items():
    out = out.replace(f"{{{{{key}}}}}", html.escape(str(value)))
  return out


def create_download_token(job_id: str) -> str:
  expire = datetime.now(timezone.utc) + timedelta(hours=_DL_TOKEN_HOURS)
  return jwt.encode(
    {"job_id": job_id, "exp": expire, "type": "dl"},
    JWT_SECRET,
    algorithm="HS256",
  )


def build_share_link(job_id: str) -> tuple[str, datetime]:
  """Génère un lien de partage/lecture pour ce job (valable _DL_TOKEN_HOURS).

  Utilisé à la fois par l'email "vidéo prête" et par l'endpoint de partage —
  même mécanisme, même durée, pour que les deux restent cohérents.
  """
  expire = datetime.now(timezone.utc) + timedelta(hours=_DL_TOKEN_HOURS)
  token = create_download_token(job_id)
  # Pointe sur vexia.studio (page produit), pas directement sur l'API :
  # la page se charge elle-même d'appeler orphee.olympe.center avec ce token.
  url = f"{APP_URL}/jobs/{job_id}/download?token={token}"
  return url, expire


def verify_download_token(token: str) -> str | None:
  try:
    payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    if payload.get("type") != "dl":
      return None
    return payload.get("job_id")
  except Exception:
    return None


async def _get_user_email(user_id: str) -> str | None:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT email FROM orphee_users WHERE id = %s", (user_id,))
      row = await cur.fetchone()
  return row["email"] if row and row.get("email") else None


async def _get_admin_emails() -> list[str]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT email FROM orphee_users WHERE is_admin = TRUE AND email IS NOT NULL")
      rows = await cur.fetchall()
  return [r["email"] for r in rows]


def _fmt_duration(seconds: int) -> str:
  if seconds < 60:
    return f"{seconds}s"
  m, s = divmod(seconds, 60)
  return f"{m}m {s:02d}s" if s else f"{m}m"


def _fmt_size(size_bytes: int | None) -> str:
  if not size_bytes:
    return ""
  if size_bytes < 1024:
    return f"{size_bytes} o"
  if size_bytes < 1024 ** 2:
    return f"{size_bytes / 1024:.1f} Ko"
  if size_bytes < 1024 ** 3:
    return f"{size_bytes / 1024 ** 2:.1f} Mo"
  return f"{size_bytes / 1024 ** 3:.2f} Go"


async def send_video_ready(
  user_id: str, job_id: str, job_title: str, duration: int,
  file_size: int | None = None, clip_count: int = 0, template: str = "",
) -> None:
  if not RESEND_API_KEY:
    return

  email = await _get_user_email(user_id)
  if not email:
    return

  download_url, _ = build_share_link(job_id)
  html = _load_template("video_ready.html",
    job_title=job_title,
    duration=_fmt_duration(duration),
    download_url=download_url,
    app_url=APP_URL,
    job_id=job_id,
    file_size=_fmt_size(file_size),
    clip_count=clip_count,
    template=template,
  )

  resend.api_key = RESEND_API_KEY
  await asyncio.to_thread(
    resend.Emails.send,
    {
      "from": RESEND_FROM,
      "to": [email],
      "subject": f"🎬 Ta vidéo « {job_title} » est prête",
      "html": html,
    },
  )


async def send_video_failed(
  user_id: str, job_id: str, job_title: str, error: str,
  clip_count: int = 0, template: str = "",
) -> None:
  if not RESEND_API_KEY:
    return

  email = await _get_user_email(user_id)
  if not email:
    return

  error_display = (error[:200] + "…") if len(error) > 200 else error
  html = _load_template("video_failed.html",
    job_title=job_title,
    error=error_display,
    app_url=APP_URL,
    job_id=job_id,
    clip_count=clip_count,
    template=template,
  )

  resend.api_key = RESEND_API_KEY
  await asyncio.to_thread(
    resend.Emails.send,
    {
      "from": RESEND_FROM,
      "to": [email],
      "subject": f"⚠️ Le rendu de « {job_title} » a échoué",
      "html": html,
    },
  )


async def send_video_cancelled(user_id: str, job_id: str, job_title: str) -> None:
  """Notifie le propriétaire du job quand un admin annule son rendu à sa place."""
  if not RESEND_API_KEY:
    return

  email = await _get_user_email(user_id)
  if not email:
    return

  html = _load_template("video_cancelled.html",
    job_title=job_title,
    app_url=APP_URL,
    job_id=job_id,
  )

  resend.api_key = RESEND_API_KEY
  await asyncio.to_thread(
    resend.Emails.send,
    {
      "from": RESEND_FROM,
      "to": [email],
      "subject": f"🛑 Le rendu de « {job_title} » a été annulé",
      "html": html,
    },
  )


# ── Clipper IA ──────────────────────────────────────────────────────────────
# Gabarit simple en attendant une mise en forme alignée sur les templates
# ci-dessus (video_ready.html etc.) — même mécanisme (Resend, _get_user_email),
# juste pas encore la même déco.

def _clipper_wrap(title: str, body_html: str) -> str:
  return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8" /></head>
<body style="font-family:sans-serif;background:#0b0b0f;color:#eee;padding:24px;">
  <h2 style="color:#fff;">{html.escape(title)}</h2>
  {body_html}
  <p style="margin-top:24px;"><a href="{APP_URL}" style="color:#8ab4ff;">{APP_URL}</a></p>
</body></html>"""


async def send_clipper_moments_ready(user_id: str, source_id: str, source_title: str, moments: list[dict]) -> None:
  if not RESEND_API_KEY:
    return
  email_addr = await _get_user_email(user_id)
  if not email_addr:
    return

  # display_* (langue du site), jamais publish_* — les mails utilisent
  # toujours la langue d'affichage, pas celle de publication (brief qualité
  # point 4, 2026-11-17).
  items = "".join(
    f"<li><strong>{html.escape(m['display_title'])}</strong> — {html.escape(m.get('display_description') or '')}</li>"
    for m in moments
  )
  body = f"""<p>{len(moments)} moment(s) détecté(s) dans « {html.escape(source_title or '')} ».</p>
  <ul>{items}</ul>
  <p>Rends-toi sur l'app pour choisir ceux à monter en shorts.</p>"""

  resend.api_key = RESEND_API_KEY
  await asyncio.to_thread(
    resend.Emails.send,
    {
      "from": RESEND_FROM,
      "to": [email_addr],
      "subject": f"🎬 {len(moments)} moments prêts pour « {source_title or source_id}  »",
      "html": _clipper_wrap("Tes moments sont prêts", body),
    },
  )


async def send_clipper_analysis_failed(user_id: str, source_id: str, source_title: str, error: str) -> None:
  if not RESEND_API_KEY:
    return
  email_addr = await _get_user_email(user_id)
  if not email_addr:
    return

  error_display = (error[:200] + "…") if len(error) > 200 else error
  body = f"<p>L'analyse de « {html.escape(source_title or source_id)} » a échoué :</p><p>{html.escape(error_display)}</p>"

  resend.api_key = RESEND_API_KEY
  await asyncio.to_thread(
    resend.Emails.send,
    {
      "from": RESEND_FROM,
      "to": [email_addr],
      "subject": f"⚠️ L'analyse de « {source_title or source_id} » a échoué",
      "html": _clipper_wrap("L'analyse a échoué", body),
    },
  )


async def send_pi_circuit_breaker_alert(resource_name: str, open_seconds: float) -> None:
  """Alerte admin unique à l'OUVERTURE du disjoncteur (brief phase B, tâche
  2, 2026-11-18) — la déduplication (un seul mail par ouverture, pas un par
  tâche repoussée) est déjà assurée par l'appelant via
  task_queue.circuit_breaker_should_alert avant d'appeler cette fonction."""
  if not RESEND_API_KEY:
    return
  admin_emails = await _get_admin_emails()
  if not admin_emails:
    return

  body = (
    f"<p>Le disjoncteur « {html.escape(resource_name)} » vient de s'ouvrir après des échecs "
    f"consécutifs (403/429/connexion refusée/timeout SOCKS) : les tâches concernées sont "
    f"remises en file sans consommer de tentative pendant {int(open_seconds)}s, puis une seule "
    f"tâche sonde sera retentée avant fermeture.</p>"
  )

  resend.api_key = RESEND_API_KEY
  await asyncio.to_thread(
    resend.Emails.send,
    {
      "from": RESEND_FROM,
      "to": admin_emails,
      "subject": f"🚨 Disjoncteur ouvert — {resource_name}",
      "html": _clipper_wrap("Disjoncteur ouvert", body),
    },
  )


async def send_budget_cap_alert(resource_name: str) -> None:
  """Alerte admin à l'atteinte d'un plafond budgétaire IA (brief phase B,
  tâche 3, 2026-11-18) — déduplication déjà assurée par l'appelant via
  task_queue.circuit_breaker_should_alert avant d'appeler cette fonction.
  Les tâches déjà lancées continuent, seules les NOUVELLES sont refusées."""
  if not RESEND_API_KEY:
    return
  admin_emails = await _get_admin_emails()
  if not admin_emails:
    return

  period = "journalier" if "daily" in resource_name else "mensuel"
  body = (
    f"<p>Le plafond budgétaire {period} de l'IA (Gemini/Whisper/verify) est atteint : "
    f"les nouvelles analyses sont refusées jusqu'à la réinitialisation naturelle de la période. "
    f"Les analyses déjà lancées se terminent normalement.</p>"
  )

  resend.api_key = RESEND_API_KEY
  await asyncio.to_thread(
    resend.Emails.send,
    {
      "from": RESEND_FROM,
      "to": admin_emails,
      "subject": f"🚨 Plafond budgétaire {period} atteint",
      "html": _clipper_wrap("Plafond budgétaire atteint", body),
    },
  )


async def send_gemini_quota_alert() -> None:
  """Alerte admin unique tant que le solde Gemini n'est pas rechargé (voir
  clipper_store.gemini_alert_already_sent / set_gemini_alert_sent)."""
  if not RESEND_API_KEY:
    return
  admin_emails = await _get_admin_emails()
  if not admin_emails:
    return

  body = "<p>Le solde prépayé Gemini semble épuisé (erreur 402) : le clipper IA est indisponible pour tous les comptes jusqu'au rechargement.</p>"

  resend.api_key = RESEND_API_KEY
  await asyncio.to_thread(
    resend.Emails.send,
    {
      "from": RESEND_FROM,
      "to": admin_emails,
      "subject": "🚨 Solde Gemini épuisé — clipper IA indisponible",
      "html": _clipper_wrap("Solde Gemini épuisé", body),
    },
  )


# ── Montage : un seul mail par lot de rendus ────────────────────────────────

def build_montage_file_link(render_id: str) -> tuple[str, datetime]:
  """Lien direct (lecture/téléchargement) vers la vidéo d'un rendu, valable
  _DL_TOKEN_HOURS — même jeton signé que les liens de partage des jobs."""
  expire = datetime.now(timezone.utc) + timedelta(hours=_DL_TOKEN_HOURS)
  return f"{API_URL}/montage/videos/{render_id}/file?token={create_download_token(render_id)}", expire


def montage_batch_email_html(batch_title: str, renders: list[dict]) -> str:
  """Corps du mail de fin de lot (fonction pure, testable)."""
  done = [r for r in renders if r["status"] == "done"]
  failed = [r for r in renders if r["status"] != "done"]
  parts = [f"<p>{len(done)} vidéo(s) prête(s) sur {len(renders)}.</p>"]
  if done:
    items = "".join(
      f'<li><a href="{html.escape(build_montage_file_link(str(r["id"]))[0])}" style="color:#8ab4ff;">'
      f'{html.escape(r.get("title") or "Vidéo")}</a> — {_fmt_duration(int(float(r.get("duration_seconds") or 0)))}</li>'
      for r in done
    )
    parts.append(f"<h3>Prêtes</h3><ul>{items}</ul><p>Liens valables {_DL_TOKEN_HOURS} h ; tes vidéos restent dans « Mes vidéos ».</p>")
  if failed:
    items = "".join(
      f"<li><strong>{html.escape(r.get('title') or 'Rendu')}</strong> — "
      f"{'annulé' if r['status'] == 'cancelled' else html.escape(r.get('error') or 'échec')}"
      f"{(' — ' + html.escape(r['error_action'])) if r.get('error_action') else ''}</li>"
      for r in failed
    )
    parts.append(f"<h3>Non terminées</h3><ul>{items}</ul><p>Tu peux relancer chacune seule depuis l'app.</p>")
  return _clipper_wrap(f"Tes vidéos « {batch_title} »", "".join(parts))


async def send_montage_batch_report(user_id: str, batch_title: str, renders: list[dict]) -> None:
  if not RESEND_API_KEY:
    return
  email_addr = await _get_user_email(user_id)
  if not email_addr:
    return
  done = sum(1 for r in renders if r["status"] == "done")
  resend.api_key = RESEND_API_KEY
  await asyncio.to_thread(
    resend.Emails.send,
    {
      "from": RESEND_FROM,
      "to": [email_addr],
      "subject": f"🎬 {done}/{len(renders)} vidéo(s) prête(s) — {batch_title}",
      "html": montage_batch_email_html(batch_title, renders),
    },
  )


# ── Stockage : rétention des vidéos ─────────────────────────────────────────

def _fmt_date_fr(value: datetime) -> str:
  return value.astimezone(timezone.utc).strftime("%d/%m/%Y")


def render_expiry_notice_email_html(renders: list[dict]) -> str:
  """Corps du mail « vidéos bientôt retirées du serveur » (fonction pure)."""
  items = "".join(
    f"<li><strong>{html.escape(r.get('title') or 'Vidéo')}</strong> — "
    f"retirée du serveur le {_fmt_date_fr(r['expires_at'])}</li>"
    for r in renders
  )
  body = (
    f"<p>{'Cette vidéo sera retirée' if len(renders) == 1 else 'Ces vidéos seront retirées'} du serveur dans quelques jours :</p>"
    f"<ul>{items}</ul>"
    "<p>Télécharge-les d'ici là si tu veux les garder. Elles restent dans « Mes vidéos » avec leur scène, "
    "et tu peux les <strong>régénérer à tout moment</strong> depuis l'app.</p>"
  )
  return _clipper_wrap("Tes vidéos vont être retirées du serveur", body)


async def send_render_expiry_notice(user_id: str, renders: list[dict]) -> None:
  if not RESEND_API_KEY or not renders:
    return
  email_addr = await _get_user_email(user_id)
  if not email_addr:
    return
  resend.api_key = RESEND_API_KEY
  await asyncio.to_thread(
    resend.Emails.send,
    {
      "from": RESEND_FROM,
      "to": [email_addr],
      "subject": f"⏳ {len(renders)} vidéo(s) bientôt retirée(s) du serveur",
      "html": render_expiry_notice_email_html(renders),
    },
  )


def render_eviction_email_html(count: int) -> str:
  body = (
    f"<p>{count} ancienne(s) vidéo(s) {'a été retirée' if count == 1 else 'ont été retirées'} du serveur pour faire de la place, "
    "<strong>régénérable(s) à tout moment</strong>.</p>"
    "<p>Elles restent dans « Mes vidéos » avec leur scène : un clic sur « Régénérer » relance le rendu.</p>"
  )
  return _clipper_wrap("Anciennes vidéos retirées du serveur", body)


async def send_render_eviction_notice(user_id: str, count: int) -> None:
  if not RESEND_API_KEY or count <= 0:
    return
  email_addr = await _get_user_email(user_id)
  if not email_addr:
    return
  resend.api_key = RESEND_API_KEY
  await asyncio.to_thread(
    resend.Emails.send,
    {
      "from": RESEND_FROM,
      "to": [email_addr],
      "subject": f"📦 {count} ancienne(s) vidéo(s) retirée(s) du serveur — régénérables à tout moment",
      "html": render_eviction_email_html(count),
    },
  )


async def send_storage_alert(percent_used: float, free_bytes: int) -> None:
  """Alerte admin : disque trop plein, les nouvelles tâches attendent (la
  déduplication est assurée par l'appelant, storage/reservations.py)."""
  if not RESEND_API_KEY:
    return
  admin_emails = await _get_admin_emails()
  if not admin_emails:
    return
  body = (
    f"<p>Le disque de stockage est rempli à {percent_used:.0f} % ({free_bytes / 1024 ** 3:.1f} Go libres) : "
    "les <strong>nouvelles tâches attendent</strong> (remises en file sans consommer de tentative) ; "
    "celles déjà en cours vont au bout. Le nettoyeur purge en priorité ce qui est expirable.</p>"
    "<p>Si ça persiste : purge manuelle (proxys, rendus expirés…) depuis les outils admin de stockage.</p>"
  )
  resend.api_key = RESEND_API_KEY
  await asyncio.to_thread(
    resend.Emails.send,
    {
      "from": RESEND_FROM,
      "to": admin_emails,
      "subject": f"🚨 Disque plein à {percent_used:.0f} % — nouvelles tâches en attente",
      "html": _clipper_wrap("Disque de stockage presque plein", body),
    },
  )
