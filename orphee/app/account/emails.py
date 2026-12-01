"""The two e-mails of the account: password reset and e-mail change (single-use links)."""
import html

from ..config import RESEND_API_KEY
from ..services.email import deliver


async def _send(to: str, subject: str, intro: str, link: str, label: str, minutes: int) -> None:
  if not RESEND_API_KEY:
    return                      # also in LLM_MODE=fake: the key is blanked, nothing leaves
  body = (
    '<body style="font-family:sans-serif;background:#0d0d0f;color:#eee;padding:24px">'
    f"<p>{html.escape(intro)}</p>"
    f'<p><a href="{html.escape(link)}" style="color:#8ab4ff">{html.escape(label)}</a></p>'
    f"<p>Ce lien sert une seule fois et expire dans {minutes} minutes. Si tu n'as rien demandé, ignore ce message.</p></body>"
  )
  await deliver([to], subject, body)


async def send_password_reset(to: str, username: str, link: str, minutes: int) -> None:
  await _send(to, "Réinitialise ton mot de passe", f"Réinitialisation du mot de passe du compte {username}.",
              link, "Choisir un nouveau mot de passe", minutes)


async def send_email_confirmation(to: str, username: str, link: str, minutes: int) -> None:
  await _send(to, "Confirme ta nouvelle adresse", f"Nouvelle adresse du compte {username}.",
              link, "Confirmer cette adresse", minutes)


async def _notify(to: str, subject: str, lines: list[str]) -> None:
  """A mail with NO link that downloads anything: the app page asks to sign in."""
  if not RESEND_API_KEY:
    return
  body = ('<body style="font-family:sans-serif;background:#0d0d0f;color:#eee;padding:24px">'
          + "".join(f"<p>{html.escape(line)}</p>" for line in lines) + "</body>")
  await deliver([to], subject, body)


async def send_export_requested(to: str, username: str) -> None:
  await _notify(to, "Archive de tes données demandée", [
    f"Une archive des données du compte {username} vient d'être demandée.",
    "Si ce n'est pas toi, change ton mot de passe et déconnecte tous les appareils depuis ton compte.",
  ])


async def send_export_ready(to: str, username: str, days: int) -> None:
  await _notify(to, "L'archive de tes données est prête", [
    f"L'archive des données du compte {username} est prête.",
    f"Connecte-toi à ton compte pour la télécharger. Elle sera supprimée dans {days} jours.",
  ])
