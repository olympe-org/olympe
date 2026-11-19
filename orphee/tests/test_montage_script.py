"""scripts/montage_test.py — les scènes qu'il fabrique doivent passer la
validation du serveur (régression : --shape 16:9 donnait une zone = tout le
canevas 9:16, donc un rendu identique au 9:16). Aucun réseau, aucun rendu."""
import argparse
import asyncio
import importlib.util
import os
import sys

import pytest

from app.montage.constants import SHAPE_RATIOS
from app.montage.limits import SceneLimits
from app.montage.presets import get_preset
from app.montage.scene import MomentSource, UrlSource
from app.montage.validation import parse_scene

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "montage_test.py")


@pytest.fixture(scope="module")
def script():
  sys.path.insert(0, "/app")
  spec = importlib.util.spec_from_file_location("montage_test_script", SCRIPT)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


class _Response:
  def __init__(self, body):
    self.status_code, self._body = 200, body

  def json(self):
    return self._body


class _FakeClient:
  async def get(self, url):
    return _Response(get_preset(url.rsplit("/", 1)[1]).model_dump(mode="json"))


def _args(**overrides):
  return argparse.Namespace(**{"shape": None, "subtitles": False, "sub_lang": None, **overrides})


def _scene(script, preset_id, sources, **overrides):
  preset = asyncio.run(script.fetch_preset(_FakeClient(), preset_id, _args(**overrides)))
  return script.build_scene(preset, sources)


def _pixels(scene):
  canvas, dest = scene["canvas"], scene["timeline"][0]["slots"][0]["dest"]
  return dest["w"] * canvas["width"], dest["h"] * canvas["height"]


@pytest.mark.parametrize("shape", list(SHAPE_RATIOS))
def test_shape_option_gives_a_zone_with_the_ratio_of_the_shape(script, shape):
  scene = _scene(script, "clipper_video", [MomentSource(moment_id="m", start=0, end=5)], shape=shape)
  slot = scene["timeline"][0]["slots"][0]
  assert slot["shape"] == shape
  width, height = _pixels(scene)
  assert width / height == pytest.approx(SHAPE_RATIOS[shape], rel=0.005)
  parse_scene(scene, SceneLimits())  # même validation que /montage/validate et le lancement


def test_16_9_in_the_portrait_canvas_is_full_width_and_centred_with_the_blur_around(script):
  scene = _scene(script, "clipper_video", [MomentSource(moment_id="m", start=0, end=5)], shape="16:9")
  dest = scene["timeline"][0]["slots"][0]["dest"]
  assert (dest["x"], dest["w"]) == (0.0, 1.0)
  assert dest["h"] == pytest.approx(0.316406, abs=1e-6)
  assert dest["y"] == pytest.approx((1 - dest["h"]) / 2, abs=1e-6)  # fond flou au-dessus et en dessous
  assert scene["background"]["type"] == "blur"


def test_default_clipper_video_is_the_full_9_16_canvas(script):
  scene = _scene(script, "clipper_video", [MomentSource(moment_id="m", start=0, end=5)])
  assert scene["timeline"][0]["slots"][0]["dest"] == {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}
  parse_scene(scene, SceneLimits())


@pytest.mark.parametrize("preset_id", ["clipper_cam_game", "clipper_split"])
def test_other_clipper_presets_pass_validation(script, preset_id):
  parse_scene(_scene(script, preset_id, [MomentSource(moment_id="m", start=0, end=5)]), SceneLimits())


def test_top_and_landscape_scenes_pass_validation(script):
  urls = [UrlSource(url=f"https://e.x/{i}", start=0, end=5) for i in range(3)]
  parse_scene(_scene(script, "top", urls), SceneLimits())
  parse_scene(_scene(script, "landscape_simple", urls[:1]), SceneLimits())


# ── Options de sous-titres ──────────────────────────────────────────────────

def test_subtitle_options_end_up_in_the_scene_and_pass_validation(script):
  args = _args(subtitles=True, sub_lang="en", sub_mode="active_word", sub_style="box", uppercase=True,
               words_per_group=None, static=True, active_scale=1.2, max_words_per_line=None)
  scene = _scene(script, "clipper_video", [MomentSource(moment_id="m", start=0, end=5)], **vars(args))
  track = scene["subtitles"][0]
  assert (track["language"], track["mode"], track["uppercase"], track["animated"], track["active_scale"]) == (
    "en", "active_word", True, False, 1.2)
  assert track["highlight_style"]["type"] == "box"
  parse_scene(scene, SceneLimits())


def test_word_reveal_options_pass_validation(script):
  scene = _scene(script, "clipper_video", [MomentSource(moment_id="m", start=0, end=5)], subtitles=True, sub_mode="word_reveal",
                 words_per_group=3, sub_lang=None, sub_style=None, uppercase=False, static=False, active_scale=None,
                 max_words_per_line=None)
  assert scene["subtitles"][0]["words_per_group"] == 3
  parse_scene(scene, SceneLimits())


@pytest.mark.parametrize("count", [1, 7, 12])
def test_max_words_per_line_option_reaches_the_subtitle_track(script, count):
  scene = _scene(script, "clipper_video", [MomentSource(moment_id="m", start=0, end=5)], subtitles=True,
                 sub_lang=None, sub_mode=None, sub_style=None, uppercase=False, words_per_group=None, static=False,
                 active_scale=None, max_words_per_line=count)
  assert scene["subtitles"][0]["max_words_per_line"] == count
  parse_scene(scene, SceneLimits())


def test_incompatible_subtitle_options_are_refused_by_the_command_line(script, monkeypatch):
  for argv in (["--latest", "--sub-mode", "plain"],                                         # sans --subtitles
               ["--latest", "--subtitles", "--sub-style", "box", "--sub-mode", "plain"],    # box hors active_word/word_reveal
               ["--latest", "--subtitles", "--active-scale", "1.5", "--sub-mode", "active_word"],   # hors bornes
               ["--latest", "--subtitles", "--active-scale", "1.1"],                         # hors active_word
               ["--latest", "--subtitles", "--sub-mode", "active_word", "--words-per-group", "2"],
               ["--latest", "--subtitles", "--words-per-group", "9"],
               ["--latest", "--max-words-per-line", "4"],                                   # sans --subtitles
               ["--latest", "--subtitles", "--max-words-per-line", "0"],                    # hors 1..12
               ["--latest", "--subtitles", "--max-words-per-line", "13"]):
    monkeypatch.setattr(sys, "argv", ["montage_test.py", *argv])
    with pytest.raises(SystemExit) as error:
      script.main()
    assert error.value.code == 2, argv
