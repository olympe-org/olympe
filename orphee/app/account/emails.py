"""The e-mails of the account: password reset, e-mail change (single-use links) and the data export.
Same design as the other e-mails."""
from ..config import RESEND_API_KEY
from ..services.email import deliver, design, formats


def password_reset_mail(username: str, link: str, minutes: int) -> design.Mail:
  lifetime = formats.delay(minutes)
  return design.render(
    subject="Choisis un nouveau mot de passe",
    preheader=f"Ce lien expire dans {lifetime}.", color=design.GREY, status="Sécurité",
    title="Choisis un nouveau {mark}", highlight="mot de passe",
    blocks=[
      design.paragraph(design.phrase("Quelqu'un a demandé à réinitialiser le mot de passe du compte {username}.",
                                     username=design.strong(username))),
      design.button("Choisir un nouveau mot de passe", link),
      design.note(f"Ce lien ne sert qu'une fois et expire dans {lifetime}."),
      design.note("Si ce n'est pas toi, ignore ce mail : ton mot de passe ne change pas.", gap=8),
    ],
    reason=design.SECURITY,
  )


def email_confirmation_mail(address: str, username: str, link: str, minutes: int) -> design.Mail:
  """`address` is the new one, which is also where the mail goes."""
  lifetime = formats.delay(minutes)
  return design.render(
    subject="Confirme ta nouvelle adresse mail",
    preheader=f"Ce lien expire dans {lifetime}.", color=design.GREY, status="Sécurité",
    title="Confirme ta nouvelle {mark}", highlight="adresse mail",
    blocks=[
      design.paragraph(design.phrase(
        "Tu as demandé à changer l'adresse mail du compte {username}. Confirme que {address} devient ton adresse "
        "mail : c'est là que tu recevras désormais tous les mails de Vexia.",
        username=design.strong(username), address=design.strong(address))),
      design.button(f"Confirmer {address}", link),
      design.note(f"Ce lien ne sert qu'une fois et expire dans {lifetime}."),
      design.note("Si ce n'est pas toi, ignore ce mail : rien ne change.", gap=8),
    ],
    reason=design.SECURITY,
  )


# The two export mails have no button and no link to the archive: only the footer's link to the home page.
# The account page, reached by signing in, is the only way to the file.

def export_requested_mail(username: str) -> design.Mail:
  return design.render(
    subject="Archive de tes données demandée",
    preheader="Si ce n'est pas toi, change ton mot de passe.", color=design.GREY, status="Sécurité",
    title="Une archive de tes données a été {mark}", highlight="demandée",
    blocks=[
      design.paragraph(design.phrase(
        "Une archive des données du compte {username} vient d'être demandée. On te prévient par un autre mail quand "
        "elle est prête.", username=design.strong(username))),
      design.box("Ce n'est pas toi ?",
                 "Change ton mot de passe, puis déconnecte tous les appareils depuis ton compte, onglet Sécurité."),
    ],
    reason=design.SECURITY,
  )


def export_ready_mail(username: str, days: int) -> design.Mail:
  kept = f"{days} {formats.plural(days, 'jour', 'jours')}"
  return design.render(
    subject="L'archive de tes données est prête",
    preheader=f"Connecte-toi pour la télécharger. Elle sera supprimée dans {kept}.",
    color=design.GREEN, status="Archive prête", title="Ton archive est {mark}", highlight="prête",
    blocks=[
      design.paragraph(design.phrase("L'archive des données du compte {username} est prête.",
                                     username=design.strong(username))),
      design.box("Pour la récupérer", "Connecte-toi sur vexia.studio, puis ouvre ton compte, onglet Sécurité. "
                 f"Elle sera supprimée dans {kept}."),
    ],
    reason=design.SECURITY,
  )


async def _send(to: str, mail: design.Mail) -> None:
  if not RESEND_API_KEY:
    return                      # also in LLM_MODE=fake: the key is blanked, nothing leaves
  await deliver([to], *mail)


async def send_password_reset(to: str, username: str, link: str, minutes: int) -> None:
  await _send(to, password_reset_mail(username, link, minutes))


async def send_email_confirmation(to: str, username: str, link: str, minutes: int) -> None:
  await _send(to, email_confirmation_mail(to, username, link, minutes))


async def send_export_requested(to: str, username: str) -> None:
  await _send(to, export_requested_mail(username))


async def send_export_ready(to: str, username: str, days: int) -> None:
  await _send(to, export_ready_mail(username, days))
