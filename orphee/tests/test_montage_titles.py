"""Title decorations, `below`, the free shape and the ranked list's new options."""
import os

import pytest
from PIL import Image, features

from app.montage.errors import SceneValidationError
from app.montage.fonts import FONTS, font_path
from app.montage.geometry import slot_rects_px
from app.montage.graphemes import clusters
from app.montage.limits import SceneLimits
from app.montage.plan import ClipMedia
from app.montage.planner import build_plan
from app.montage.renderer import render_pngs
from app.montage.scene import Canvas, Rect
from app.montage.title_render import TitleSpec, font_metrics, layout_title, text_width
from app.montage.validation import parse_scene
from app.montage.variables import ClipVariables
from app.services import text_render
from montage_fixtures import clip, ranked_list, scene, text

LIMITS = SceneLimits()
CANVAS = Canvas(width=1080, height=1920, fps=30)
EM = 72


def _spec(kind="plain", words=(), width=950.4, **options) -> TitleSpec:
  return TitleSpec(kind=kind, highlighted=tuple(words), accent="0xF2C94C", accent_text="0x0C0C0E",
                   line_height=1.18, band_width=width, **options)


def _layout(value, spec, align="center"):
  return layout_title(value, spec, font_path("montserrat"), EM, align)


def _width(value):
  return text_width(value, font_path("montserrat"), EM)


def _issues(payload) -> str:
  with pytest.raises(SceneValidationError) as error:
    parse_scene(payload, LIMITS)
  return " | ".join(f"{i.path}: {i.message}" for i in error.value.issues)


def _plan(payload, variables=None):
  parsed = parse_scene(payload, LIMITS)
  media = [ClipMedia(None, 1920, 1080) for _ in parsed.timeline]
  return build_plan(parsed, media, variables or [ClipVariables() for _ in parsed.timeline], LIMITS)


def _title(value="LE CLUTCH LE PLUS FOU", text_id="titre", y=0.08, **overrides):
  return text(text_id, value, y, dest={"x": 0.06, "y": y, "w": 0.88, "align": "center"},
              style={"font": "montserrat", "size": 0.0375}, **overrides)


# ── Layout ───────────────────────────────────────────────────────────────────

def test_line_boxes_and_baselines_follow_the_browser_model():
  layout = _layout("un deux trois quatre cinq six sept huit neuf dix onze douze", _spec())
  ascent, descent = font_metrics(font_path("montserrat"), EM)
  assert len(layout.lines) > 1 and layout.line_height == pytest.approx(1.18 * EM)
  assert ascent + descent > layout.line_height      # Montserrat overflows its line box, as expected
  for index in range(len(layout.lines)):
    expected = index * 1.18 * EM + (1.18 * EM - (ascent + descent)) / 2 + ascent
    assert layout.baseline(index) == pytest.approx(expected)


def test_every_line_fits_and_is_centred():
  layout = _layout("un deux trois quatre cinq six sept huit neuf dix onze douze", _spec(width=500))
  for x, line in zip(layout.line_x, layout.lines):
    assert line.width <= 500.01 and x == pytest.approx((500 - line.width) / 2)


def test_neighbouring_highlighted_words_share_one_background_with_its_side_padding():
  layout = _layout("un deux trois quatre", _spec("highlight", words=(1, 2)))
  (line,) = layout.lines
  (group,) = line.groups
  assert group.width == pytest.approx(_width("deux") + _width(" ") + _width("trois") + 0.5 * EM)
  plain = _layout("un deux trois quatre", _spec()).lines[0].width
  assert line.width == pytest.approx(plain + 0.5 * EM)       # the padding counts in the line width


def test_separate_highlighted_words_have_separate_backgrounds_and_bad_indices_are_ignored():
  (line,) = _layout("un deux trois quatre", _spec("highlight", words=(0, 2, 99))).lines
  assert len(line.groups) == 2


def test_a_highlighted_group_cut_by_a_line_break_gets_one_padded_background_per_line():
  width = _width("AAAA BBBB") + 0.6 * EM
  layout = _layout("AAAA BBBB CCCC", _spec("highlight", words=(1, 2), width=width))
  assert [len(line.groups) for line in layout.lines] == [1, 1]
  assert layout.lines[1].groups[0].width == pytest.approx(_width("CCCC") + 0.5 * EM)


