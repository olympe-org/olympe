"""Scene fields added for the new front: video margin (px, left/right, colour background only), scene
transition, watermark, per-extract title / subtitle / marker, and the ranking derived from the extracts (`from_clips`)."""
import pytest

from app.montage.errors import SceneValidationError
from app.montage.geometry import PixelRect, apply_side_margins
from app.montage.limits import SceneLimits
from app.montage.plan import ClipMedia
from app.montage.planner import build_plan
from app.montage.presets import get_preset, scene_from_preset, template_from_scene
from app.montage.ranking import items_from_clips
from app.montage.scene import Scene, UrlSource
from app.montage.timing import clip_windows, total_duration
from app.montage.validation import parse_scene
from app.montage.variables import ClipVariables

from montage_fixtures import clip, ranked_list, scene

LIMITS = SceneLimits()
MEDIA = ClipMedia(path="/m.mp4", width=1920, height=1080)
COLOR = {"type": "color", "color": "0x101010"}


def _issues(payload: dict) -> dict[str, str]:
  with pytest.raises(SceneValidationError) as exc:
    parse_scene(payload, LIMITS)
  return {issue.path: issue.message for issue in exc.value.issues}


def _plan(payload: dict):
  parsed = parse_scene(payload, LIMITS)
  count = len(parsed.timeline)
  return build_plan(parsed, [MEDIA] * count, [ClipVariables(title=f"T{i}") for i in range(count)], LIMITS)


def _ranking_clips(count: int = 3, **overrides) -> list[dict]:
  return [clip(i * 10.0, i * 10.0 + 5.0, title=f"Titre {i}", **overrides) for i in range(count)]


# ── Video margin ─────────────────────────────────────────────────────────────

def test_video_margin_requires_a_color_background():
  issues = _issues(scene(video_margin={"left": 40, "right": 40}))     # blurred background by default
  assert "fond de couleur" in issues["video_margin"]


def test_video_margin_with_a_color_background_is_valid_and_defaults_to_zero():
  assert parse_scene(scene(background=COLOR, video_margin={"left": 40, "right": 0}), LIMITS).video_margin.left == 40
  assert parse_scene(scene(), LIMITS).video_margin.left == 0          # 0 everywhere: accepted even with the blur


def test_video_margin_only_has_left_and_right():
  issues = _issues(scene(background=COLOR, video_margin={"left": 10, "top": 10}))
  assert any(path.startswith("video_margin") for path in issues)


def test_video_margin_cannot_cover_the_whole_width():
  assert "inférieures à la largeur" in _issues(scene(background=COLOR, video_margin={"left": 540, "right": 540}))["video_margin"]


def test_margins_shrink_the_video_keeping_its_ratio_and_centering_it():
  full = PixelRect(0, 656, 1080, 608)                                  # 16:9 pleine largeur
  shrunk = apply_side_margins(full, 1080, 60, 60, "16:9")
  assert (shrunk.x, shrunk.w) == (60, 960)
  assert shrunk.h == 540 and shrunk.y == 656 + (608 - 540) // 2       # 16:9 ratio kept, centred in the zone


def test_margins_never_enlarge_a_layer_that_already_clears_them():
  narrow = PixelRect(100, 0, 800, 450)
  assert apply_side_margins(narrow, 1080, 40, 40, "16:9") == narrow


def test_the_plan_applies_margins_to_every_layer():
  plan = _plan(scene(background=COLOR, video_margin={"left": 60, "right": 60}))
  layer = plan.clips[0].slots[0]
  assert layer.dest.x == 60 and layer.dest.w == 960


# ── Scene transition ─────────────────────────────────────────────────────────

def test_scene_transition_overlaps_every_clip_but_the_first():
  payload = scene(clips=[clip(0, 6), clip(0, 6), clip(0, 6)], transition={"enabled": True, "duration": 0.5})
  parsed = parse_scene(payload, LIMITS)
  assert [w.fade_in for w in clip_windows(parsed)] == [0.0, 0.5, 0.5]
  assert total_duration(parsed) == pytest.approx(17.0)


def test_disabled_scene_transition_changes_nothing():
  parsed = parse_scene(scene(clips=[clip(0, 6), clip(0, 6)], transition={"enabled": False, "duration": 1.5}), LIMITS)
  assert total_duration(parsed) == pytest.approx(12.0)


def test_a_clips_own_transition_wins_over_the_scene_one():
  payload = scene(clips=[clip(0, 6), clip(0, 6, transition_in={"type": "cut"}), clip(0, 6, transition_in={"type": "fade", "duration": 1.0})],
                  transition={"enabled": True, "duration": 0.5})
  assert [w.fade_in for w in clip_windows(parse_scene(payload, LIMITS))] == [0.0, 0.0, 1.0]


def test_scene_transition_longer_than_a_clip_points_at_the_setting():
  issues = _issues(scene(clips=[clip(0, 1), clip(0, 1)], transition={"enabled": True, "duration": 1.5}))
  assert "transition.duration" in issues


def test_scene_transition_duration_is_bounded():
  assert any(p.startswith("transition.duration") for p in _issues(scene(transition={"enabled": True, "duration": 9})))


# ── Filigrane ───────────────────────────────────────────────────────────────

