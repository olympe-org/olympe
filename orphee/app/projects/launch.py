"""The project a launch endpoint (analysis, download, render) is attached to."""
from typing import Optional

from ..http_errors import http_error
from ..services.clipper_errors import ClipperError
from . import service


async def launch_project(user: dict, project_id: Optional[str]) -> Optional[dict]:
  """The checked project (the user's, not archived), None when the launch is not tied to one.

  Business errors become HTTP responses. Call it BEFORE any write (credit, row, task)."""
  try:
    return await service.resolve_launch_project(user, project_id)
  except ClipperError as e:
    raise http_error(e)
