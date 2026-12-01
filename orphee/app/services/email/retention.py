"""E-mails about videos about to leave, or removed from, the server."""
import html
from ... import deeplinks
from ...config import RESEND_API_KEY
from .common import _clipper_wrap, _fmt_date_fr, _get_user_email, _recipient, deliver


def render_expiry_notice_email_html(renders: list[dict]) -> str:
  """Body of the "videos about to leave the server" e-mail (pure function)."""
  items = "".join(
    f"<li><a href=\"{html.escape(deeplinks.video_url(str(r['id'])))}\" style=\"color:#8ab4ff;\">"
    f"<strong>{html.escape(r.get('title') or 'Vidéo')}</strong></a> — "
    f"retirée du serveur le {_fmt_date_fr(r['expires_at'])}</li>"
    for r in renders
  )
  body = (
    f"<p>{'Cette vidéo sera retirée' if len(renders) == 1 else 'Ces vidéos seront retirées'} du serveur dans quelques jours :</p>"
    f"<ul>{items}</ul>"
    "<p>Télécharge-les d'ici là, ou <strong>épingle-les</strong> pour qu'elles ne soient jamais retirées. Elles restent "
    "dans « Mes vidéos » avec leur scène, et tu peux les <strong>régénérer à tout moment</strong> depuis l'app.</p>"
  )
  return _clipper_wrap("Tes vidéos vont être retirées du serveur", body)


async def send_render_expiry_notice(user_id: str, renders: list[dict]) -> None:
  if not RESEND_API_KEY or not renders:
    return
  email_addr = await _recipient(user_id, "expiry")
  if not email_addr:
    return
  await deliver([email_addr], f"⏳ {len(renders)} vidéo(s) bientôt retirée(s) du serveur", render_expiry_notice_email_html(renders))


def render_eviction_email_html(count: int) -> str:
  body = (
    f"<p>{count} ancienne(s) vidéo(s) {'a été retirée' if count == 1 else 'ont été retirées'} du serveur pour faire de la place, "
    "<strong>régénérable(s) à tout moment</strong>.</p>"
    f'<p><a href="{html.escape(deeplinks.my_videos_url())}" style="color:#8ab4ff;">Elles restent dans « Mes vidéos »</a> '
    "avec leur scène : un clic sur « Régénérer » relance le rendu.</p>"
  )
  return _clipper_wrap("Anciennes vidéos retirées du serveur", body)


async def send_render_eviction_notice(user_id: str, count: int) -> None:
  if not RESEND_API_KEY or count <= 0:
    return
  email_addr = await _get_user_email(user_id)
  if not email_addr:
    return
  await deliver([email_addr], f"📦 {count} ancienne(s) vidéo(s) retirée(s) du serveur — régénérables à tout moment", render_eviction_email_html(count))
