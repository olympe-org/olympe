"""Runs a RenderPlan: text images, ffmpeg (live progress, cancellable), ffprobe validation and
thumbnail.

Processes are registered in job_store under `process_key`, so cancelling the task ends them."""
import asyncio
import os
import time
from typing import Callable, Optional

from .. import job_store
from ..services import text_render
from ..services.clipper_errors import ClipperError
from .errors import RENDER_FAILED
from .filtergraph import FrameOutput, VideoOutput, build_command
from .fonts import font_path
from .media import probe
from .plan import RenderPlan
from .title_render import render_title_png, stroke_of

# tolerated gap between the expected duration and the produced one
DURATION_TOLERANCE_SECONDS = 0.5
STDERR_TAIL_LINES = 8
# lower CPU priority for previews, which must never slow a render
PREVIEW_NICENESS = 10
THUMBNAIL_POSITION_RATIO = 0.3

ProgressCallback = Callable[[float], None]


def render_pngs(plan: RenderPlan, overlay_dir: str) -> None:
  os.makedirs(overlay_dir, exist_ok=True)
  for spec in plan.png_specs():
    if spec.title is not None:
      stroke_px, stroke_color = stroke_of(spec.title.kind, spec.size_px, spec.border_px, spec.border_color)
      render_title_png(
        spec.text, spec.title, font_path(spec.font_key), spec.size_px, spec.color, spec.align,
        stroke_px, stroke_color, os.path.join(overlay_dir, spec.filename),
      )
      continue
    text_render.render_text_png(
      spec.text, font_path(spec.font_key), spec.size_px, spec.color, spec.border_px,
      os.path.join(overlay_dir, spec.filename), border_color=spec.border_color,
      max_width=spec.max_width_px, align=spec.align,
    )


def parse_progress_line(line: str, duration: float) -> Optional[float]:
  """`out_time_us=12345` (ffmpeg -progress output) -> fraction in [0, 1]."""
  key, _, value = line.strip().partition("=")
  if key != "out_time_us" or not value.isdigit() or duration <= 0:
    return None
  return min(1.0, int(value) / 1_000_000 / duration)


async def _run(process_key: str, args: list[str], duration: float, on_progress: Optional[ProgressCallback],
               niceness: int = 0) -> None:
  prefix = ["nice", "-n", str(niceness)] if niceness else []
  process = await asyncio.create_subprocess_exec(
    *prefix, "ffmpeg", "-y", "-nostats", "-progress", "pipe:1", *args,
    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
  )
  job_store.register_process(process_key, process)
  stderr_task = asyncio.create_task(process.stderr.read())
  try:
    async for raw in process.stdout:
      fraction = parse_progress_line(raw.decode(errors="ignore"), duration)
      if fraction is not None and on_progress is not None:
        on_progress(fraction)
    await process.wait()
  finally:
    job_store.unregister_process(process_key, process)
  stderr = await stderr_task
  if process.returncode != 0:
    tail = "\n".join(stderr.decode(errors="replace").strip().splitlines()[-STDERR_TAIL_LINES:])
    # technical detail goes to the logs only; the user gets a fixed message
    print(f"[montage] ffmpeg a échoué ({process_key}, code {process.returncode}) :\n{tail}")
    raise ClipperError(RENDER_FAILED, "Le rendu vidéo a échoué.", action="Relance le rendu.")


async def render_video(plan: RenderPlan, overlay_dir: str, output_path: str, process_key: str,
                       on_progress: Optional[ProgressCallback] = None) -> None:
  started = time.monotonic()
  render_pngs(plan, overlay_dir)
  await _run(process_key, build_command(plan, overlay_dir, VideoOutput(output_path)), plan.duration, on_progress)
  await validate_output(output_path, plan)
  print(f"[montage] rendu {process_key} terminé en {time.monotonic() - started:.1f}s ({plan.duration:.1f}s de vidéo)")


async def render_frame(plan: RenderPlan, overlay_dir: str, output_path: str, at: float, process_key: str) -> None:
  render_pngs(plan, overlay_dir)
  await _run(process_key, build_command(plan, overlay_dir, FrameOutput(output_path, at)), plan.duration, None,
             niceness=PREVIEW_NICENESS)
  if not os.path.isfile(output_path):
    raise ClipperError(RENDER_FAILED, "L'aperçu n'a produit aucune image.")


async def validate_output(path: str, plan: RenderPlan) -> None:
  """The output must be readable, in the right format and of the right duration."""
  info = await probe(path)
  if (info.width, info.height) != (plan.width, plan.height):
    raise ClipperError(RENDER_FAILED, f"Format produit {info.width}x{info.height} au lieu de {plan.width}x{plan.height}.")
  if abs(info.duration - plan.duration) > DURATION_TOLERANCE_SECONDS:
    raise ClipperError(RENDER_FAILED, f"Durée produite {info.duration:.2f}s au lieu de {plan.duration:.2f}s.")
  if not info.has_audio:
    raise ClipperError(RENDER_FAILED, "La vidéo produite n'a pas de piste audio.")


async def make_thumbnail(video_path: str, output_path: str, duration: float, process_key: str) -> str:
  at = max(0.0, duration * THUMBNAIL_POSITION_RATIO)
  await _run(process_key, ["-ss", f"{at:.3f}", "-i", video_path, "-frames:v", "1", output_path], 0.0, None)
  return output_path
