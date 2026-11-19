"""Planificateur, ranked_list, géométrie, aperçu et parsing (purs)."""
import pytest

from app.montage.geometry import PixelRect, cover_scale, crop_aspect, fit_crop_to_shape, rect_px
from app.montage.limits import SceneLimits
from app.montage.media import parse_probe
from app.montage.plan import ClipMedia
from app.montage.planner import build_plan
from app.montage.preview import preview_media, visible_clip_indexes
from app.montage.ranked_list import ItemTiming, item_timings, window_states
from app.montage.renderer import parse_progress_line
from app.montage.scene import Canvas, Rect
from app.montage.timing import clip_windows, display_windows
from app.montage.validation import parse_scene
from app.montage.variables import ClipVariables
from app.services.clipper_errors import ClipperError

from montage_fixtures import clip, ranked_list, scene, text

MEDIA = ClipMedia(path="/m.mp4", width=1920, height=1080)


def _plan(payload, media=None, limits=SceneLimits()):
  parsed = parse_scene(payload, limits)
  count = len(parsed.timeline)
  return build_plan(parsed, media or [MEDIA] * count, [ClipVariables(title=f"T{i}") for i in range(count)], limits)


# ── Géométrie ───────────────────────────────────────────────────────────────

def test_rect_px_rounds_and_can_force_even_sizes():
  canvas = Canvas(width=1080, height=1920, fps=30)
  assert rect_px(Rect(x=0, y=0.5, w=1, h=0.364583), canvas) == PixelRect(0, 960, 1080, 700)
  assert rect_px(Rect(x=0, y=0, w=0.333, h=0.333), canvas, even=True).w % 2 == 0


def test_fit_crop_keeps_center_and_shape_ratio():
  fixed = fit_crop_to_shape(Rect(x=0.25, y=0, w=0.5, h=1), "9:16", 9 / 16)
  assert crop_aspect(fixed, 9 / 16) == pytest.approx(9 / 16)
  assert fixed.x + fixed.w / 2 == pytest.approx(0.5)


def test_cover_scale():
  assert cover_scale(Rect(x=0, y=0, w=0.25, h=0.25), 1920, 1080, PixelRect(0, 0, 1080, 640)) == pytest.approx(2.37, abs=0.01)


# ── Avertissements du plan ──────────────────────────────────────────────────

def test_upscale_beyond_2x_is_a_warning_not_an_error():
  slot = {"shape": "16:9", "dest": {"x": 0, "y": 0, "w": 1, "h": 0.333333}, "crop": {"x": 0, "y": 0, "w": 0.25, "h": 0.25}}
  plan = _plan(scene(clips=[clip(slots=[slot])]))
  assert any("agrandissement x2.4" in w and w.startswith("timeline[0].slots[0]") for w in plan.warnings)


def test_crop_is_adjusted_to_the_real_source_aspect_with_a_warning():
  vertical = ClipMedia(path="/v.mp4", width=1080, height=1920)
  plan = _plan(scene(), media=[vertical])
  assert any("recadrage ajusté" in w for w in plan.warnings)
  assert plan.clips[0].slots[0].crop_h < 1.0


def test_no_warning_for_a_placeholder_clip():
  assert _plan(scene(), media=[ClipMedia(path=None, width=1080, height=1920)]).warnings == ()


def test_typewriter_too_long_after_variable_resolution_falls_back_to_fade():
  payload = scene(texts=[text("t", "{{title}}", animation={"type": "typewriter"})])
  parsed = parse_scene(payload, SceneLimits())
  plan = build_plan(parsed, [MEDIA], [ClipVariables(title="x" * 80)], SceneLimits(max_typewriter_chars=10))
  assert any("typewriter" in w for w in plan.warnings)
  assert len(plan.overlays) == 1 and plan.overlays[0].alpha_filters


def test_typewriter_renders_one_image_per_prefix():
  plan = _plan(scene(texts=[text("t", "Abcd", animation={"type": "typewriter"})]))
  assert [o.png.text for o in plan.overlays] == ["A", "Ab", "Abc", "Abcd"]


def test_global_text_with_variables_is_split_per_clip():
  plan = _plan(scene(clips=[clip(0, 2), clip(0, 3)], texts=[text("t", "{{title}}")]))
  assert [(o.png.text, o.enable) for o in plan.overlays] == [
    ("T0", "between(t,0.0000,2.0000)"), ("T1", "between(t,2.0000,5.0000)"),
  ]