def test_padding_can_push_a_word_to_the_next_line():
  width = _width("AAAA BBBB") + 1
  assert len(_layout("AAAA BBBB", _spec(width=width)).lines) == 1
  assert len(_layout("AAAA BBBB", _spec("box", width=width)).lines) == 2


def test_line_breaks_and_repeated_spaces_count_as_one_space_for_word_indices():
  (line,) = _layout("un\n\n  deux\ttrois", _spec("highlight", words=(2,))).lines
  assert [p.word.text for p in line.words] == ["un", "deux", "trois"]
  assert line.groups[0].x == pytest.approx(line.words[2].x - 0.25 * EM)


@pytest.mark.parametrize("value", ["👨‍👩‍👧", "🇫🇷", "👍🏽", "1️⃣", "é", "❤️"])
def test_composed_characters_are_one_cluster(value):
  assert clusters(value) == [value]


def test_ellipsis_keeps_one_line_that_fits_and_never_cuts_a_cluster():
  value = "Une famille 👨‍👩‍👧 entière 👨‍👩‍👧 réunie pour la finale 🇫🇷🇫🇷🇫🇷"
  for width in range(150, 1100, 37):
    layout = _layout(value, _spec(width=width, ellipsis=True))
    (line,) = layout.lines
    shown = " ".join(p.word.text for p in line.words)
    assert line.width <= width + 0.01
    if shown != value:
      assert shown.endswith("…")
      assert clusters(value)[: len(clusters(shown[:-1]))] == clusters(shown[:-1])


# ── Validation ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", ["plain", "highlight", "box", "outline", "shadow"])
def test_the_five_decorations_are_valid_and_rendered(kind, tmp_path):
  payload = scene(texts=[_title("ÉQUIPE gypsy 🔥", decoration={"type": kind, "words": [1, 2]})])
  plan = _plan(payload)
  render_pngs(plan, str(tmp_path))
  image = Image.open(tmp_path / plan.overlays[0].png.filename)
  assert image.getbbox() is not None
  left, top, right, bottom = image.getchannel("A").getbbox()
  assert left > 0 and top > 0 and right < image.width and bottom < image.height      # nothing clipped


def test_unknown_decoration_type_and_fields_are_refused():
  assert "texts[0].decoration" in _issues(scene(texts=[_title(decoration={"type": "neon"})]))
  assert "texts[0].decoration" in _issues(scene(texts=[_title(decoration={"type": "box", "radius": 2})]))


@pytest.mark.parametrize("texts,expected", [
  ([_title(below={"id": "absent"})], "Aucun texte « absent »"),
  ([_title(below={"id": "titre"})], "sous lui-même"),
  ([_title(text_id="a", below={"id": "b"}), _title(text_id="b", below={"id": "a"})], "boucle"),
])
def test_below_errors_are_explicit(texts, expected):
  message = _issues(scene(texts=texts))
  assert expected in message and ".below.id" in message


def test_below_cannot_name_a_text_of_another_list():
  payload = scene(texts=[_title()], clips=[clip(texts=[_title(text_id="x", below={"id": "titre"})])])
  assert "timeline[0].texts[0].below.id" in _issues(payload)


# ── below ────────────────────────────────────────────────────────────────────

def _block_top(overlay):
  return int(overlay.y) + overlay.png.title.origin_y


@pytest.mark.parametrize("value,lines", [("UN", 1), ("UN\nDEUX TROIS QUATRE CINQ SIX SEPT", 2),
                                         ("QUATRE CINQ SIX SEPT HUIT NEUF DIX ONZE DOUZE TREIZE", 3)])
def test_the_second_title_sits_under_the_rendered_lines_of_the_first(value, lines):
  decoration = {"type": "plain"}
  first = _title(value, decoration=decoration)
  second = _title("second", "second-titre", y=0.0, decoration=decoration, below={"id": "titre", "gap": 8 / 1920})
  second["style"]["size"] = 40 / 1920
  top, under = _plan(scene(texts=[first, second])).overlays
  assert len(layout_title(value, top.png.title, font_path("montserrat"), 72, "center").lines) == lines
  assert _block_top(under) == pytest.approx(0.08 * 1920 + lines * 1.18 * 72 + 8, abs=0.01)


def test_below_follows_variables_clip_by_clip():
  first = _title("{{title}}", decoration={"type": "plain"})
  second = _title("fixe", "second-titre", decoration={"type": "plain"}, below={"id": "titre"})
  payload = scene(clips=[clip(0, 3), clip(0, 3)], texts=[first, second])
  plan = _plan(payload, [ClipVariables(title="court"), ClipVariables(title="un titre " * 8)])
  seconds = [o for o in plan.overlays if o.png.text == "fixe"]
  assert len(seconds) == 2 and _block_top(seconds[1]) > _block_top(seconds[0])


