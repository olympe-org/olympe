"""E-mails about an AI analysis."""
from ... import deeplinks
from ...config import RESEND_API_KEY
from ..moment_texts import effective_texts
from . import design, formats
from .common import _recipient, deliver

MOMENTS_LISTED = 5


def _analysis_link(project_id: str | None) -> str:
  """End of an analysis: resume the project at the selection step; without a project, the home page."""
  return deeplinks.studio_url(project_id, "selection") if project_id else deeplinks.home_url()


def moments_ready_mail(source_id: str, source_title: str, moments: list[dict],
                       project_id: str | None = None) -> design.Mail:
  """The best rated moments first, the first MOMENTS_LISTED of them. A moment the verification rejected
  is not shown by the app, so it is not counted either (unless nothing else is left)."""
  source = source_title or source_id
  kept = [m for m in moments if m.get("verify_status") != "verify_rejected"] or moments
  ranked = sorted(kept, key=lambda m: m.get("score") if m.get("score") is not None else -1, reverse=True)
  count = len(ranked)
  found = design.strong(f"{count} {formats.plural(count, 'moment', 'moments')}")

  listed = []
  for position, content in enumerate(ranked[:MOMENTS_LISTED], start=1):
    # display_* texts (site language), never publish_*: e-mails always use the display language.
    texts = effective_texts(content)
    score = content.get("score")
    listed.append(design.moment(position, texts["display_title"], texts["display_description"] or "",
                                int(score) if score is not None else None))

  if count == 1:
    intro = "On a trouvé {found} dans « {source} ». Le voici. La note sur 100 est celle de l'IA :"
  else:
    intro = ("On a trouvé {found} dans « {source} ». Les voici, du mieux noté au moins bien noté. "
             "La note sur 100 est celle de l'IA :")
  others = count - MOMENTS_LISTED
  return design.render(
    subject=f"🎬 {count} {formats.plural(count, 'moment prêt', 'moments prêts')} pour « {source} »",
    preheader=formats.plural(count, "Choisis-le pour en faire un clip.", "Choisis ceux à transformer en clips."),
    color=design.GREEN, status="Analyse terminée",
    title=formats.plural(count, "Ton moment est {mark}", "Tes moments sont {mark}"),
    highlight=formats.plural(count, "prêt", "prêts"),
    blocks=[
      design.paragraph(design.phrase(intro, found=found, source=source)),
      design.rows(listed),
      design.note(f"Et {others} {formats.plural(others, 'autre', 'autres')} dans l'app.", gap=12) if others > 0 else None,
      design.button(formats.plural(count, "Choisir mon moment", "Choisir mes moments"), _analysis_link(project_id)),
    ],
    reason=design.TASK, reference=formats.reference("an", source_id),
  )


def analysis_failed_mail(source_id: str, source_title: str, error: str, project_id: str | None = None) -> design.Mail:
  source = source_title or source_id
  return design.render(
    subject=f"⚠️ L'analyse de « {source} » a échoué",
    preheader="Voici ce qui s'est passé.", color=design.RED, status="Échec",
    title="L'analyse a {mark}", highlight="échoué",
    blocks=[
      design.paragraph(design.phrase("On n'a pas pu analyser « {source} ».", source=source)),
      design.box("Ce qui s'est passé", formats.excerpt(error)),
      design.button("Reprendre mon projet", deeplinks.studio_url(project_id, "source")) if project_id else None,
    ],
    reason=design.TASK, reference=formats.reference("an", source_id),
  )


async def send_clipper_moments_ready(user_id: str, source_id: str, source_title: str, moments: list[dict],
                                     project_id: str | None = None) -> None:
  if not RESEND_API_KEY:
    return
  email_addr = await _recipient(user_id, "task")
  if not email_addr:
    return
  await deliver([email_addr], *moments_ready_mail(source_id, source_title, moments, project_id))


async def send_clipper_analysis_failed(user_id: str, source_id: str, source_title: str, error: str,
                                       project_id: str | None = None) -> None:
  if not RESEND_API_KEY:
    return
  email_addr = await _recipient(user_id, "task")
  if not email_addr:
    return
  await deliver([email_addr], *analysis_failed_mail(source_id, source_title, error, project_id))
