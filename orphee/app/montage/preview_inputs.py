"""Media and variables of a PREVIEW, from what is already on disk only (the 720p proxy of clipper
sources); nothing is downloaded. A `url` source, or a content whose files expired, becomes a
neutral background and its variables become labels."""
import os
from typing import Optional

from ..services.moment_texts import effective_texts
from ..storage import retention
from .clip_context import clip_variables
from .media import probe
from .moments import load_owned_moment
from .plan import ClipMedia
from .scene import MomentSource, Scene
from .variables import ClipVariables

# assumed size of a source not available locally
PLACEHOLDER_SOURCE_SIZE = (1920, 1080)
PLACEHOLDER_TITLE = "Titre du clip"
PLACEHOLDER_CHANNEL = "Chaîne"


def _local_file(moment: dict) -> Optional[str]:
  if moment.get("purged_at") is not None:
    return None
  path = moment.get("proxy_path")
  return path if path and os.path.isfile(path) else None


async def _moment_input(scene: Scene, index: int, source: MomentSource, user: dict) -> tuple[ClipMedia, ClipVariables]:
  moment = await load_owned_moment(source.moment_id, user)
  values = clip_variables(
    scene, index, effective_texts(moment)["publish_title"] or "", moment.get("channel_name") or "",
    moment.get("source_webpage_url") or moment.get("url"), moment.get("platform"),
  )
  path = _local_file(moment)
  if path is None:
    return ClipMedia(None, *PLACEHOLDER_SOURCE_SIZE), values
  await retention.touch_source(str(moment["source_id"]))  # a live preview counts as an access to the proxy
  info = await probe(path)
  offset = float(moment.get("requested_start_seconds") or 0.0)
  return ClipMedia(path, info.width, info.height, info.has_audio, seek=max(0.0, source.start - offset)), values


async def preview_inputs(scene: Scene, user: dict) -> tuple[list[ClipMedia], list[ClipVariables]]:
  media, variables = [], []
  for index, clip in enumerate(scene.timeline):
    if isinstance(clip.source, MomentSource):
      clip_media_, values = await _moment_input(scene, index, clip.source, user)
    else:
      clip_media_ = ClipMedia(None, *PLACEHOLDER_SOURCE_SIZE)
      values = clip_variables(scene, index, PLACEHOLDER_TITLE, PLACEHOLDER_CHANNEL, clip.source.url, None)
    media.append(clip_media_)
    variables.append(values)
  return media, variables