def test_below_also_works_without_decoration():
  second = text("b", "second", 0.0, below={"id": "a", "gap": 0.01})
  first, under = _plan(scene(texts=[text("a", "premier", 0.1), second])).overlays
  assert int(under.y) > int(first.y) + 0.01 * 1920


def test_a_text_with_no_new_field_keeps_the_historical_drawing():
  plan = _plan(scene(texts=[text()]))
  assert plan.overlays[0].png.title is None and plan.overlays[0].y == str(round(0.1 * 1920))


def test_ellipsis_without_decoration_stays_on_one_line():
  value = "@une_tres_longue_signature " * 4
  payload = scene(texts=[text("filigrane", value, 0.5, overflow="ellipsis",
                              dest={"x": 0.0, "y": 0.5, "w": 0.4, "align": "right"},
                              style={"font": "inter", "size": 32 / 1920})])
  png = _plan(payload).overlays[0].png
  assert png.title is None and png.text.endswith("…") and "\n" not in png.text


# ── Free shape ───────────────────────────────────────────────────────────────

def _free(dest, crop):
  return {"shape": "free", "dest": dict(zip("xywh", dest)), "crop": dict(zip("xywh", crop))}


FREE_CASES = {
  "split_third": [_free((0, 0, 1, 0.333333), (0, 0, 0.427148, 0.45)),
                  _free((0, 0.333333, 1, 0.666667), (0.262695, 0, 0.474609, 1))],
  "split_half": [_free((0, 0, 1, 0.5), (0.18359, 0, 0.632813, 1)), _free((0, 0.5, 1, 0.5), (0.18359, 0, 0.632813, 1))],
  "split_moved": [_free((0, 0, 1, 0.41), (0.113, 0, 0.771720, 1)), _free((0, 0.41, 1, 0.59), (0.232, 0, 0.536017, 1))],
  "one_screen": [_free((0.1, 0.2, 0.8, 0.5), (0.2469, 0, 0.50625, 1))],
}


@pytest.mark.parametrize("name", FREE_CASES)
def test_free_shape_cases_are_valid_and_leave_no_seam(name):
  plan = _plan(scene(clips=[clip(slots=FREE_CASES[name])]))
  rects = [layer.dest for layer in plan.clips[0].slots]
  assert all(v % 2 == 0 for r in rects for v in (r.x, r.y, r.w, r.h))
  if len(rects) == 2:
    assert rects[0].y == 0 and rects[0].y + rects[0].h == rects[1].y and rects[1].y + rects[1].h == 1920
  assert not [w for w in plan.warnings if "recadrage" in w]


def test_one_free_slot_is_enough_to_snap_both_screens_to_the_same_edge():
  dests = [Rect(x=0, y=0, w=1, h=0.41), Rect(x=0, y=0.41, w=1, h=0.59)]
  top, bottom = slot_rects_px(dests, CANVAS, free=True)
  assert top.y + top.h == bottom.y and bottom.y + bottom.h == 1920


def test_free_crop_must_match_the_ratio_of_its_zone():
  bad = _free((0.1, 0.2, 0.8, 0.5), (0, 0, 1, 1))
  message = _issues(scene(clips=[clip(slots=[bad])]))
  assert "timeline[0].slots[0].crop" in message and "forme libre" in message


def test_free_zone_too_small_is_refused():
  tiny = _free((0, 0, 0.005, 0.5), (0, 0, 0.003, 1))
  assert "slots[0].dest" in _issues(scene(clips=[clip(slots=[tiny])]))


def test_free_crop_is_corrected_on_a_vertical_source_and_reported():
  parsed = parse_scene(scene(clips=[clip(slots=FREE_CASES["one_screen"])]), LIMITS)
  plan = build_plan(parsed, [ClipMedia("/video.mp4", 1080, 1920)], [ClipVariables()], LIMITS)
  layer = plan.clips[0].slots[0]
  assert (layer.crop_w * 1080) / (layer.crop_h * 1920) == pytest.approx(0.9, rel=0.01)
  assert layer.crop_x >= 0 and layer.crop_x + layer.crop_w <= 1 + 1e-9
  assert any("de la zone" in w for w in plan.warnings)