def test_clip_text_first_seconds_is_relative_to_clip_start():
  payload = scene(clips=[clip(0, 2), clip(0, 3, texts=[text("t", "x", timing={"type": "first_seconds", "seconds": 1})])])
  assert _plan(payload).overlays[0].enable == "between(t,2.0000,3.0000)"


def test_display_windows_split_fades_in_the_middle():
  parsed = parse_scene(scene(clips=[clip(0, 4), clip(0, 4, transition_in={"type": "fade", "duration": 1})]), SceneLimits())
  assert display_windows(clip_windows(parsed)) == [(0.0, 3.5), (3.5, 7.0)]


# ── Ranked list ─────────────────────────────────────────────────────────────

def _timings(count: int) -> list[ItemTiming]:
  """Countdown : l'item 0 (rang 1, en haut) joue en dernier."""
  return [ItemTiming(float(count - 1 - i), float(count - i)) for i in range(count)]


def test_no_sliding_window_when_items_fit():
  assert window_states(_timings(5), 5) == []


def test_sliding_window_keeps_the_active_item_centered_like_the_legacy_top():
  # 7 items, 5 visibles : départ sur les 5 derniers, glisse quand l'item actif
  # atteint la 2e position (moteur historique : slides aux items n-4 et n-5).
  assert window_states(_timings(7), 5) == [(0.0, 2), (3.0, 1), (4.0, 0)]


def test_teaser_ends_the_item_active_at_that_time():
  parsed = parse_scene(scene(clips=[clip(0, 4), clip(0, 4)], components=[ranked_list(
    [{"rank": "?", "title": "x"}, {"rank": "1", "title": "y", "clip": 1}, {"rank": "2", "title": "z", "clip": 0}],
    teaser_seconds=1.5,
  )]), SceneLimits())
  timings = item_timings(parsed.components[0], display_windows(clip_windows(parsed)), 8.0)
  assert timings == [ItemTiming(6.5, 8.0), ItemTiming(4.0, 6.5), ItemTiming(0.0, 4.0)]


def test_highlight_produces_active_and_inactive_versions():
  payload = scene(clips=[clip(0, 2), clip(0, 2)], components=[ranked_list(
    [{"rank": "1", "title": "{{title}}", "clip": 1}, {"rank": "2", "title": "{{title}}", "clip": 0}], highlight_active=True,
  )])
  overlays = _plan(payload).groups[0].overlays
  rank_two = [o for o in overlays if o.png.text == "2"]
  assert {o.png.color for o in rank_two} == {"0xFFFFFF", "0x888888"}
  assert any(o.opacity == pytest.approx(0.6) for o in rank_two)
  assert [o.png.text for o in overlays if o.png.color == "0xFFFFFF" and o.png.text.startswith("T")] == ["T1", "T0"]


def test_more_than_five_items_have_dynamic_positions():
  items = [{"rank": str(i + 1), "title": "x", "clip": 6 - i} for i in range(7)]
  overlays = _plan(scene(clips=[clip(0, 1)] * 7, components=[ranked_list(items)])).groups[0].overlays
  assert all("if(lt(t," in o.y for o in overlays)


# ── Aperçu et utilitaires ───────────────────────────────────────────────────

def test_preview_only_decodes_visible_clips():
  parsed = parse_scene(scene(clips=[clip(0, 3), clip(0, 3, transition_in={"type": "fade", "duration": 1}), clip(0, 3)]), SceneLimits())
  assert visible_clip_indexes(parsed, 2.5) == {0, 1}
  media = preview_media(parsed, [MEDIA] * 3, 4.0)
  assert [m.path for m in media] == [None, "/m.mp4", None]


def test_parse_progress_line():
  assert parse_progress_line("out_time_us=5000000\n", 10.0) == 0.5
  assert parse_progress_line("frame=12", 10.0) is None
  assert parse_progress_line("out_time_us=N/A", 10.0) is None


def test_parse_probe():
  info = parse_probe({"streams": [{"codec_type": "video", "width": 1280, "height": 720}, {"codec_type": "audio"}],
                      "format": {"duration": "3.5"}}, "x")
  assert (info.width, info.height, info.duration, info.has_audio) == (1280, 720, 3.5, True)
  with pytest.raises(ClipperError):
    parse_probe({"streams": [{"codec_type": "audio"}]}, "x")
