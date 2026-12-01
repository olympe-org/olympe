"""Launching renders: validation (scene, ownership, kill switch, translation budget) BEFORE any
write, then scene version, render row and queue task. Shared by single, batch and relaunch."""
from dataclasses import dataclass
from typing import Optional

from .. import admin_settings, config, montage_store, task_queue
from ..montage_task_handler import QUEUE_NAME, RELATED_ENTITY_TYPE, TASK_TYPE
from ..services import budget
from ..services.clipper_errors import ClipperError
from .errors import RENDERS_DISABLED, SceneIssue, SceneValidationError
from .limits import SceneLimits
from .moments import load_owned_moment
from .scene import MomentSource, RankedList, Scene
from .translations import needs_translation
from .validation import parse_scene

RENDER_MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class ValidatedScene:
  scene: Scene
  payload: dict
  moments: dict[int, dict]  # clip index -> clipper content


async def assert_renders_enabled() -> None:
  if await admin_settings.get_effective("kill_switch_renders", False):
    raise ClipperError(RENDERS_DISABLED, "Les rendus sont temporairement suspendus par l'équipe.", action="Réessaie plus tard.")


async def validate_for_launch(user: dict, payload: dict, limits: SceneLimits,
                              expected_source_id: Optional[str] = None) -> ValidatedScene:
  """Valid scene, contents owned by the user (and by `expected_source_id` if given), and budget
  available if a translation is needed. Raises SceneValidationError or ClipperError."""
  scene = parse_scene(payload, limits)
  if any(isinstance(c, RankedList) for c in scene.components) and len(scene.timeline) < config.MONTAGE_RANKING_MIN_CLIPS:
    raise SceneValidationError([SceneIssue(
      "timeline", f"Un classement demande au moins {config.MONTAGE_RANKING_MIN_CLIPS} extraits "
                  f"({len(scene.timeline)} pour le moment).")])
  moments: dict[int, dict] = {}
  issues: list[SceneIssue] = []
  for index, clip in enumerate(scene.timeline):
    if not isinstance(clip.source, MomentSource):
      continue
    try:
      moment = await load_owned_moment(clip.source.moment_id, user)
    except ClipperError as e:
      issues.append(SceneIssue(f"timeline[{index}].source.moment_id", e.message))
      continue
    if expected_source_id is not None and str(moment["source_id"]) != str(expected_source_id):
      issues.append(SceneIssue(f"timeline[{index}].source.moment_id", "Ce contenu n'appartient pas à l'analyse envoyée."))
    moments[index] = moment
  if issues:
    raise SceneValidationError(issues)
  if scene.subtitles and any(
    scene.timeline[i].subtitles_enabled and needs_translation(m.get("audio_language_used"), scene.subtitles[0].language)
    for i, m in moments.items()
  ):
    await budget.assert_ai_spend_allowed()
  return ValidatedScene(scene, payload, moments)


async def _remember_crops(user_id: str, validated: ValidatedScene) -> None:
  """Crop of each layer remembered per source channel, to be proposed next time."""
  for index, moment in validated.moments.items():
    if not moment.get("channel_id") or not moment.get("platform"):
      continue
    slots = [
      {"slot_index": i, "shape": slot.shape, "crop": slot.crop.model_dump()}
      for i, slot in enumerate(validated.scene.timeline[index].slots)
    ]
    await montage_store.add_channel_crops(user_id, moment["platform"], moment["channel_id"], slots)


async def enqueue_render(user: dict, validated: ValidatedScene, batch_id: str, moment_id: Optional[str] = None,
                         lineage_id: Optional[str] = None, previous_render_id: Optional[str] = None,
                         existing_scene_id: Optional[str] = None, project_id: Optional[str] = None) -> dict:
  """New render row and its task. `existing_scene_id`: identical relaunch, no new version; otherwise a
  new scene version, in lineage `lineage_id` if given (edited scene).
  `project_id`: the project the render starts from (already checked by the caller)."""
  user_id = str(user["id"])
  scene_id = existing_scene_id or str(
    (await montage_store.create_scene(user_id, validated.scene.model_dump(mode="json"), lineage_id))["id"]
  )
  language = validated.scene.subtitles[0].language if validated.scene.subtitles else None
  render = await montage_store.create_render(user_id, batch_id, scene_id, moment_id, language, previous_render_id, project_id)
  await enqueue_task_for(user_id, str(render["id"]))
  await _remember_crops(user_id, validated)
  return render


async def enqueue_task_for(user_id: str, render_id: str) -> str:
  return await task_queue.enqueue_task(
    task_type=TASK_TYPE, queue_name=QUEUE_NAME, user_id=user_id, payload={"render_id": render_id},
    related_entity_type=RELATED_ENTITY_TYPE, related_entity_id=render_id, max_attempts=RENDER_MAX_ATTEMPTS,
  )