def test_enabled_watermark_needs_a_text():
  assert "watermark.text" in _issues(scene(watermark={"enabled": True, "text": "  "}))


def test_watermark_opacity_is_a_percentage():
  assert any(p.startswith("watermark.opacity_pct") for p in _issues(scene(watermark={"enabled": True, "text": "@a", "opacity_pct": 150})))


def test_watermark_is_drawn_bottom_left_in_montserrat_with_its_opacity():
  plan = _plan(scene(watermark={"enabled": True, "text": "@ma_chaine", "color": "0xFF0000", "opacity_pct": 40}))
  mark = plan.overlays[-1]
  assert mark.png.text == "@ma_chaine" and mark.png.font_key == "montserrat" and mark.png.color == "0xFF0000"
  assert mark.opacity == pytest.approx(0.4)
  assert mark.x == str(round(0.03 * 1080))
  assert mark.y == f"{1920 - round(0.03 * 1920)}-overlay_h"            # at the bottom, with a 3% margin of the frame
  assert mark.enable is None                                           # the whole video


def test_disabled_watermark_draws_nothing():
  assert _plan(scene(watermark={"enabled": False, "text": "@a"})).overlays == ()


# ── Ranking derived from the extracts ────────────────────────────────────────

def test_clip_title_subtitle_and_marker_are_accepted_and_bounded():
  parsed = parse_scene(scene(clips=[clip(title="Mon titre", subtitle="Sous-titre", rank_marker="🔥")]), LIMITS)
  assert parsed.timeline[0].rank_marker == "🔥"
  assert any(p.endswith("rank_marker") for p in _issues(scene(clips=[clip(rank_marker="x" * 40)])))


def test_ranking_lists_place_1_at_the_top_and_plays_it_last():
  parsed = parse_scene(scene(clips=_ranking_clips(3), components=[ranked_list([], from_clips=True)]), LIMITS)
  items = items_from_clips(parsed)
  assert [i.rank for i in items] == ["1.", "2.", "3."]                 # default marker: the place and a dot
  assert [i.clip for i in items] == [2, 1, 0]                          # place 1 is the LAST clip
  assert [i.title for i in items] == ["Titre 2", "Titre 1", "Titre 0"]


def test_free_markers_replace_the_default_one():
  clips = _ranking_clips(2)
  clips[0]["rank_marker"] = "🥈"
  clips[1]["rank_marker"] = "🥇"
  items = items_from_clips(parse_scene(scene(clips=clips, components=[ranked_list([], from_clips=True)]), LIMITS))
  assert [i.rank for i in items] == ["🥇", "🥈"]


def test_from_clips_forbids_hand_written_items():
  payload = scene(clips=_ranking_clips(2), components=[ranked_list([{"rank": "1", "title": "x", "clip": 0}], from_clips=True)])
  assert "components[0].items" in _issues(payload)


def test_the_rank_variable_is_the_place_number_without_marker():
  from app.montage.clip_context import clip_ranks
  parsed = parse_scene(scene(clips=_ranking_clips(3), components=[ranked_list([], from_clips=True)]), LIMITS)
  assert clip_ranks(parsed) == ["3", "2", "1"]


def test_pending_places_show_their_marker_alone_until_their_clip_plays():
  plan = _plan(scene(clips=_ranking_clips(2), components=[ranked_list([], from_clips=True)]))
  overlays = plan.groups[0].overlays
  markers = [o for o in overlays if o.png.text in ("1.", "2.")]
  titles = [o for o in overlays if o.png.text.startswith("Titre")]
  assert all(o.enable is None for o in markers)                        # markers visible from the start
  assert all(o.enable and o.enable.startswith("gte(t,") for o in titles)   # titles revealed when their clip starts
  start_of_place_1 = next(o for o in titles if o.png.text == "Titre 1").enable
  assert "5.0000" in start_of_place_1                                  # place 1 (the last clip) comes after the first


def test_titles_are_variable_checked():
  assert any(p.endswith("title") for p in _issues(scene(clips=[clip(title="{{inconnue}}")])))


# ── Gabarits ────────────────────────────────────────────────────────────────

def test_a_personal_preset_keeps_scene_options_but_not_per_clip_texts():
  payload = scene(background=COLOR, video_margin={"left": 30, "right": 30}, transition={"enabled": True, "duration": 0.4},
                  watermark={"enabled": True, "text": "@a"}, clips=_ranking_clips(2, rank_marker="★"),
                  components=[ranked_list([], from_clips=True)])
  template = template_from_scene(parse_scene(payload, LIMITS))
  assert template.video_margin.left == 30 and template.transition.enabled and template.watermark.text == "@a"
  assert "title" not in template.clip_template.model_dump() and "rank_marker" not in template.clip_template.model_dump()
  assert template.components[0].from_clips is True


def test_presets_still_build_valid_scenes():
  preset = get_preset("top")
  sources = [UrlSource(url=f"https://www.youtube.com/watch?v=abc{i}", start=0, end=5) for i in range(3)]
  built = scene_from_preset(preset, sources)
  assert isinstance(built, Scene) and built.video_margin.left == 0 and built.watermark.enabled is False
  parse_scene(built.model_dump(mode="json"), LIMITS)
