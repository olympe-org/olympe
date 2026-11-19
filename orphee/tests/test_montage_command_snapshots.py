"""Snapshots des commandes ffmpeg générées (montage/filtergraph.py) — une
par fonctionnalité. La génération est pure : même scène = même commande.

Régénérer après un changement VOULU du moteur :
  UPDATE_SNAPSHOTS=1 python -m pytest tests/test_montage_command_snapshots.py"""
import os

import pytest

from app.montage.filtergraph import FrameOutput, VideoOutput, build_command
from app.montage.limits import SceneLimits
from app.montage.plan import ClipMedia
from app.montage.planner import build_plan
from app.montage.presets import get_preset, scene_from_preset
from app.montage.scene import MomentSource, UrlSource
from app.montage.validation import parse_scene
from app.montage.variables import ClipVariables

from montage_fixtures import CROP_916, LANDSCAPE, clip, ranked_list, scene, subtitle_track, text

SNAPSHOT_DIR = os.path.join(os.path.dirname(__file__), "snapshots", "montage")
MEDIA = ClipMedia(path="/media/clip.mp4", width=1920, height=1080)


def _command(payload: dict, output=None, media=None, subtitles: str | None = None) -> str:
  parsed = parse_scene(payload, SceneLimits())
  count = len(parsed.timeline)
  plan = build_plan(
    parsed, media or [MEDIA] * count,
    [ClipVariables(title=f"Titre {i}", channel="Chaîne", rank=str(count - i), index=str(i + 1)) for i in range(count)],
    SceneLimits(), subtitles_file=subtitles, fonts_dir="/app/fonts" if subtitles else None,
  )
  args = build_command(plan, "/overlays", output or VideoOutput("/out/final.mp4"))
  return "\n".join(args) + "\n"


def _assert_snapshot(name: str, content: str) -> None:
  path = os.path.join(SNAPSHOT_DIR, f"{name}.txt")
  if os.environ.get("UPDATE_SNAPSHOTS") or not os.path.exists(path):
    os.makedirs(SNAPSHOT_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
      f.write(content)
  with open(path, encoding="utf-8") as f:
    assert content == f.read(), f"snapshot {name} modifié (UPDATE_SNAPSHOTS=1 pour régénérer)"


def _preset(preset_id: str, count: int) -> dict:
  preset = get_preset(preset_id)
  sources = [
    MomentSource(moment_id=f"m{i}", start=0, end=4) if preset.category == "clipper" else UrlSource(url=f"https://e.x/{i}", start=0, end=4)
    for i in range(count)
  ]
  return scene_from_preset(preset, sources).model_dump()


CASES = {
  "blur_background_single_slot": lambda: _command(scene()),
  "color_background": lambda: _command(scene(background={"type": "color", "color": "0x112233"})),
  "two_slots": lambda: _command(scene(clips=[clip(slots=[
    {"shape": "16:9", "dest": {"x": 0, "y": 0, "w": 1, "h": 0.333333}, "crop": {"x": 0, "y": 0, "w": 0.25, "h": 0.25}},
    {"shape": "4:5", "dest": {"x": 0, "y": 0.333333, "w": 1, "h": 0.666667}, "crop": {"x": 0.275, "y": 0, "w": 0.45, "h": 1}},
  ])])),
  "text_animations": lambda: _command(scene(texts=[
    text("none", "Aucune"), text("fade", "Fondu", animation={"type": "fade"}, dest={"x": 0.1, "y": 0.2, "w": 0.8, "align": "left"}),
    text("left", "Gauche", animation={"type": "slide-left", "duration": 0.4}, dest={"x": 0, "y": 0.3, "w": 1, "align": "right"}),
    text("bottom", "Bas", animation={"type": "slide-bottom"}, style={"font": "bebas", "size": 0.05, "opacity": 0.5}),
  ])),
  "typewriter": lambda: _command(scene(texts=[text("tw", "Abc", animation={"type": "typewriter", "duration": 0.6})])),
  "text_timings": lambda: _command(scene(clips=[clip(0, 5), clip(0, 5)], texts=[
    text("first", "Début", timing={"type": "first_seconds", "seconds": 2}),
    text("range", "Milieu", timing={"type": "range", "start": 4, "end": 7}),
    text("per_clip", "{{title}} #{{rank}}"),
  ])),
  "clip_texts": lambda: _command(scene(clips=[clip(0, 3, texts=[text("t", "{{title}}", animation={"type": "fade"})]), clip(0, 3)])),
  "fade_transitions": lambda: _command(scene(clips=[clip(0, 4), clip(0, 4, transition_in={"type": "fade", "duration": 0.5}), clip(0, 4)])),
  "volume_and_silent_source": lambda: _command(
    scene(clips=[clip(audio={"volume": 0.5}), clip()]),
    media=[MEDIA, ClipMedia(path="/media/silent.mp4", width=1920, height=1080, has_audio=False)],
  ),
  "ranked_list_highlight_teaser": lambda: _command(scene(clips=[clip(0, 3), clip(0, 3)], components=[ranked_list(
    [{"rank": "?", "title": "Surprise"}, {"rank": "1", "title": "{{title}}", "subtitle": "{{channel}}", "clip": 1},
     {"rank": "2", "title": "{{title}}", "clip": 0}],
    highlight_active=True, teaser_seconds=1.0,
  )])),
  "ranked_list_sliding_window": lambda: _command(_preset("top", 7)),
  "subtitles": lambda: _command(scene(subtitles=[subtitle_track()], clips=[clip(source_type="moment", subtitles_enabled=True)]), subtitles="/work/subs.ass"),
  "landscape": lambda: _command(_preset("landscape_simple", 2)),
  "vertical_slot": lambda: _command(scene(clips=[clip(slots=[{"shape": "9:16", "dest": {"x": 0, "y": 0, "w": 1, "h": 1}, "crop": CROP_916}])])),
  "preview_frame_with_placeholder": lambda: _command(
    scene(clips=[clip(0, 3), clip(0, 3)]), output=FrameOutput("/out/frame.png", 4.0),
    media=[ClipMedia(path=None, width=1920, height=1080), ClipMedia(path="/media/clip.mp4", width=1920, height=1080, seek=12.5)],
  ),
  "preset_classic": lambda: _command(_preset("classic", 2)),
  "preset_cam_game": lambda: _command(_preset("clipper_cam_game", 1)),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_command_snapshot(name):
  _assert_snapshot(name, CASES[name]())


def test_generation_is_deterministic():
  assert CASES["ranked_list_sliding_window"]() == CASES["ranked_list_sliding_window"]()


def test_landscape_output_uses_landscape_canvas():
  command = _command(scene(canvas=LANDSCAPE))
  assert "scale=1920:1080" in command and "boxblur" in command
