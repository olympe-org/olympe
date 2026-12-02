"""E-mails about videos about to leave, or removed from, the server."""
from ... import admin_settings, deeplinks
from ...config import RESEND_API_KEY, STORAGE_RENDER_EXPIRY_NOTICE_DAYS
from . import design, formats
from .common import _get_user_email, _recipient, deliver


def expiry_notice_mail(renders: list[dict], notice_days: float) -> design.Mail:
  """`notice_days` is the setting: how long before their removal videos are announced."""
  count = len(renders)
  one = count == 1
  days = f"{formats.whole_or(notice_days, 1)} {formats.plural(notice_days, 'jour', 'jours')}"
  first_removal = formats.day(min(r["expires_at"] for r in renders))
  keep = ("Pour la garder : {download}, ou {pin} pour qu'elle ne soit pas retirée à cette date." if one
          else "Pour les garder : {download}, ou {pin} pour qu'elles ne soient pas retirées à cette date.")
  return design.render(
    subject=f"⏳ {count} {formats.plural(count, 'vidéo bientôt retirée', 'vidéos bientôt retirées')} du serveur",
    preheader=(f"Télécharge-la ou épingle-la d'ici le {first_removal}." if one
               else f"Télécharge-les ou épingle-les d'ici le {first_removal}."),
    color=design.AMBER, status=formats.plural(count, "Bientôt retirée", "Bientôt retirées"),
    title="Ta vidéo va être {mark}" if one else f"{count} vidéos vont être {{mark}}",
    highlight=formats.plural(count, "retirée", "retirées"),
    blocks=[
      design.paragraph(f"Cette vidéo sera retirée du serveur dans {days} :" if one
                       else f"Ces vidéos seront retirées du serveur dans {days} :"),
      design.rows([design.item(r.get("title") or "Vidéo", f"Retirée le {formats.day(r['expires_at'])}",
                               deeplinks.video_url(str(r["id"]))) for r in renders]),
      design.paragraph(design.phrase(keep, download=design.strong("télécharge-la" if one else "télécharge-les"),
                                     pin=design.strong("épingle-la" if one else "épingle-les"))),
      design.note("Même retirée, elle reste dans ta Bibliothèque avec ses réglages : tu pourras la régénérer à tout moment."
                  if one else
                  "Même retirées, elles restent dans ta Bibliothèque avec leurs réglages : tu pourras les régénérer à tout moment.",
                  gap=14),
      design.button("Ouvrir ma Bibliothèque", deeplinks.my_videos_url()),
    ],
    reason=design.EXPIRY,
  )


def overage_mail(over_bytes: int, quota_bytes: int, eviction_at) -> design.Mail:
  """The space is over the quota (offer lowered, or quota reduced): the oldest videos go on `eviction_at`."""
  date = formats.day(eviction_at)
  return design.render(
    subject="📦 Ton espace dépasse ton quota : des vidéos seront retirées",
    preheader=f"Libère {formats.size(over_bytes)} d'ici le {date}, ou les plus anciennes seront retirées.",
    color=design.AMBER, status="Quota dépassé", title="Ton espace est {mark}", highlight="plein",
    blocks=[
      design.paragraph(design.phrase(
        "Tes vidéos prennent {over} de plus que ton quota de {quota}. Le {date}, on retirera du serveur les plus "
        "anciennes, y compris les épinglées, jusqu'à repasser sous le quota.",
        over=design.strong(formats.size(over_bytes)), quota=design.strong(formats.size(quota_bytes)),
        date=design.strong(date))),
      design.paragraph("Pour éviter ça : télécharge ou supprime des vidéos avant cette date."),
      design.note("Une vidéo retirée reste dans ta Bibliothèque avec ses réglages : tu pourras la régénérer.", gap=14),
      design.button("Ouvrir ma Bibliothèque", deeplinks.my_videos_url()),
    ],
    reason=design.EVICTION,
  )


def eviction_mail(count: int, pinned: int = 0) -> design.Mail:
  """Neutral wording: the files may be renders or downloads. "Régénérer" is the app's button. `pinned`: how
  many of them were pinned (the quota removes the oldest, pinned or not)."""
  one = count == 1
  removed = design.strong("ta vidéo la plus ancienne" if one else f"tes {count} vidéos les plus anciennes")
  return design.render(
    subject=f"📦 {count} {formats.plural(count, 'ancienne vidéo retirée', 'anciennes vidéos retirées')} du serveur",
    preheader=("Elle reste dans ta Bibliothèque, et tu peux la régénérer." if one
               else "Elles restent dans ta Bibliothèque, et tu peux les régénérer."),
    color=design.GREY, status="Place libérée", title="On a fait de la {mark}", highlight="place",
    blocks=[
      design.paragraph(design.phrase(
        "Ton espace était plein : on a retiré du serveur le fichier de {removed}"
        + (", dont " + f"{pinned} {formats.plural(pinned, 'épinglée', 'épinglées')}" + ". Une épingle protège du délai de conservation, "
           "pas du manque de place." if pinned else ". Tes vidéos épinglées n'ont pas été touchées."), removed=removed)),
      design.paragraph("Elle reste dans ta Bibliothèque, avec ses réglages. Pour la récupérer, ouvre-la et choisis « Régénérer »."
                       if one else
                       "Elles restent dans ta Bibliothèque, avec leurs réglages. Pour en récupérer une, ouvre-la et choisis « Régénérer »."),
      design.button("Ouvrir ma Bibliothèque", deeplinks.my_videos_url()),
    ],
    reason=design.EVICTION,
  )


async def send_render_expiry_notice(user_id: str, renders: list[dict]) -> None:
  if not RESEND_API_KEY or not renders:
    return
  email_addr = await _recipient(user_id, "expiry")
  if not email_addr:
    return
  notice_days = await admin_settings.get_effective("storage_render_expiry_notice_days", STORAGE_RENDER_EXPIRY_NOTICE_DAYS)
  await deliver([email_addr], *expiry_notice_mail(renders, float(notice_days)))


async def send_render_eviction_notice(user_id: str, count: int, pinned: int = 0) -> None:
  if not RESEND_API_KEY or count <= 0:
    return
  email_addr = await _get_user_email(user_id)
  if not email_addr:
    return
  await deliver([email_addr], *eviction_mail(count, pinned))


async def send_storage_overage_notice(user_id: str, over_bytes: int, quota_bytes: int, eviction_at) -> None:
  if not RESEND_API_KEY or over_bytes <= 0:
    return
  email_addr = await _get_user_email(user_id)
  if not email_addr:
    return
  await deliver([email_addr], *overage_mail(over_bytes, quota_bytes, eviction_at))
