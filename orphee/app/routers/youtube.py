"""YouTube search: paginated cached results, or the metadata of a pasted link (YouTube, Twitch, TikTok).
See orphee/docs/projects.md ("Recherche YouTube")."""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from .. import youtube_search
from ..auth import require_auth
from ..http_errors import http_error
from ..services.clipper_errors import ClipperError

router = APIRouter()


@router.get("/search")
async def search_youtube(
  q: str = Query(..., min_length=1, max_length=300, description="Keywords, or a YouTube / Twitch / TikTok link"),
  page: int = Query(1, ge=1, description='Page ("see more results" = the next page)'),
  page_size: Optional[int] = Query(None, ge=1, le=25, description="Results per page (default: the server setting, 10)"),
  user: dict = Depends(require_auth),
):
  """One page of results: `{mode, query, items, page, page_size, has_more, cached, stale, fetched_at}`.

  Each item: `id`, `title`, `channel`, `duration_seconds`, `view_count`, `published_at` (null when YouTube
  does not give it), `thumbnail_url`, `url`, `platform`.

  When `q` is a link (YouTube, Twitch, TikTok): `mode: "link"`, a single item with the video's metadata
  (plus `requires_range`), without searching. `stale: true` means expired results were served because
  search is momentarily unavailable.

  Errors: `429 SEARCH_LIMIT_REACHED` (hourly limit) and `503 SEARCH_UNAVAILABLE` (Pi offline), both with
  `retry_after_seconds`."""
  try:
    return await youtube_search.search(user, q, page, page_size)
  except ClipperError as e:
    raise http_error(e)
