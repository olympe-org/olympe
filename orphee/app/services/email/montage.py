"""The single report sent for a batch of renders."""
import html
from ... import deeplinks
from ...config import RESEND_API_KEY
from .common import _clipper_wrap, _fmt_duration, _recipient, deliver


def montage_batch_email_html(batch_title: str, renders: list[dict], project_id: str | None = None) -> str:
  """The body of the batch-done email (a pure, testable function).

  Each ready video links to "My videos"; with a project, a link reopens it at its last step."""
  done = [r for r in renders if r["status"] == "done"]
  failed = [r for r in renders if r["status"] != "done"]
  parts = [f"<p>{len(done)} vidéo(s) prête(s) sur {len(renders)}.</p>"]
  if done:
    items = "".join(
      f'<li><a href="{html.escape(deeplinks.video_url(str(r["id"])))}" style="color:#8ab4ff;">'
      f'{html.escape(r.get("title") or "Vidéo")}</a> — {_fmt_duration(int(float(r.get("duration_seconds") or 0)))}</li>'
      for r in done
    )
    parts.append(f"<h3>Prêtes</h3><ul>{items}</ul><p>Retrouve-les dans « Mes vidéos » : lecture, téléchargement, partage.</p>")
  if project_id:
    parts.append(f'<p><a href="{html.escape(deeplinks.studio_url(project_id, "done"))}" style="color:#8ab4ff;">Rouvrir mon projet</a></p>')
  if failed:
    items = "".join(
      f"<li><strong>{html.escape(r.get('title') or 'Rendu')}</strong> — "
      f"{'annulé' if r['status'] == 'cancelled' else html.escape(r.get('error') or 'échec')}"
      f"{(' — ' + html.escape(r['error_action'])) if r.get('error_action') else ''}</li>"
      for r in failed
    )
    parts.append(f"<h3>Non terminées</h3><ul>{items}</ul><p>Tu peux relancer chacune seule depuis l'app.</p>")
  return _clipper_wrap(f"Tes vidéos « {batch_title} »", "".join(parts))


async def send_montage_batch_report(user_id: str, batch_title: str, renders: list[dict], project_id: str | None = None) -> None:
  if not RESEND_API_KEY:
    return
  email_addr = await _recipient(user_id, "task")
  if not email_addr:
    return
  done = sum(1 for r in renders if r["status"] == "done")
  await deliver([email_addr], f"🎬 {done}/{len(renders)} vidéo(s) prête(s) — {batch_title}", montage_batch_email_html(batch_title, renders, project_id))