# ── Ranked list ──────────────────────────────────────────────────────────────

def _items(*ranks, title="Un titre"):
  count = len(ranks)
  return [{"rank": rank, "title": title, "clip": count - 1 - i} for i, rank in enumerate(ranks)]


def _ranked_plan(items, **options):
  payload = scene(clips=[clip(0, 2) for _ in items],
                  components=[ranked_list(items, rank_style={"font": "montserrat", "size": 64 / 1920},
                                          title_style={"font": "montserrat", "size": 44 / 1920}, **options)])
  return _plan(payload)


def test_markers_are_centred_and_titles_start_after_the_widest_one_plus_the_gap(tmp_path):
  plan = _ranked_plan(_items("1.", "💀", "🥇🥈🥉"), rank_align="center", rank_gap=56 / 1080,
                      rank_column_width=0.9)
  overlays = plan.groups[0].overlays
  widest = max(text_width(r, font_path("montserrat"), 64) for r in ("1.", "💀", "🥇🥈🥉"))
  for overlay in overlays:
    spec = overlay.png.title
    left = float(overlay.x) + spec.origin_x
    if overlay.png.text == "Un titre":
      assert left == pytest.approx(widest + 56, abs=0.01)
    else:
      assert left == pytest.approx(0, abs=0.01) and spec.band_width == pytest.approx(widest)
      layout = layout_title(overlay.png.text, spec, font_path("montserrat"), 64, "center")
      assert layout.line_x[0] + layout.lines[0].width / 2 == pytest.approx(widest / 2)


def test_marker_and_title_boxes_are_centred_on_the_same_axis():
  overlays = _ranked_plan(_items("1.", "2."), rank_gap=0.05).groups[0].overlays
  assert overlays
  for overlay in overlays:
    ascent, descent = font_metrics(font_path("montserrat"), overlay.png.size_px)
    offset = float(overlay.y.rsplit("-", 1)[1].strip("()"))          # y = axis − offset
    assert offset - overlay.png.title.origin_y == pytest.approx((ascent + descent) / 2, abs=0.01)


def test_a_long_title_is_cut_on_one_line():
  plan = _ranked_plan(_items("1.", title="beaucoup de mots " * 10), rank_gap=0.05, title_overflow="ellipsis")
  title = [o for o in plan.groups[0].overlays if "mots" in o.png.text][0]
  layout = layout_title(title.png.text, title.png.title, font_path("montserrat"), 44, "left")
  assert len(layout.lines) == 1 and layout.lines[0].words[-1].word.text.endswith("…")
  assert layout.lines[0].width <= title.png.title.band_width + 0.01


def test_item_title_colour_is_used_when_active_and_replaced_when_inactive():
  items = _items("1.", "2.")
  items[0]["title_style"] = {"font": "montserrat", "size": 44 / 1920, "color": "0xFF0000"}
  plan = _ranked_plan(items, highlight_active=True, rank_gap=0.05)
  titles = [(o.png.color, o.opacity) for o in plan.groups[0].overlays if o.png.text == "Un titre"]
  assert ("0xFF0000", 1.0) in titles and ("0x888888", 0.6) in titles


def test_a_ranked_list_with_no_new_option_keeps_the_historical_drawing():
  plan = _ranked_plan(_items("1.", "2."))
  assert all(o.png.title is None for o in plan.groups[0].overlays)


# ── Long composed markers ────────────────────────────────────────────────────

FAMILY_LIST = ("👨‍👩‍👧‍👦", "👩‍👩‍👦‍👦", "👨‍👨‍👧‍👧")      # 7 code points each
FAMILIES = "".join(FAMILY_LIST)


@pytest.mark.parametrize("options", [{}, {"rank_gap": 56 / 1080, "rank_align": "center"}], ids=["historical", "rank_gap"])
def test_three_family_emoji_are_accepted_as_a_marker_and_reach_the_drawing_whole(options, tmp_path):
  assert len(FAMILIES) == 21 and clusters(FAMILIES) == list(FAMILY_LIST)
  plan = _ranked_plan(_items(FAMILIES, "2."), **options)
  markers = [o for o in plan.groups[0].overlays if o.png.text == FAMILIES]
  assert markers
  render_pngs(plan, str(tmp_path))
  assert Image.open(tmp_path / markers[0].png.filename).getchannel("A").getbbox() is not None


