"""Rendus RÉELS courts (ffmpeg) sur des vidéos générées localement
(testsrc2 + sine) — jamais de téléchargement. Portrait, paysage,
transitions, ranked_list au-delà de 5 items, aperçu."""
import asyncio
import os
import subprocess

import pytest
from PIL import Image

from app.montage.limits import SceneLimits
from app.montage.media import clip_media, probe
from app.montage.planner import build_plan
from app.montage.presets import get_preset, scene_from_preset
from app.montage.renderer import render_frame, render_video
from app.montage.scene import UrlSource
from app.montage.timing import total_duration
from app.montage.validation import parse_scene
from app.montage.variables import ClipVariables

from montage_fixtures import clip, scene, text

SOURCE_SECONDS = 2


@pytest.fixture(scope="module")
def source_video(tmp_path_factory) -> str:
  path = str(tmp_path_factory.mktemp("sources") / "source.mp4")
  subprocess.run([
    "ffmpeg", "-y", "-loglevel", "error",
    "-f", "lavfi", "-i", f"testsrc2=s=1280x720:r=30:d={SOURCE_SECONDS}",
    "-f", "lavfi", "-i", f"sine=f=440:d={SOURCE_SECONDS}",
    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", path,
  ], check=True)
  return path


def _render(parsed, source: str, work_dir, name: str) -> str:
  async def run():
    media = await clip_media(source)
    count = len(parsed.timeline)
    variables = [ClipVariables(title=f"Clip {i}", rank=str(count - i), index=str(i + 1)) for i in range(count)]
    plan = build_plan(parsed, [media] * count, variables, SceneLimits())
    output = str(work_dir / f"{name}.mp4")
    progress: list[float] = []
    await render_video(plan, str(work_dir / f"{name}_overlays"), output, f"test-{name}", progress.append)
    return output, progress
  output, progress = asyncio.run(run())
  assert progress and progress[-1] > 0.9
  return output


def _preset_scene(preset_id: str, count: int, seconds: float = 1.0):
  return scene_from_preset(get_preset(preset_id), [UrlSource(url=f"https://e.x/{i}", start=0, end=seconds) for i in range(count)])


def _probe(path: str):
  return asyncio.run(probe(path))


def test_portrait_render(source_video, tmp_path):
  parsed = _preset_scene("classic", 2)
  info = _probe(_render(parsed, source_video, tmp_path, "portrait"))
  assert (info.width, info.height) == (1080, 1920)
  assert info.duration == pytest.approx(2.0, abs=0.2)


def test_landscape_render(source_video, tmp_path):
  info = _probe(_render(_preset_scene("landscape_simple", 2), source_video, tmp_path, "landscape"))
  assert (info.width, info.height) == (1920, 1080)


def test_fade_transitions_shorten_the_video(source_video, tmp_path):
  parsed = parse_scene(scene(clips=[
    clip(0, 2), clip(0, 2, transition_in={"type": "fade", "duration": 0.5}), clip(0, 1.5),
  ], texts=[text("t", "{{title}}", animation={"type": "slide-bottom"})]), SceneLimits())
  info = _probe(_render(parsed, source_video, tmp_path, "fades"))
  assert total_duration(parsed) == pytest.approx(5.0)
  assert info.duration == pytest.approx(5.0, abs=0.2) and info.has_audio


def test_ranked_list_with_more_than_five_items(source_video, tmp_path):
  parsed = _preset_scene("top", 7, seconds=0.6)
  parsed.components[0].highlight_active = True
  info = _probe(_render(parsed, source_video, tmp_path, "top7"))
  assert info.duration == pytest.approx(4.2, abs=0.2)


def test_preview_frame(source_video, tmp_path):
  parsed = _preset_scene("clipper_cam_game", 2)

  async def run():
    media = await clip_media(source_video)
    plan = build_plan(parsed, [media, media], [ClipVariables(title="A"), ClipVariables(title="B")], SceneLimits())
    output = str(tmp_path / "frame.png")
    await render_frame(plan, str(tmp_path / "ov"), output, 1.5, "test-preview")
    return output

  with Image.open(asyncio.run(run())) as image:
    assert image.size == (1080, 1920)
  assert not os.path.exists(tmp_path / "frame.mp4")


def test_render_with_burned_ass_subtitles(source_video, tmp_path):
  from app.config import MONTAGE_FONTS_DIR
  from app.montage.ass import ClipCaptions, build_ass
  from app.montage.captions import TimedWord
  from montage_fixtures import subtitle_track

  parsed = parse_scene(scene(subtitles=[subtitle_track()], clips=[clip(0, 2, source_type="moment", subtitles_enabled=True)]),
                       SceneLimits())
  ass_path = tmp_path / "subs.ass"
  ass_path.write_text(build_ass(parsed, parsed.subtitles[0], [ClipCaptions(0, (TimedWord("Bonjour", 0.2, 1.5),), True)]))

  async def run():
    media = await clip_media(source_video)
    plan = build_plan(parsed, [media], [ClipVariables()], SceneLimits(), subtitles_file=str(ass_path), fonts_dir=MONTAGE_FONTS_DIR)
    with_subs, without = str(tmp_path / "subs.png"), str(tmp_path / "nosubs.png")
    await render_frame(plan, str(tmp_path / "ov"), with_subs, 1.0, "test-subs")
    from dataclasses import replace
    await render_frame(replace(plan, subtitles_file=None), str(tmp_path / "ov2"), without, 1.0, "test-subs")
    return with_subs, without

  with_subs, without = asyncio.run(run())
  zone = (54, 1344, 1026, 1574)  # zone de la piste (y 0.70..0.82)
  with Image.open(with_subs) as a, Image.open(without) as b:
    diff = sum(abs(x - y) for x, y in zip(a.crop(zone).convert("L").tobytes(), b.crop(zone).convert("L").tobytes()))
  assert diff > 0  # le texte est bien incrusté dans la zone
