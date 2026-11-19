"""Schéma de scène v1 + validation sémantique (montage/validation.py) —
cas valides et invalides, chaque limite, chaque format de canevas, format
des chemins d'erreur et messages en français."""
import pytest

from app.montage.errors import SceneValidationError
from app.montage.limits import SceneLimits
from app.montage.timing import clip_windows, total_duration
from app.montage.validation import parse_scene

from montage_fixtures import (
  CAM_SLOT, CROP_916, GAME_SLOT, LANDSCAPE, PORTRAIT, clip, ranked_list, scene, slot, subtitle_track, text,
)

LIMITS = SceneLimits()


def _issues(payload: dict, limits: SceneLimits = LIMITS) -> dict[str, str]:
  with pytest.raises(SceneValidationError) as exc:
    parse_scene(payload, limits)
  return {issue.path: issue.message for issue in exc.value.issues}


# ── Cas valides ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("canvas", [PORTRAIT, LANDSCAPE])
def test_minimal_scene_is_valid_for_every_allowed_canvas(canvas):
  parsed = parse_scene(scene(canvas=canvas), LIMITS)
  assert parsed.canvas.width == canvas["width"]
  assert parsed.background.type == "blur"


def test_full_scene_with_every_feature_is_valid():
  payload = scene(
    background={"type": "color", "color": "0x101010"},
    texts=[
      text("watermark", "@ma_chaine", y=0.95, timing={"type": "always"}),
      text("intro", "{{title}}", animation={"type": "typewriter"}, timing={"type": "first_seconds", "seconds": 3}),
      text("outro", "Fin", animation={"type": "slide-left", "duration": 0.4}, timing={"type": "range", "start": 6, "end": 9}),
    ],
    subtitles=[subtitle_track()],
    components=[ranked_list(
      [{"rank": "1", "title": "{{title}}", "clip": 1}, {"rank": "2", "title": "Deux", "clip": 0},
       {"rank": "?", "title": "Bientôt", "clip": None}],
      highlight_active=True, teaser_seconds=2.0,
    )],
    clips=[
      clip(0, 5, source_type="moment", subtitles_enabled=True, texts=[text("rank", "#{{rank}} — {{channel}}")]),
      clip(10, 16, transition_in={"type": "fade", "duration": 0.5},
           slots=[{"shape": "9:16", "dest": {"x": 0, "y": 0, "w": 1, "h": 1}, "crop": CROP_916}]),
    ],
  )
  parsed = parse_scene(payload, LIMITS)
  assert len(parsed.timeline) == 2


def test_two_slots_cam_and_game_are_valid():
  parse_scene(scene(clips=[clip(slots=[CAM_SLOT, GAME_SLOT])]), LIMITS)


def test_timeline_durations_account_for_fade_overlap():
  parsed = parse_scene(scene(clips=[clip(0, 5), clip(0, 4, transition_in={"type": "fade", "duration": 1.0})]), LIMITS)
  windows = clip_windows(parsed)
  assert (windows[1].start, windows[1].end) == (4.0, 8.0)
  assert total_duration(parsed) == 8.0


# ── Structure (Pydantic) : chemins et messages ──────────────────────────────

def test_errors_are_returned_as_a_list_with_field_paths():
  bad_slot = {**slot("16:9"), "crop": {"x": 0, "y": 0, "w": 0.5, "h": 1}}
  issues = _issues(scene(clips=[clip(), clip(), clip(slots=[bad_slot])]))
  assert "timeline[2].slots[0].crop" in issues
  assert "ratio" in issues["timeline[2].slots[0].crop"]


def test_missing_field_message_is_in_french():
  payload = scene()
  del payload["canvas"]["fps"]
  assert _issues(payload) == {"canvas.fps": "Champ obligatoire."}


def test_unknown_field_is_rejected():
  assert _issues(scene(claude=True)) == {"claude": "Champ inconnu."}


def test_unknown_animation_is_rejected():
  issues = _issues(scene(texts=[text(animation={"type": "zoom"})]))
  assert "texts[0].animation.type" in issues
  assert "Valeur non autorisée" in issues["texts[0].animation.type"]


