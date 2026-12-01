"""Deep links into the front: the ONLY place that knows its routes.

The base is `APP_URL` (configuration, https://vexia.studio by default).

    {APP_URL}/studio/{project_id}?step=selection   resume a project at a step
    {APP_URL}/library/{video_id}                   a video in the Library
    {APP_URL}/library                              the Library
    {APP_URL}/me?tab=preferences                   the account's e-mail preferences (the front does not
                                                   read `tab` yet: the account page opens on its first tab)
    {APP_URL}/admin/{page}                         a page of the administration
    {APP_URL}/v/{token}                            public page of a share link
    {APP_URL}                                      home (nothing to point at)

Used by the e-mails, by `/tracking/active`, by the video views and by share links."""
from typing import Optional

from . import config
from .projects.constants import STEPS


def _base() -> str:
  return config.APP_URL.rstrip("/")


def home_url() -> str:
  return _base()


def studio_url(project_id: str, step: Optional[str] = None) -> str:
  if step is not None and step not in STEPS:
    raise ValueError(f"Étape de projet inconnue : {step!r}")
  return f"{_base()}/studio/{project_id}" + (f"?step={step}" if step else "")


def video_url(video_id: str) -> str:
  return f"{_base()}/library/{video_id}"


def my_videos_url() -> str:
  return f"{_base()}/library"


def preferences_url() -> str:
  return f"{_base()}/me?tab=preferences"


def admin_url(page: str) -> str:
  return f"{_base()}/admin/{page}"


def share_url(token: str) -> str:
  return f"{_base()}/v/{token}"
