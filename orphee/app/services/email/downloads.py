"""E-mails about a download: ready, failed or cancelled."""
from ... import deeplinks
from ...config import RESEND_API_KEY
from . import design, formats
from .common import _recipient, deliver


def video_ready_mail(job_id: str, job_title: str, seconds: int, file_size: int | None = None,
                     audio: bool = False) -> design.Mail:
  """`audio` (an MP3 download) changes the vocabulary."""
  if audio:
    subject = f"🎵 Ton audio « {job_title} » est prêt"
    preheader = "Il t'attend dans ta Bibliothèque."
    title, highlight = "Ton audio est {mark}", "prêt"
    body = design.phrase("« {title} » est téléchargé en MP3. Tu peux l'écouter ou le télécharger sur ton appareil.",
                         title=job_title)
    action, after = "Écouter mon audio", "Il t'attend dans ta Bibliothèque."
  else:
    subject = f"🎬 Ta vidéo « {job_title} » est prête"
    preheader = "Elle t'attend dans ta Bibliothèque : lis-la, télécharge-la ou partage-la."
    title, highlight = "Ta vidéo est {mark}", "prête"
    body = design.phrase("« {title} » est téléchargée. Tu peux la lire, la télécharger sur ton appareil ou la partager.",
                         title=job_title)
    action, after = "Voir ma vidéo", "Elle t'attend dans ta Bibliothèque."
  return design.render(
    subject=subject, preheader=preheader, color=design.GREEN, status="Téléchargement prêt",
    title=title, highlight=highlight,
    blocks=[
      design.paragraph(body),
      design.details(("Titre", formats.shorten(job_title)), ("Durée", formats.duration(seconds) if seconds else ""),
                     ("Taille", formats.size(file_size))),
      design.button(action, deeplinks.video_url(job_id)),
      design.note(after),
    ],
    reason=design.TASK, reference=formats.reference("dl", job_id),
  )


def video_failed_mail(job_id: str, job_title: str, error: str) -> design.Mail:
  return design.render(
    subject=f"⚠️ Le téléchargement de « {job_title} » a échoué",
    preheader="On n'a pas pu la télécharger. Voici ce qui s'est passé.", color=design.RED, status="Échec",
    title="Le téléchargement a {mark}", highlight="échoué",
    blocks=[
      # No number of attempts: a final refusal is never tried again.
      design.paragraph(design.phrase("On n'a pas pu télécharger « {title} ».", title=job_title)),
      design.box("Ce qui s'est passé", formats.excerpt(error)),
      design.details(("Titre", formats.shorten(job_title))),
      # The front's download tool cannot be opened with the link already filled in: the Library instead.
      design.button("Ouvrir ma Bibliothèque", deeplinks.my_videos_url()),
    ],
    reason=design.TASK, reference=formats.reference("dl", job_id),
  )


def video_cancelled_mail(job_id: str, job_title: str) -> design.Mail:
  return design.render(
    subject=f"🛑 Le téléchargement de « {job_title} » a été annulé",
    preheader="Un administrateur l'a arrêté avant la fin.", color=design.GREY, status="Annulé",
    title="Ton téléchargement a été {mark}", highlight="annulé",
    blocks=[
      design.paragraph(design.phrase(
        "Un administrateur a arrêté le téléchargement de « {title} » avant la fin. Tu peux le relancer quand tu veux.",
        title=job_title)),
      design.details(("Titre", formats.shorten(job_title))),
      design.button("Ouvrir ma Bibliothèque", deeplinks.my_videos_url()),
    ],
    reason=design.TASK, reference=formats.reference("dl", job_id),
  )


async def send_video_ready(user_id: str, job_id: str, job_title: str, duration: int,
                           file_size: int | None = None, audio: bool = False) -> None:
  if not RESEND_API_KEY:
    return
  email = await _recipient(user_id, "task")
  if not email:
    return
  await deliver([email], *video_ready_mail(job_id, job_title, duration, file_size, audio))


async def send_video_failed(user_id: str, job_id: str, job_title: str, error: str) -> None:
  if not RESEND_API_KEY:
    return
  email = await _recipient(user_id, "task")
  if not email:
    return
  await deliver([email], *video_failed_mail(job_id, job_title, error))


async def send_video_cancelled(user_id: str, job_id: str, job_title: str) -> None:
  """Tells the owner that an admin cancelled their job."""
  if not RESEND_API_KEY:
    return
  email = await _recipient(user_id, "task")
  if not email:
    return
  await deliver([email], *video_cancelled_mail(job_id, job_title))
