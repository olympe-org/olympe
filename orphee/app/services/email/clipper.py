"""E-mails about an AI analysis."""
import html
from ... import deeplinks
from ...config import RESEND_API_KEY
from .common import _clipper_wrap, _recipient, deliver


def _analysis_link(project_id: str | None) -> str:
  """End of an analysis: resume the project at the selection step; without a project, the home page."""
  return deeplinks.studio_url(project_id, "selection") if project_id else deeplinks.home_url()


async def send_clipper_moments_ready(user_id: str, source_id: str, source_title: str, moments: list[dict],
                                     project_id: str | None = None) -> None:
  if not RESEND_API_KEY:
    return
  email_addr = await _recipient(user_id, "task")
  if not email_addr:
    return

  # display_* texts (site language), never publish_*: e-mails always use the display language.
  items = "".join(
    f"<li><strong>{html.escape(m['display_title'])}</strong> — {html.escape(m.get('display_description') or '')}</li>"
    for m in moments
  )
  body = f"""<p>{len(moments)} moment(s) détecté(s) dans « {html.escape(source_title or '')} ».</p>
  <ul>{items}</ul>
  <p><a href="{html.escape(_analysis_link(project_id))}" style="color:#8ab4ff;">Choisir ceux à monter en shorts</a></p>"""

  await deliver([email_addr], f"🎬 {len(moments)} moments prêts pour « {source_title or source_id}  »", _clipper_wrap("Tes moments sont prêts", body))


async def send_clipper_analysis_failed(user_id: str, source_id: str, source_title: str, error: str,
                                       project_id: str | None = None) -> None:
  if not RESEND_API_KEY:
    return
  email_addr = await _recipient(user_id, "task")
  if not email_addr:
    return

  error_display = (error[:200] + "…") if len(error) > 200 else error
  body = (f"<p>L'analyse de « {html.escape(source_title or source_id)} » a échoué :</p><p>{html.escape(error_display)}</p>"
          + (f'<p><a href="{html.escape(deeplinks.studio_url(project_id, "source"))}" style="color:#8ab4ff;">Reprendre mon projet</a></p>'
             if project_id else ""))

  await deliver([email_addr], f"⚠️ L'analyse de « {source_title or source_id} » a échoué", _clipper_wrap("L'analyse a échoué", body))
