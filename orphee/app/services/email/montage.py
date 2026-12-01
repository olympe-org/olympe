"""The single report sent for a batch of renders."""
from ... import deeplinks
from ...config import RESEND_API_KEY
from . import design, formats
from .common import _recipient, deliver


def _ready_row(render: dict) -> design.Markup:
  seconds = int(float(render.get("duration_seconds") or 0))
  return design.item(render.get("title") or "Vidéo", f"Durée : {formats.duration(seconds)}" if seconds else "",
                     deeplinks.video_url(str(render["id"])))


def _unfinished_row(render: dict, project_id: str | None) -> design.Markup:
  """The reason in red, then what to do about it."""
  cancelled = render["status"] == "cancelled"
  reason = "Annulé" if cancelled else formats.excerpt(render.get("error") or "Échec")
  action = render.get("error_action")
  if not action and cancelled:
    action = "relance-la depuis ton projet" if project_id else "relance-la depuis l'app"
  detail = design.red(reason.rstrip("."))
  if action:
    detail = design.join([detail, design.text(action[0].lower() + action[1:].rstrip("."))], " · ")
  return design.item(render.get("title") or "Rendu", detail)


def montage_batch_mail(batch_title: str, renders: list[dict], project_id: str | None = None,
                       batch_id: str | None = None) -> design.Mail:
  """Three states: everything ready, part of it, nothing. Ready videos link to the Library; with a
  project, a link reopens it at its last step."""
  done = [r for r in renders if r["status"] == "done"]
  unfinished = [r for r in renders if r["status"] != "done"]
  total, ready, missing = len(renders), len(done), len(unfinished)
  ready_rows = [_ready_row(r) for r in done]
  unfinished_rows = [_unfinished_row(r, project_id) for r in unfinished]
  project_url = deeplinks.studio_url(project_id, "done") if project_id else None

  if not unfinished:
    subject = f"🎬 {'Ta vidéo est prête' if total == 1 else f'{total} vidéos prêtes'} — {batch_title}"
    preheader = formats.plural(total, "Ta vidéo est prête.", "Toutes tes vidéos sont prêtes.")
    color, status = design.GREEN, "Tout est prêt"
    title = formats.plural(total, "Ta vidéo est {mark}", "Tes vidéos sont {mark}")
    highlight = formats.plural(total, "prête", "prêtes")
    wording = formats.plural(total, "La vidéo de « {batch} » est prête.", "Les {total} vidéos de « {batch} » sont prêtes.")
    lists = [design.rows(ready_rows)]
  else:
    preheader_missing = ("Une vidéo n'a pas pu être terminée." if missing == 1
                         else f"{missing} vidéos n'ont pas pu être terminées.")
    if done:
      subject = f"🎬 {ready} {formats.plural(ready, 'vidéo prête', 'vidéos prêtes')} sur {total} — {batch_title}"
      preheader = preheader_missing
      color, status = design.AMBER, f"{ready} sur {total} {formats.plural(ready, 'prête', 'prêtes')}"
      title = f"{ready} {formats.plural(ready, 'vidéo', 'vidéos')} sur {total} {formats.plural(ready, 'est', 'sont')} {{mark}}"
      highlight = formats.plural(ready, "prête", "prêtes")
      wording = ("Une vidéo de « {batch} » n'a pas pu être terminée." if missing == 1
                 else "{missing} vidéos de « {batch} » n'ont pas pu être terminées.")
      lists = [design.section(formats.plural(ready, "PRÊTE", "PRÊTES")), design.rows(ready_rows),
               design.section(formats.plural(missing, "NON TERMINÉE", "NON TERMINÉES")), design.rows(unfinished_rows)]
    else:
      subject = f"⚠️ Aucune vidéo prête — {batch_title}"
      preheader = "Aucune vidéo n'a pu être terminée."
      color, status = design.RED, "Échec"
      title, highlight = "Aucune vidéo n'a {mark}", "abouti"
      wording = formats.plural(total, "La vidéo de « {batch} » n'a pas pu être terminée.",
                               "Les {total} vidéos de « {batch} » n'ont pas pu être terminées.")
      lists = [design.rows(unfinished_rows)]

  reopen = not done and project_url is not None
  after = []
  if unfinished:
    after.append(design.text("Chaque vidéo se relance seule depuis l'app."))
  if project_url and not reopen:
    after.append(design.phrase("Tu peux aussi {project}.", project=design.link(project_url, "rouvrir ton projet")))

  return design.render(
    subject=subject, preheader=preheader, color=color, status=status, title=title, highlight=highlight,
    blocks=[
      design.paragraph(design.phrase(wording, batch=batch_title, total=total, missing=missing)),
      *lists,
      design.button("Rouvrir mon projet", project_url) if reopen
      else design.button("Ouvrir ma Bibliothèque", deeplinks.my_videos_url()),
      design.note(design.join(after, " ")) if after else None,
    ],
    reason=design.TASK, reference=formats.reference("lot", batch_id),
  )


async def send_montage_batch_report(user_id: str, batch_title: str, renders: list[dict], project_id: str | None = None,
                                    batch_id: str | None = None) -> None:
  if not RESEND_API_KEY:
    return
  email_addr = await _recipient(user_id, "task")
  if not email_addr:
    return
  await deliver([email_addr], *montage_batch_mail(batch_title, renders, project_id, batch_id))
