"""E-mails about a download: ready, failed or cancelled."""
from ... import deeplinks
from ...config import APP_URL, RESEND_API_KEY
from .common import _fmt_duration, _fmt_size, _load_template, _recipient, deliver


async def send_video_ready(
  user_id: str, job_id: str, job_title: str, duration: int,
  file_size: int | None = None, clip_count: int = 0, template: str = "",
) -> None:
  if not RESEND_API_KEY:
    return

  email = await _recipient(user_id, "task")
  if not email:
    return

  html = _load_template("video_ready.html",
    job_title=job_title,
    duration=_fmt_duration(duration),
    video_url=deeplinks.video_url(job_id),
    app_url=APP_URL,
    job_id=job_id,
    file_size=_fmt_size(file_size),
    clip_count=clip_count,
    template=template,
  )

  await deliver([email], f"🎬 Ta vidéo « {job_title} » est prête", html)


async def send_video_failed(
  user_id: str, job_id: str, job_title: str, error: str,
  clip_count: int = 0, template: str = "",
) -> None:
  if not RESEND_API_KEY:
    return

  email = await _recipient(user_id, "task")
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

  await deliver([email], f"⚠️ Le rendu de « {job_title} » a échoué", html)


async def send_video_cancelled(user_id: str, job_id: str, job_title: str) -> None:
  """Tells the owner that an admin cancelled their job."""
  if not RESEND_API_KEY:
    return

  email = await _recipient(user_id, "task")
  if not email:
    return

  html = _load_template("video_cancelled.html",
    job_title=job_title,
    app_url=APP_URL,
    job_id=job_id,
  )

  await deliver([email], f"🛑 Le rendu de « {job_title} » a été annulé", html)
