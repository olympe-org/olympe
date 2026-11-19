"""Exécution d'UN rendu (appelée par le worker, voir montage_task_handler.py) :
préparation des sources -> sous-titres -> rendu ffmpeg (créneau ffmpeg_cpu)
-> validation ffprobe -> miniature -> métadonnées. Reprise : tout fichier
intermédiaire déjà produit et valide est réutilisé.

Rangement (app/storage) : les intermédiaires (clips, segments, ASS, overlays)
vivent dans `tmp/{task_id}/` — supprimés dès que le rendu réussit, gardés en
cas d'échec pour la reprise (le nettoyeur les expire) ; le rendu final et sa
miniature sont placés dans `renders/{render_id}/` par renommage atomique."""
import asyncio
import os
import time
from datetime import datetime, timezone
from typing import Optional

from .. import montage_store, task_queue
from ..config import MONTAGE_FONTS_DIR, RESOURCE_CONTENTION_RETRY_SECONDS
from ..storage import fsops, paths
from .limits import load_limits
from .moments import load_owned_moment
from .planner import build_plan
from .renderer import make_thumbnail, render_video
from .scene import Scene
from .source_prep import PreparedClip, prepare_clips
from .subtitles import build_subtitles_file
from .translations import moment_texts_in

FINAL_FILENAME = "final.mp4"      # nom du fichier en cours d'encodage, dans le dossier temporaire
THUMBNAIL_FILENAME = "thumbnail.jpg"

# Part de la progression affichée consacrée à la préparation (le reste = encodage).
PREPARATION_SHARE = 0.3
PROGRESS_MIN_INTERVAL_SECONDS = 1.5


class ProgressWriter:
  """Progression du rendu en base, à débit limité (réveille le suivi en
  direct via le trigger NOTIFY de orphee_montage_renders)."""

  def __init__(self, render_id: str) -> None:
    self.render_id = render_id
    self._last = 0.0
    self._pending: set[asyncio.Task] = set()

  def encoding(self, fraction: float) -> None:
    now = time.monotonic()
    if now - self._last < PROGRESS_MIN_INTERVAL_SECONDS:
      return
    self._last = now
    value = PREPARATION_SHARE + (1 - PREPARATION_SHARE) * fraction
    task = asyncio.get_running_loop().create_task(self._write(value))
    self._pending.add(task)
    task.add_done_callback(self._pending.discard)

  async def flush(self) -> None:
    """Attend les écritures en vol (jamais de progression écrite APRÈS l'état final)."""
    await asyncio.gather(*self._pending, return_exceptions=True)

  async def _write(self, value: float) -> None:
    try:
      await montage_store.update_render(self.render_id, progress=round(value, 3))
    except Exception as e:  # jamais bloquant pour le rendu lui-même
      print(f"[montage] écriture de progression échouée render={self.render_id} : {e}")


async def _metadata(render: dict, scene: Scene, prepared: list[PreparedClip], language: Optional[str],
                    batch_title: Optional[str]) -> dict:
  """Titre/description/hashtags (langue des sous-titres) et crédits."""
  credits = []
  for clip in prepared:
    if clip.credit not in credits:
      credits.append(clip.credit)
  if render.get("moment_id"):
    moment = await load_owned_moment(str(render["moment_id"]), {"id": render["user_id"], "is_admin": False})
    texts = await moment_texts_in(moment, language)
    return {"title": texts["title"], "description": texts["description"], "hashtags": texts["hashtags"], "credits": credits}
  title = batch_title or (prepared[0].variables.title if prepared else "")
  return {"title": title, "description": "", "hashtags": [], "credits": credits}


async def run_render(render_id: str, lease: Optional[task_queue.TaskLease]) -> None:
  render = await montage_store.get_render(render_id)
  scene = Scene.model_validate((await montage_store.get_scene(str(render["scene_id"])))["scene"])
  batch = await montage_store.get_batch(str(render["batch_id"]))
  user = {"id": str(render["user_id"]), "is_admin": False}
  work_dir = fsops.ensure_dir(paths.tmp_dir(lease.task_id if lease is not None else render_id))
  language = scene.subtitles[0].language if scene.subtitles else None

  await montage_store.update_render(render_id, status=montage_store.PREPARING, progress=0.0,
                                    message="Préparation des sources...", error=None, error_code=None, error_action=None)
  prepared = await prepare_clips(scene, user, work_dir, render_id, language, lease)
  await montage_store.update_render(render_id, progress=PREPARATION_SHARE / 2, message="Préparation des sous-titres...")
  subtitles = await build_subtitles_file(scene, {i: c.audio_language for i, c in enumerate(prepared)}, work_dir, lease)

  plan = build_plan(scene, [c.media for c in prepared], [c.variables for c in prepared], await load_limits(),
                    subtitles_file=subtitles, fonts_dir=MONTAGE_FONTS_DIR)
  await montage_store.update_render(render_id, status=montage_store.RENDERING, progress=PREPARATION_SHARE,
                                    message="Rendu de la vidéo...", warnings=list(plan.warnings))
  encoded = os.path.join(work_dir, FINAL_FILENAME)
  progress = ProgressWriter(render_id)
  if lease is not None:
    async with task_queue.resource_slot(task_queue.RESOURCE_FFMPEG_CPU, lease, RESOURCE_CONTENTION_RETRY_SECONDS):
      await render_video(plan, os.path.join(work_dir, "overlays"), encoded, render_id, progress.encoding)
  else:
    await render_video(plan, os.path.join(work_dir, "overlays"), encoded, render_id, progress.encoding)
  await progress.flush()
  thumbnail_encoded = await make_thumbnail(encoded, os.path.join(work_dir, THUMBNAIL_FILENAME), plan.duration, render_id)

  # Mise en place atomique (même volume : simple renommage) : jamais de
  # fichier à moitié écrit dans renders/.
  fsops.ensure_dir(paths.render_dir(render_id))
  output, thumbnail = paths.render_final_path(render_id), paths.render_thumbnail_path(render_id)
  os.replace(encoded, output)
  os.replace(thumbnail_encoded, thumbnail)

  metadata = await _metadata(render, scene, prepared, language, batch.get("title") if batch else None)
  await montage_store.update_render(
    render_id, status=montage_store.DONE, progress=1.0, message="Vidéo prête !", output_path=output,
    thumbnail_path=thumbnail, width=plan.width, height=plan.height, duration_seconds=round(plan.duration, 3),
    file_size_bytes=os.path.getsize(output), language=language, finished_at=datetime.now(timezone.utc), **metadata,
  )
  fsops.delete_quietly(work_dir, "rendu réussi : intermédiaires inutiles")