def test_three_family_emoji_are_accepted_as_a_clip_rank_marker():
  clips = [clip(0, 2, title="a"), clip(0, 2, title="b", rank_marker=FAMILIES)]
  plan = _plan(scene(clips=clips, components=[ranked_list([], from_clips=True, rank_gap=0.05)]))
  assert any(o.png.text == FAMILIES for o in plan.groups[0].overlays)


def test_both_marker_fields_stop_at_32_code_points():
  def payloads(marker):
    return (
      scene(components=[ranked_list([{"rank": marker, "title": "x", "clip": 0}])]),
      scene(clips=[clip(rank_marker=marker)]),
    )

  for payload in payloads("x" * 32):
    parse_scene(payload, LIMITS)
  items, per_clip = payloads("x" * 33)
  assert "components[0].items[0].rank" in _issues(items)
  assert "timeline[0].rank_marker" in _issues(per_clip)


def test_each_family_is_drawn_as_one_single_glyph():
  """One glyph per family: a split sequence would be four people, four times wider."""
  if not features.check("raqm"):
    pytest.skip("raqm absent de cet environnement")
  one = _width("🔥")
  for family in FAMILY_LIST:
    assert _width(family) == pytest.approx(one)
  assert _width(FAMILIES) == pytest.approx(3 * one)
  # Historical renderer (lists with no new option): same check on its own measure.
  path = font_path("montserrat")
  assert text_render._line_width(FAMILIES, path, 64, 0) == pytest.approx(
    text_render._line_width("🔥🔥🔥", path, 64, 0), abs=2)


# ── Font ─────────────────────────────────────────────────────────────────────

def test_montserrat_extrabold_is_registered_and_heavier_than_bold():
  assert os.path.isfile(FONTS["montserrat-extrabold"].path)
  assert text_width("MONTSERRAT", font_path("montserrat-extrabold"), 72) > _width("MONTSERRAT")


def test_composed_emoji_need_raqm():
  """Without raqm Pillow draws each code point apart: it must be present wherever videos are rendered."""
  if not features.check("raqm"):
    pytest.skip("raqm absent de cet environnement")
  assert _width("👨‍👩‍👧") == pytest.approx(_width("🔥"))


def test_marker_and_title_offsets_are_even_so_the_overlay_truncates_them_alike():
  for overlay in _ranked_plan(_items("1.", "💀", "🥇🥈🥉"), rank_gap=56 / 1080, rank_align="center").groups[0].overlays:
    assert int(overlay.x) % 2 == 0
    assert int(overlay.y.rsplit("-", 1)[1].strip("()")) % 2 == 0


# ── Emoji baseline ───────────────────────────────────────────────────────────

def _ink_bottoms(png_path):
  """(bottom of the white "H", bottom of the "🔥" to its right) in a rendered "H 🔥"."""
  alpha = Image.open(png_path).getchannel("A").point(lambda value: 255 if value > 127 else 0)
  columns = [x for x in range(alpha.width) if alpha.crop((x, 0, x + 1, alpha.height)).getbbox()]
  gap = max(range(1, len(columns)), key=lambda i: columns[i] - columns[i - 1])      # the space between both
  return tuple(
    alpha.crop((left, 0, right + 1, alpha.height)).getbbox()[3]
    for left, right in ((columns[0], columns[gap - 1]), (columns[gap], columns[-1]))
  )


@pytest.mark.parametrize("size", [44, 64, 72, 96])
@pytest.mark.parametrize("where", ["title", "ranked_list"])
def test_an_emoji_hangs_under_the_baseline_like_in_the_browser(where, size, tmp_path):
  """An "H" sits exactly on the baseline; in Chrome on macOS the 🔥 ends 0.125 em below it."""
  style = {"font": "montserrat", "size": size / 1920}
  if where == "title":
    plan = _plan(scene(texts=[_title("H 🔥", decoration={"type": "plain"}) | {"style": style}]))
    overlay = plan.overlays[0]
  else:
    payload = scene(clips=[clip(0, 2)], components=[ranked_list(
      [{"rank": "1.", "title": "H 🔥", "clip": 0}], rank_gap=0.05, title_style=style)])
    plan = _plan(payload)
    overlay = [o for o in plan.groups[0].overlays if o.png.text == "H 🔥"][0]
  render_pngs(plan, str(tmp_path))
  letter, emoji = _ink_bottoms(tmp_path / overlay.png.filename)
  assert emoji - letter == pytest.approx(0.125 * size, abs=1)