def test_union_tag_is_stripped_from_paths():
  issues = _issues(scene(background={"type": "color", "color": "rouge"}))
  assert issues == {"background.color": "Couleur invalide (format attendu : 0xRRGGBB)."}


def test_unknown_background_type_is_reported():
  issues = _issues(scene(background={"type": "video"}))
  assert "Type inconnu" in issues["background"]


def test_more_than_two_slots_is_rejected():
  slot = clip()["slots"][0]
  issues = _issues(scene(clips=[clip(slots=[slot, slot, slot])]))
  assert "timeline[0].slots" in issues


def test_empty_timeline_is_rejected():
  assert "timeline" in _issues(scene(clips=[]))


def test_more_than_one_subtitle_track_is_rejected():
  assert "subtitles" in _issues(scene(subtitles=[subtitle_track(), subtitle_track("en")]))


# ── Sémantique ──────────────────────────────────────────────────────────────

def test_canvas_format_not_allowed():
  issues = _issues(scene(canvas={"width": 720, "height": 1280, "fps": 30}))
  assert "non autorisé" in issues["canvas"]


def test_canvas_fps_not_allowed():
  assert "canvas.fps" in _issues(scene(canvas={"width": 1080, "height": 1920, "fps": 60}))


def test_custom_canvas_format_from_limits():
  limits = SceneLimits(canvas_formats=((720, 1280),))
  parse_scene(scene(canvas={"width": 720, "height": 1280, "fps": 30}), limits)


def test_zone_outside_canvas_is_rejected():
  overflowing = {**slot("16:9"), "dest": {"x": 0.5, "y": 0, "w": 0.6, "h": 0.189844}}  # au bon ratio, mais déborde
  issues = _issues(scene(clips=[clip(slots=[overflowing])]))
  assert issues == {"timeline[0].slots[0].dest": "La zone dépasse à droite (x + w > 1)."}


def test_text_dest_outside_canvas_is_rejected():
  issues = _issues(scene(texts=[text(dest={"x": 0.5, "y": 0.1, "w": 0.7})]))
  assert "texts[0].dest" in issues


def test_unknown_font_is_rejected():
  issues = _issues(scene(texts=[text(style={"font": "comic-sans", "size": 0.04})]))
  assert "Police inconnue" in issues["texts[0].style.font"]


def test_crop_coherence_uses_known_source_aspect():
  vertical_source_full_crop = clip(slots=[{"shape": "9:16", "dest": {"x": 0, "y": 0, "w": 1, "h": 1}, "crop": {"x": 0, "y": 0, "w": 1, "h": 1}}])
  with pytest.raises(SceneValidationError):
    parse_scene(scene(clips=[vertical_source_full_crop]), LIMITS)
  parse_scene(scene(clips=[vertical_source_full_crop]), LIMITS, source_aspects={0: 9 / 16})


def test_unknown_variable_is_a_validation_error():
  issues = _issues(scene(texts=[text(value="{{titre}} par {{channel}}")]))
  assert issues == {"texts[0].text": "Variable(s) inconnue(s) : titre."}


def test_unknown_variable_in_ranked_item_is_rejected():
  issues = _issues(scene(components=[ranked_list([{"rank": "{{rang}}", "title": "x", "clip": 0}])]))
  assert "components[0].items[0].rank" in issues


def test_end_before_start_is_rejected():
  assert "timeline[0].source" in _issues(scene(clips=[clip(5, 5)]))


def test_range_timing_end_before_start():
  issues = _issues(scene(texts=[text(timing={"type": "range", "start": 3, "end": 2})]))
  assert issues == {"texts[0].timing": "La fin doit être après le début."}


def test_clip_text_starting_after_clip_end():
  issues = _issues(scene(clips=[clip(0, 5, texts=[text(timing={"type": "range", "start": 6, "end": 8})])]))
  assert "timeline[0].texts[0].timing" in issues


def test_duplicate_text_ids():
  assert "texts" in _issues(scene(texts=[text("a"), text("a")]))


def test_fade_on_first_clip_is_rejected():
  issues = _issues(scene(clips=[clip(transition_in={"type": "fade"})]))
  assert "timeline[0].transition_in" in issues


def test_fade_longer_than_a_clip_is_rejected():
  issues = _issues(scene(clips=[clip(0, 1), clip(0, 5, transition_in={"type": "fade", "duration": 1.5})]))
  assert "timeline[1].transition_in" in issues


def test_subtitles_enabled_without_track():
  issues = _issues(scene(clips=[clip(source_type="moment", subtitles_enabled=True)]))
  assert "timeline[0].subtitles_enabled" in issues


def test_subtitles_on_url_source_are_rejected():
  issues = _issues(scene(subtitles=[subtitle_track()], clips=[clip(subtitles_enabled=True)]))
  assert "clipper" in issues["timeline[0].subtitles_enabled"]


def test_ranked_item_linked_to_missing_clip():
  issues = _issues(scene(components=[ranked_list([{"rank": "1", "title": "x", "clip": 3}])]))
  assert "components[0].items[0].clip" in issues


def test_ranked_items_cannot_share_a_clip():
  items = [{"rank": "1", "title": "x", "clip": 0}, {"rank": "2", "title": "y", "clip": 0}]
  assert "components[0].items[1].clip" in _issues(scene(components=[ranked_list(items)]))


def test_teaser_requires_teaser_seconds():
  issues = _issues(scene(components=[ranked_list([{"rank": "?", "title": "x"}])]))
  assert "components[0].teaser_seconds" in issues


def test_only_one_teaser():
  items = [{"rank": "?", "title": "x"}, {"rank": "!", "title": "y"}]
  assert "components[0].items" in _issues(scene(components=[ranked_list(items, teaser_seconds=1)]))


def test_rank_column_wider_than_zone():
  issues = _issues(scene(components=[ranked_list([], rank_column_width=0.99)]))
  assert "components[0].rank_column_width" in issues


# ── Limites ─────────────────────────────────────────────────────────────────

def test_max_clips_limit():
  issues = _issues(scene(clips=[clip(), clip(), clip()]), SceneLimits(max_clips=2))
  assert "Trop de clips" in issues["timeline"]


def test_max_total_duration_limit():
  issues = _issues(scene(clips=[clip(0, 30), clip(0, 40)]), SceneLimits(max_total_seconds=60))
  assert "trop longue" in issues["timeline"]


def test_max_global_texts_limit():
  issues = _issues(scene(texts=[text("a"), text("b")]), SceneLimits(max_global_texts=1))
  assert "texts" in issues


def test_max_clip_texts_limit():
  issues = _issues(scene(clips=[clip(texts=[text("a"), text("b")])]), SceneLimits(max_clip_texts=1))
  assert "timeline[0].texts" in issues


def test_max_text_length_limit_ignores_variable_tags():
  limits = SceneLimits(max_text_length=5)
  parse_scene(scene(texts=[text(value="{{title}} ok")]), limits)
  assert "texts[0].text" in _issues(scene(texts=[text(value="beaucoup trop long")]), limits)


def test_max_typewriter_chars_limit():
  limits = SceneLimits(max_typewriter_chars=4)
  issues = _issues(scene(texts=[text(value="Bonjour", animation={"type": "typewriter"})]), limits)
  assert "Typewriter" in issues["texts[0].animation"]


# ── Ratio de la zone (dest) et du recadrage (crop) = ratio de la forme ──────
# Le moteur remplit `dest` sans déformer (object-fit: cover) : une zone d'un
# autre ratio rognerait silencieusement le recadrage choisi. Refusé en amont.

def _with_dest(shape: str, dest: dict, canvas=PORTRAIT) -> dict:
  return scene(canvas=canvas, clips=[clip(slots=[{**slot(shape, canvas), "dest": dest}])])


def test_full_canvas_dest_for_a_16_9_layer_is_rejected():
  """Le bug d'origine : forme 16:9 mais zone = tout le canevas 9:16."""
  issues = _issues(_with_dest("16:9", {"x": 0, "y": 0, "w": 1, "h": 1}))
  message = issues["timeline[0].slots[0].dest"]
  assert "ratio de la forme 16:9" in message
  assert "1080×1920 px" in message and "0.562" in message and "1.778" in message
  assert "h = 0.316406 avec w = 1" in message  # la correction proposée est la bonne


@pytest.mark.parametrize("shape,height", [("16:9", 0.316406), ("4:5", 0.703125), ("1:1", 0.5625), ("9:16", 1.0)])
def test_dest_with_the_shape_ratio_is_accepted(shape, height):
  y = round((1 - height) / 2, 6)
  parse_scene(_with_dest(shape, {"x": 0, "y": y, "w": 1, "h": height}), LIMITS)


@pytest.mark.parametrize("shape,height", [("16:9", 0.7), ("4:5", 0.5), ("1:1", 0.4), ("9:16", 0.5)])
def test_dest_with_another_ratio_is_rejected_for_every_shape(shape, height):
  issues = _issues(_with_dest(shape, {"x": 0, "y": 0, "w": 1, "h": height}))
  assert f"ratio de la forme {shape}" in issues["timeline[0].slots[0].dest"]


def test_dest_ratio_is_measured_in_canvas_pixels_not_in_normalised_units():
  # 1920x1080 : w=1,h=1 est un 16:9 parfait ; le même rectangle sur un canevas portrait ne l'est pas.
  parse_scene(_with_dest("16:9", {"x": 0, "y": 0, "w": 1, "h": 1}, LANDSCAPE), LIMITS)
  assert "timeline[0].slots[0].dest" in _issues(_with_dest("16:9", {"x": 0, "y": 0, "w": 1, "h": 1}))


def test_dest_tolerance_is_about_one_percent():
  exact = 1080 / (16 / 9) / 1920  # 0.316406...
  parse_scene(_with_dest("16:9", {"x": 0, "y": 0, "w": 1, "h": exact * 1.009}), LIMITS)   # 0,9 % : toléré
  parse_scene(_with_dest("16:9", {"x": 0, "y": 0, "w": 1, "h": exact * 0.991}), LIMITS)
  assert "timeline[0].slots[0].dest" in _issues(_with_dest("16:9", {"x": 0, "y": 0, "w": 1, "h": exact * 1.02}))   # 2 % : refusé
  assert "timeline[0].slots[0].dest" in _issues(_with_dest("16:9", {"x": 0, "y": 0, "w": 1, "h": exact * 0.98}))


def test_every_bad_layer_is_reported_with_its_own_path():
  bad = {**slot("16:9"), "dest": {"x": 0, "y": 0, "w": 1, "h": 0.5}}
  issues = _issues(scene(clips=[clip(), clip(slots=[CAM_SLOT, {**GAME_SLOT, "dest": {"x": 0, "y": 0.4, "w": 1, "h": 0.6}}]), clip(slots=[bad])]))
  assert set(issues) == {"timeline[1].slots[1].dest", "timeline[2].slots[0].dest"}


def test_dest_without_fix_that_fits_has_no_impossible_suggestion():
  # w=0.2, h=1 pour un 16:9 : « h = ... avec w = 0.2 » tient, mais « w = ... avec h = 1 » (>1) ne doit pas être proposé.
  message = _issues(_with_dest("16:9", {"x": 0, "y": 0, "w": 0.2, "h": 1}))["timeline[0].slots[0].dest"]
  assert "avec w = 0.2" in message and "avec h = 1" not in message


def test_crop_ratio_is_measured_in_source_pixels_with_a_one_percent_tolerance():
  exact_w = (9 / 16) / (16 / 9)  # crop 9:16 pleine hauteur d'une source 16:9
  vertical = lambda crop_w: scene(clips=[clip(slots=[{**slot("9:16"), "crop": {"x": 0, "y": 0, "w": crop_w, "h": 1}}])])
  parse_scene(vertical(exact_w * 1.009), LIMITS)
  message = _issues(vertical(exact_w * 1.03))["timeline[0].slots[0].crop"]
  assert "ratio de la forme 9:16" in message and "source supposée 16:9" in message


def test_crop_message_names_the_real_source_ratio_when_known():
  full_crop = scene(clips=[clip(slots=[{**slot("16:9"), "crop": {"x": 0, "y": 0, "w": 1, "h": 1}}])])
  with pytest.raises(SceneValidationError) as error:
    parse_scene(full_crop, LIMITS, source_aspects={0: 9 / 16})  # vraie source verticale
  assert "source de ratio 0.562" in error.value.issues[0].message
  assert error.value.issues[0].path == "timeline[0].slots[0].crop"
