"""Modes et styles de sous-titres (ASS) : génération par mode et par mise en
avant, mesure des mots pour la pastille (comparée à un vrai rendu libass),
validation, et rendus réels courts (portrait et paysage) sur une vidéo générée
localement. Aucun appel payant."""
import asyncio
import re
import subprocess
from dataclasses import replace

import pytest
from PIL import Image

from app.config import MONTAGE_FONTS_DIR
from app.montage import subtitle_metrics as metrics
from app.montage.ass import ClipCaptions, ass_color, build_ass
from app.montage.captions import TimedWord
from app.montage.errors import SceneValidationError
from app.montage.limits import SceneLimits
from app.montage.media import clip_media, probe
from app.montage.planner import build_plan
from app.montage.renderer import render_frame, render_video
from app.montage.validation import parse_scene
from app.montage.variables import ClipVariables

from montage_fixtures import LANDSCAPE, PORTRAIT, clip, scene, subtitle_track

LIMITS = SceneLimits()
WORDS = (TimedWord("Alpha", 1.0, 1.4), TimedWord("Beta", 1.5, 1.9), TimedWord("Gamma", 2.0, 2.4))
CENTER = (540, 1459)  # centre de la zone de subtitle_track() sur un canevas 1080x1920


def _parsed(track=None, canvas=PORTRAIT):
  merged = {**subtitle_track(), **(track or {})}
  return parse_scene(scene(canvas=canvas, subtitles=[merged], clips=[clip(0, 5, source_type="moment", subtitles_enabled=True)]), LIMITS)


def _events(track=None, words=WORDS, canvas=PORTRAIT):
  parsed = _parsed(track, canvas)
  ass = build_ass(parsed, parsed.subtitles[0], [ClipCaptions(0, tuple(words))])
  rows = []
  for line in ass.splitlines():
    if line.startswith("Dialogue:"):
      layer, start, end, style, _, _, _, _, _, text = line[len("Dialogue: "):].split(",", 9)
      rows.append({"layer": int(layer), "start": start, "end": end, "style": style, "text": text})
  return ass, rows


def _texts(rows):
  return [r for r in rows if r["layer"] == 2]


def _plain(text):
  return re.sub(r"\{[^}]*\}", "", text)


# ── Génération ASS par mode ─────────────────────────────────────────────────

def test_karaoke_fill_is_the_historical_behaviour():
  ass, rows = _events({"mode": "karaoke_fill", "animated": False})
  [row] = rows
  assert row["style"] == "Karaoke" and row["layer"] == 2
  assert row["text"] == "{\\an5\\pos(540,1459)}{\\k50}Alpha {\\k50}Beta {\\k70}Gamma"
  assert "Style: Karaoke,Montserrat,77,&H0000D7FF,&H00FFFFFF" in ass  # coloré = highlight_color, avant = style.color


def test_plain_is_one_simple_phrase():
  _, rows = _events({"mode": "plain", "animated": False})
  [row] = rows
  assert row["style"] == "Text" and row["text"] == "{\\an5\\pos(540,1459)}Alpha Beta Gamma" and "\\k" not in row["text"]


def test_word_reveal_shows_one_word_at_a_time_by_default():
  _, rows = _events({"mode": "word_reveal"})
  texts = _texts(rows)
  assert [_plain(r["text"]) for r in texts] == ["Alpha", "Beta", "Gamma"]
  # chacun remplace le précédent : débute quand le mot est prononcé, finit au début du suivant
  assert [(r["start"], r["end"]) for r in texts] == [("0:00:01.00", "0:00:01.50"), ("0:00:01.50", "0:00:02.00"),
                                                      ("0:00:02.00", "0:00:02.70")]
  assert all("\\pos(540,1459)" in r["text"] for r in texts)  # un seul mot : centré


def test_word_reveal_groups_words_which_appear_one_after_the_other_without_moving():
  _, rows = _events({"mode": "word_reveal", "words_per_group": 2})
  alpha, beta, gamma = _texts(rows)
  assert [_plain(r["text"]) for r in (alpha, beta, gamma)] == ["Alpha", "Beta", "Gamma"]
  # Beta apparaît à son tour (1.5 s) mais les deux restent jusqu'à ce que le groupe suivant commence (2.0 s)
  assert (alpha["start"], alpha["end"]) == ("0:00:01.00", "0:00:02.00")
  assert (beta["start"], beta["end"]) == ("0:00:01.50", "0:00:02.00")
  assert gamma["start"] == "0:00:02.00"
  x = lambda r: int(re.search(r"pos\((\d+),", r["text"]).group(1))
  assert x(alpha) < CENTER[0] < x(beta)                                # groupe centré, Alpha à gauche de Beta
  _, boxes = metrics.line_layout("montserrat", 77, ["Alpha", "Beta"])
  assert x(alpha) == round(CENTER[0] + boxes[0].left + boxes[0].width / 2)
  assert x(beta) == round(CENTER[0] + boxes[1].left + boxes[1].width / 2)


def test_active_word_color_shows_the_whole_line_and_one_highlighted_word():
  # statique et sans grossissement : couleur inline sur le mot courant, aucune couche en plus
  _, rows = _events({"mode": "active_word", "animated": False, "active_scale": 1.0})
  texts = _texts(rows)
  assert [(r["start"], r["end"]) for r in texts] == [("0:00:01.00", "0:00:01.50"), ("0:00:01.50", "0:00:02.00"),
                                                      ("0:00:02.00", "0:00:02.70")]
  for index, row in enumerate(texts):
    assert _plain(row["text"]) == "Alpha Beta Gamma"                       # la ligne entière à chaque instant
    colored = re.findall(r"\{\\1c&H00D7FF&\}(\w+)\{", row["text"])
    assert colored == [("Alpha", "Beta", "Gamma")[index]]                  # un seul mot en jaune (0xFFD700 -> BGR)
  assert all(r["layer"] == 2 for r in rows)                                 # ni pastille ni couche du mot actif


def test_active_word_box_draws_a_pill_behind_the_current_word_only():
  _, rows = _events({"mode": "active_word", "animated": False, "active_scale": 1.0,
                     "highlight_style": {"type": "box", "box_color": "0xFF3B30", "box_opacity": 0.8}})
  pills = [r for r in rows if r["layer"] == 1]
  texts = _texts(rows)
  assert [(r["start"], r["end"]) for r in pills] == [(r["start"], r["end"]) for r in texts]  # même découpage que le texte
  assert all("\\1c&H303BFF&" in r["text"] for r in pills)                    # FF3B30 en BGR
  assert all("\\1a&H33&" in r["text"] for r in pills)                       # 0.8 d'opacité -> alpha ASS 0x33
  assert all("\\p1" in r["text"] and " b " in r["text"] for r in pills)    # dessin vectoriel arrondi
  assert all("\\1c" not in t["text"] for t in texts)                        # le texte garde sa couleur
  x = [int(re.search(r"pos\((\d+),", p["text"]).group(1)) for p in pills]
  assert x[0] < x[1] < x[2]                                                 # la pastille suit le mot dans la ligne


def test_uppercase_applies_to_every_mode():
  for mode in ("karaoke_fill", "word_reveal", "active_word", "plain"):
    _, rows = _events({"mode": mode, "uppercase": True})
    assert all(_plain(r["text"]).isupper() for r in _texts(rows)), mode


def test_shadow_is_written_in_the_style():
  ass, _ = _events({"shadow": {"color": "0x112233", "opacity": 0.5, "offset": 0.004}})
  style = next(l for l in ass.splitlines() if l.startswith("Style: Text"))
  fields = style.split(",")
  assert fields[6] == ass_color("0x112233", 0.5) == "&H80332211"          # BackColour (alpha 50 %)
  assert fields[17] == "8"                                                 # Shadow = round(0.004 × 1920) px
  assert next(l for l in _events()[0].splitlines() if l.startswith("Style: Text")).split(",")[17] == "0"


def test_line_box_is_a_background_layer_behind_the_whole_line():
  _, rows = _events({"mode": "plain", "line_box": {"color": "0x000000", "opacity": 0.5, "radius": 0.01, "padding": 0.01}})
  box = next(r for r in rows if r["layer"] == 0)
  text = _texts(rows)[0]
  assert (box["start"], box["end"]) == (text["start"], text["end"])
  assert "\\1a&H80&" in box["text"] and "\\p1" in box["text"]
  total, _ = metrics.line_layout("montserrat", 77, ["Alpha", "Beta", "Gamma"])
  width = max(int(n) for n in re.findall(r" l (\d+) ", box["text"]))     # largeur du dessin
  assert width > total                                                       # la pastille déborde du texte (marge)


def test_line_box_works_in_every_mode():
  for mode in ("karaoke_fill", "word_reveal", "active_word", "plain"):
    _, rows = _events({"mode": mode, "line_box": {}})
    assert any(r["layer"] == 0 for r in rows), mode


POP = "\\fscx85\\fscy85\\t(0,120,\\fscx100\\fscy100)"


def test_every_mode_has_its_own_built_in_animation():
  _, rows = _events({"mode": "karaoke_fill"})
  assert "\\fad(100,0)" in rows[0]["text"]                                  # fondu rapide de la ligne
  _, rows = _events({"mode": "plain"})
  assert "\\fad(150,0)" in rows[0]["text"]                                  # fondu simple
  _, rows = _events({"mode": "word_reveal"})
  assert all(POP in r["text"] for r in _texts(rows)) and not any("\\fad" in r["text"] for r in rows)  # pop de chaque mot
  _, rows = _events({"mode": "active_word"})
  base = [r for r in rows if r["layer"] == 2]
  assert "\\fad(120,0)" in base[0]["text"] and all("\\fad" not in r["text"] for r in base[1:])  # fondu de la ligne, une fois
  assert all("\\fsc" not in r["text"] for r in base)                         # la ligne ne grossit JAMAIS
  overlays = [r for r in rows if r["layer"] == 3]
  assert len(overlays) == 3 and all("\\fscx85" not in r["text"] or "\\t(0,120" in r["text"] for r in overlays)


def test_static_means_no_animation_at_all():
  for mode in ("karaoke_fill", "word_reveal", "active_word", "plain"):
    _, rows = _events({"mode": mode, "animated": False, "active_scale": 1.0})
    text = "".join(r["text"] for r in rows)
    assert "\\fad" not in text and "\\t(" not in text and "\\fsc" not in text, mode


def test_static_active_scale_still_enlarges_the_active_word_without_animation():
  _, rows = _events({"mode": "active_word", "animated": False, "active_scale": 1.2})
  overlays = [r for r in rows if r["layer"] == 3]
  assert len(overlays) == 3 and all("\\fscx120\\fscy120" in r["text"] and "\\t(" not in r["text"] for r in overlays)


def test_animated_active_scale_pops_from_85_percent_of_the_final_size():
  _, rows = _events({"mode": "active_word", "active_scale": 1.1})
  overlays = [r for r in rows if r["layer"] == 3]
  assert all("\\fscx94\\fscy94\\t(0,120,\\fscx110\\fscy110)" in r["text"] for r in overlays)  # 0.85 × 110 %


def test_active_word_never_moves_the_line_whatever_the_scale():
  """Positions calculées UNE fois : tous les textes de base ont la même ancre et
  le même contenu ; le mot actif est seulement rendu transparent dessous."""
  _, rows = _events({"mode": "active_word", "active_scale": 1.25})
  base = [r for r in rows if r["layer"] == 2]
  anchors = {re.search(r"\\pos\(\d+,\d+\)", r["text"]).group(0) for r in base}
  assert anchors == {"\\pos(540,1459)"}
  assert {re.sub(r"\{[^}]*\}", "", r["text"]) for r in base} == {"Alpha Beta Gamma"}
  for index, row in enumerate(base):
    hidden = re.findall(r"\{\\1a&HFF&[^}]*\}(\w+)\{", row["text"])
    assert hidden == [("Alpha", "Beta", "Gamma")[index]]


def test_overlay_word_and_pill_share_the_measured_center():
  _, rows = _events({"mode": "active_word", "active_scale": 1.1, "highlight_style": {"type": "box"}})
  names = ["Alpha", "Beta", "Gamma"]
  _, boxes = metrics.line_layout("montserrat", 77, names, metrics.reserved_gap("montserrat", 77, names, 1.1))  # place réservée au mot grossi
  for index in range(3):
    overlay = [r for r in rows if r["layer"] == 3][index]
    pill = [r for r in rows if r["layer"] == 1][index]
    x_overlay = int(re.search(r"pos\((\d+),", overlay["text"]).group(1))
    x_pill = int(re.search(r"pos\((\d+),", pill["text"]).group(1))
    assert x_overlay == x_pill == round(CENTER[0] + boxes[index].left + boxes[index].width / 2)
    assert (overlay["start"], overlay["end"]) == (pill["start"], pill["end"])
    assert "\\fscx85\\fscy85\\t(0,120,\\fscx100\\fscy100)" in pill["text"]   # la pastille pop depuis son centre


def test_pill_grows_with_the_enlarged_word():
  def width(scale):
    _, rows = _events({"mode": "active_word", "active_scale": scale, "highlight_style": {"type": "box", "box_padding": 0.0}})
    return max(int(n) for n in re.findall(r" l (\d+) ", [r for r in rows if r["layer"] == 1][0]["text"]))
  assert width(1.25) > width(1.0)


def test_word_reveal_pill_pops_from_the_same_center_as_its_word():
  _, rows = _events({"mode": "word_reveal", "highlight_style": {"type": "box"}})
  words = _texts(rows)
  pills = [r for r in rows if r["layer"] == 1]
  assert len(pills) == len(words) == 3
  for word, pill in zip(words, pills):
    assert re.search(r"pos\((\d+),", word["text"]).group(1) == re.search(r"pos\((\d+),", pill["text"]).group(1)
    assert POP in word["text"] and POP in pill["text"]
  assert [(p["start"], p["end"]) for p in pills] == [("0:00:01.00", "0:00:01.50"), ("0:00:01.50", "0:00:02.00"),
                                                      ("0:00:02.00", "0:00:02.70")]


def test_word_reveal_color_highlight_has_no_effect_but_never_moves_words():
  _, rows = _events({"mode": "word_reveal", "words_per_group": 2, "highlight_style": {"type": "color"}})
  assert not any(r["layer"] == 1 for r in rows) and not any("\\1c" in r["text"] for r in rows)


def test_a_pause_splits_lines_and_each_line_gets_its_own_events():
  words = (TimedWord("Un", 1.0, 1.3), TimedWord("deux", 1.4, 1.8), TimedWord("trois", 3.0, 3.4))  # pause > 0.5 s
  _, rows = _events({"mode": "active_word"}, words=words)
  assert [_plain(r["text"]) for r in _texts(rows)] == ["Un deux", "Un deux", "trois"]


def test_landscape_canvas_uses_its_own_pixel_zone():
  _, rows = _events({"mode": "plain", "zone": {"x": 0.1, "y": 0.4, "w": 0.8, "h": 0.2}}, canvas=LANDSCAPE)
  assert "\\pos(960,540)" in rows[0]["text"]


# ── Pistes traduites : tous les modes sur les mots aux temps approximés ──────

@pytest.mark.parametrize("mode", ["karaoke_fill", "word_reveal", "active_word", "plain"])
@pytest.mark.asyncio
async def test_translated_track_uses_approximate_word_timing_in_every_mode(tmp_path, monkeypatch, mode):
  from app.montage import subtitles as subtitles_module
  from app.montage.captions import Phrase

  async def transcript(moment_id, start, end, lease=None):
    return {"id": "t", "words": [{"word": "Hello", "start": 1.0, "end": 1.4}, {"word": "world.", "start": 1.4, "end": 2.0}]}

  async def translated(*args):
    return [Phrase("Bonjour le monde.", 1.0, 2.0)]

  monkeypatch.setattr(subtitles_module, "transcribe_extract", transcript)
  monkeypatch.setattr(subtitles_module, "translated_phrases", translated)
  track = {**subtitle_track("fr"), "mode": mode}
  parsed = parse_scene(scene(subtitles=[track], clips=[clip(0, 5, source_type="moment", subtitles_enabled=True)]), LIMITS)
  path = await subtitles_module.build_subtitles_file(parsed, {0: "en"}, str(tmp_path))
  events = [l for l in open(path, encoding="utf-8").read().splitlines() if l.startswith("Dialogue")]
  shown = " ".join(_plain(l.split(",", 9)[9]) for l in events)
  for word in ("Bonjour", "le", "monde."):
    assert word in shown, mode
  if mode == "word_reveal":
    assert len(events) == 3 and events[1].split(",")[1] > events[0].split(",")[1]  # un mot après l'autre, temps approximés


# ── Mesure des mots ─────────────────────────────────────────────────────────

def test_font_metrics_are_read_from_the_font_tables():
  m = metrics.font_metrics("montserrat")
  assert (m.units_per_em, m.win_ascent, m.win_descent) == (1000, 1109, 270)
  # libass : Fontsize = hauteur de cellule (win) -> l'em réel est plus petit que Fontsize
  assert metrics.em_px("montserrat", 100) == pytest.approx(100 * 1000 / (1109 + 270))


def test_line_layout_is_centred_and_ordered():
  total, boxes = metrics.line_layout("montserrat", 77, ["Alpha", "Beta", "Gamma"])
  assert boxes[0].left == pytest.approx(-total / 2)
  assert boxes[-1].left + boxes[-1].width == pytest.approx(total / 2, abs=1.0)
  assert all(a.left + a.width < b.left for a, b in zip(boxes, boxes[1:]))     # un espace sépare les mots
  assert metrics.text_width("montserrat", 77, "") == 0.0


def test_width_scales_linearly_with_the_font_size():
  assert metrics.text_width("dejavu", 100, "Hello") == pytest.approx(2 * metrics.text_width("dejavu", 50, "Hello"), rel=0.02)


def _libass_frame(ass: str, tmp_path, size, name="frame") -> Image.Image:
  (tmp_path / f"{name}.ass").write_text(ass, encoding="utf-8")
  out = tmp_path / f"{name}.png"
  subprocess.run([
    "ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color=c=black:s={size[0]}x{size[1]}:d=3",
    "-vf", f"subtitles={tmp_path / (name + '.ass')}:fontsdir={MONTAGE_FONTS_DIR}", "-ss", "1.75", "-frames:v", "1", str(out),
  ], check=True)
  return Image.open(out).convert("RGB")


def _bbox(image: Image.Image, predicate):
  mask = Image.new("L", image.size)
  mask.putdata([255 if predicate(p) else 0 for p in image.getdata()])
  return mask.getbbox()


@pytest.mark.parametrize("font", ["montserrat", "dejavu", "bebas"])
@pytest.mark.parametrize("canvas", [PORTRAIT, LANDSCAPE], ids=["portrait", "landscape"])
def test_pill_encloses_the_word_it_highlights_in_a_real_libass_render(tmp_path, font, canvas):
  """Mesure validée contre libass : la pastille contient l'encre du mot (rendu avec
  seulement ce mot en jaune) sans la dépasser de plus que sa marge."""
  words = (TimedWord("Hello", 1.0, 1.7), TimedWord("brave", 1.7, 2.4), TimedWord("world", 2.4, 3.0))
  style = {"font": font, "size": 0.05, "color": "0xFFFFFF", "border": 0.0}
  zone = {"x": 0.05, "y": 0.45, "w": 0.9, "h": 0.1}
  base = {"mode": "active_word", "style": style, "zone": zone, "animated": False, "active_scale": 1.0}

  def frame(name, extra):
    parsed = _parsed({**base, **extra}, canvas)
    ass = build_ass(parsed, parsed.subtitles[0], [ClipCaptions(0, words)])
    return _libass_frame(ass, tmp_path, (canvas["width"], canvas["height"]), name=name)

  yellow = frame("color", {"highlight_color": "0xFFFF00"})
  ink = _bbox(yellow, lambda p: p[0] > 200 and p[1] > 200 and p[2] < 80)
  pill = frame("box", {"highlight_style": {"type": "box", "box_color": "0xFF0000", "box_padding": 0.008, "box_radius": 0.006}})
  box = _bbox(pill, lambda p: p[0] > 200 and p[1] < 60 and p[2] < 60)
  assert ink and box
  pad = round(0.008 * canvas["height"])
  assert box[0] <= ink[0] and box[2] >= ink[2] and box[1] <= ink[1] and box[3] >= ink[3]      # encadre le mot
  assert ink[0] - box[0] <= pad + 0.04 * (ink[2] - ink[0]) + 6                                   # sans excès (marge + ~4 % d'erreur)
  assert box[2] - ink[2] <= pad + 0.04 * (ink[2] - ink[0]) + 6
  assert (box[3] - box[1]) <= (ink[3] - ink[1]) + 2 * pad + 0.5 * canvas["height"] * 0.05      # hauteur d'une ligne, pas plus


# ── Validation ──────────────────────────────────────────────────────────────

def _issues(track):
  with pytest.raises(SceneValidationError) as error:
    parse_scene(scene(subtitles=[{**subtitle_track(), **track}], clips=[clip(0, 5, source_type="moment", subtitles_enabled=True)]), LIMITS)
  return {i.path: i.message for i in error.value.issues}


@pytest.mark.parametrize("mode", ["karaoke_fill", "word_reveal", "active_word", "plain"])
def test_every_mode_is_accepted(mode):
  _parsed({"mode": mode})


def test_unknown_and_legacy_modes_are_rejected_with_the_allowed_values():
  for mode in ("karaoke", "typewriter"):
    message = _issues({"mode": mode})["subtitles[0].mode"]
    assert "Valeur non autorisée" in message and "karaoke_fill" in message and "word_reveal" in message


def test_translated_karaoke_no_longer_exists():
  assert _issues({"translated_karaoke": "phrase"}) == {"subtitles[0].translated_karaoke": "Champ inconnu."}


@pytest.mark.parametrize("value,ok", [(1, True), (3, True), (5, True), (0, False), (6, False)])
def test_words_per_group_is_between_1_and_5(value, ok):
  track = {"mode": "word_reveal", "words_per_group": value}
  if ok:
    assert _parsed(track).subtitles[0].words_per_group == value
  else:
    assert "subtitles[0].words_per_group" in _issues(track)


def test_words_per_group_other_than_1_needs_word_reveal():
  message = _issues({"mode": "active_word", "words_per_group": 3})["subtitles[0].words_per_group"]
  assert "word_reveal" in message and "active_word" in message
  _parsed({"mode": "active_word", "words_per_group": 1})


@pytest.mark.parametrize("mode", ["karaoke_fill", "plain"])
def test_pill_is_refused_in_modes_without_a_highlighted_word(mode):
  message = _issues({"mode": mode, "highlight_style": {"type": "box"}})["subtitles[0].highlight_style.type"]
  assert "active_word" in message and "word_reveal" in message and "line_box" in message


def test_pill_is_accepted_in_active_word_and_word_reveal():
  for mode in ("active_word", "word_reveal"):
    assert _parsed({"mode": mode, "highlight_style": {"type": "box"}}).subtitles[0].highlight_style.type == "box"


@pytest.mark.parametrize("track,path", [
  ({"highlight_style": {"type": "pastille"}}, "subtitles[0].highlight_style.type"),
  ({"highlight_style": {"box_color": "jaune"}}, "subtitles[0].highlight_style.box_color"),
  ({"highlight_style": {"box_opacity": 1.5}}, "subtitles[0].highlight_style.box_opacity"),
  ({"highlight_style": {"box_radius": 0.5}}, "subtitles[0].highlight_style.box_radius"),
  ({"highlight_style": {"box_padding": -0.1}}, "subtitles[0].highlight_style.box_padding"),
  ({"highlight_style": {"couleur": "x"}}, "subtitles[0].highlight_style.couleur"),
  ({"animation": "zoom"}, "subtitles[0].animation"),                    # le champ n'existe plus
  ({"animated": "oui"}, "subtitles[0].animated"),
  ({"active_scale": 0.9}, "subtitles[0].active_scale"),
  ({"active_scale": 1.3}, "subtitles[0].active_scale"),
  ({"uppercase": "oui"}, "subtitles[0].uppercase"),
  ({"shadow": {"offset": 0.5}}, "subtitles[0].shadow.offset"),
  ({"shadow": {"opacity": 2}}, "subtitles[0].shadow.opacity"),
  ({"shadow": {"color": "#000"}}, "subtitles[0].shadow.color"),
  ({"line_box": {"padding": 0.9}}, "subtitles[0].line_box.padding"),
  ({"line_box": {"radius": 0.9}}, "subtitles[0].line_box.radius"),
  ({"line_box": {"opacity": -1}}, "subtitles[0].line_box.opacity"),
  ({"line_box": {"color": "blanc"}}, "subtitles[0].line_box.color"),
  ({"max_words_per_line": 13}, "subtitles[0].max_words_per_line"),
])
def test_invalid_settings_are_reported_with_their_field_path(track, path):
  issues = _issues(track)
  assert path in issues and issues[path]  # message en français non vide


def test_a_complete_valid_track_is_accepted():
  track = _parsed({
    "mode": "active_word", "uppercase": True, "animated": True, "active_scale": 1.2, "highlight_color": "0x00FF00",
    "highlight_style": {"type": "box", "box_color": "0x222222", "box_opacity": 0.9, "box_radius": 0.02, "box_padding": 0.01},
    "shadow": {"color": "0x000000", "opacity": 0.5, "offset": 0.005}, "line_box": {"color": "0x101010", "opacity": 0.4, "radius": 0.02, "padding": 0.012},
  }).subtitles[0]
  assert track.highlight_style.type == "box" and track.line_box.padding == 0.012 and track.shadow.offset == 0.005
  assert track.active_scale == 1.2 and track.animated is True


def test_animated_defaults_to_true_and_active_scale_to_1_08():
  track = _parsed({}).subtitles[0]
  assert track.animated is True and track.active_scale == 1.08
  assert _issues({"animation": "pop"}) == {"subtitles[0].animation": "Champ inconnu."}


# ── Rendus réels courts (ffmpeg + libass) : un par mode, portrait et paysage ─

MODE_TRACKS = {
  "karaoke_fill": {"mode": "karaoke_fill"},
  "word_reveal": {"mode": "word_reveal", "words_per_group": 2, "highlight_style": {"type": "box"}},
  "active_word": {"mode": "active_word", "highlight_style": {"type": "box", "box_color": "0xFF3B30"}, "uppercase": True},
  "plain": {"mode": "plain", "line_box": {}, "shadow": {}},
}


@pytest.fixture(scope="module")
def source_video(tmp_path_factory) -> str:
  path = str(tmp_path_factory.mktemp("subs_source") / "source.mp4")
  subprocess.run([
    "ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=2",
    "-f", "lavfi", "-i", "sine=f=440:d=2", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", path,
  ], check=True)
  return path


@pytest.mark.parametrize("canvas", [PORTRAIT, LANDSCAPE], ids=["portrait", "landscape"])
@pytest.mark.parametrize("mode", sorted(MODE_TRACKS))
def test_real_render_with_each_mode(source_video, tmp_path, mode, canvas):
  words = (TimedWord("Alpha", 0.2, 0.6), TimedWord("Beta", 0.7, 1.1), TimedWord("Gamma", 1.2, 1.7))
  track = {**MODE_TRACKS[mode], "zone": {"x": 0.05, "y": 0.4, "w": 0.9, "h": 0.2}, "style": {"font": "montserrat", "size": 0.05, "border": 0.003}}
  parsed = _parsed(track, canvas)
  clip0 = parsed.timeline[0]
  parsed = parsed.model_copy(update={"timeline": [clip0.model_copy(update={"source": clip0.source.model_copy(update={"start": 0.0, "end": 2.0})})]})
  ass = tmp_path / "subs.ass"
  ass.write_text(build_ass(parsed, parsed.subtitles[0], [ClipCaptions(0, words)]), encoding="utf-8")

  async def run():
    media = await clip_media(source_video)
    plan = build_plan(parsed, [media], [ClipVariables()], LIMITS, subtitles_file=str(ass), fonts_dir=MONTAGE_FONTS_DIR)
    output = str(tmp_path / "final.mp4")
    await render_video(plan, str(tmp_path / "overlays"), output, f"modes-{mode}", lambda progress: None)
    plain = str(tmp_path / "plain.png")
    await render_frame(replace(plan, subtitles_file=None), str(tmp_path / "overlays2"), plain, 0.95, f"modes-{mode}-p")
    return output, plain, await probe(output)

  output, plain, info = asyncio.run(run())
  assert (info.width, info.height) == (canvas["width"], canvas["height"]) and info.duration == pytest.approx(2.0, abs=0.3)
  frame = str(tmp_path / "frame.png")
  subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", output, "-ss", "0.95", "-frames:v", "1", frame], check=True)
  zone = (int(0.05 * canvas["width"]), int(0.4 * canvas["height"]), int(0.95 * canvas["width"]), int(0.6 * canvas["height"]))
  with Image.open(frame) as a, Image.open(plain) as b:
    diff = sum(abs(x - y) for x, y in zip(a.crop(zone).convert("L").tobytes(), b.crop(zone).convert("L").tobytes()))
  assert diff > 20_000, f"{mode} : aucun sous-titre visible dans la zone"


# ── Place réservée au mot grossi (active_scale > 1) ─────────────────────────

NAMES = ["Alpha", "Beta", "Gamma"]


def test_reserved_gap_is_half_the_surplus_of_the_widest_word():
  widest = max(metrics.text_width("montserrat", 77, w) for w in NAMES)
  assert metrics.reserved_gap("montserrat", 77, NAMES, 1.25) == pytest.approx(0.25 * widest / 2)
  assert metrics.reserved_gap("montserrat", 77, NAMES, 1.0) == 0.0
  assert metrics.reserved_gap("montserrat", 77, [], 1.25) == 0.0


def test_line_layout_adds_the_gap_to_every_space_and_stays_centred():
  total0, boxes0 = metrics.line_layout("montserrat", 77, NAMES)
  total, boxes = metrics.line_layout("montserrat", 77, NAMES, 10.0)
  assert total == pytest.approx(total0 + 20.0)                                   # 2 espaces × 10 px
  assert boxes[0].left == pytest.approx(-total / 2)
  assert [b.left - boxes0[i].left for i, b in enumerate(boxes)] == pytest.approx([-10.0, 0.0, 10.0])   # écarts symétriques
  assert [b.width for b in boxes] == [b.width for b in boxes0]                   # les mots eux-mêmes ne changent pas


def test_spaces_are_widened_only_in_active_word_with_a_scale():
  def spacing(track):
    _, rows = _events(track)
    return any("\\fsp" in r["text"] and "\\fsp0" in r["text"] for r in rows)
  assert spacing({"mode": "active_word", "active_scale": 1.15})
  assert not spacing({"mode": "active_word", "active_scale": 1.0})
  for mode in ("karaoke_fill", "word_reveal", "plain"):
    assert not spacing({"mode": mode, "active_scale": 1.25}), mode             # ces modes ne grossissent aucun mot


def test_widened_line_tag_carries_the_computed_gap():
  _, rows = _events({"mode": "active_word", "active_scale": 1.2})
  gap = metrics.reserved_gap("montserrat", 77, NAMES, 1.2)
  base = [r for r in rows if r["layer"] == 2][0]["text"]
  assert f"{{\\fsp{gap:.2f}}} {{\\fsp0}}" in base


def test_gap_grows_with_the_scale():
  def gap(scale):
    _, rows = _events({"mode": "active_word", "active_scale": scale})
    return float(re.search(r"\\fsp([\d.]+)\}", [r for r in rows if r["layer"] == 2][0]["text"]).group(1))
  assert 0 < gap(1.08) < gap(1.15) < gap(1.25)


def test_overlay_line_box_and_pill_use_the_widened_layout():
  _, rows = _events({"mode": "active_word", "active_scale": 1.25, "line_box": {"padding": 0.0}, "highlight_style": {"type": "box"}})
  gap = metrics.reserved_gap("montserrat", 77, NAMES, 1.25)
  total0, _ = metrics.line_layout("montserrat", 77, NAMES)
  box = next(r for r in rows if r["layer"] == 0)
  width = max(int(n) for n in re.findall(r" l (\d+) ", box["text"]))
  assert width >= total0 + 2 * gap                                              # le fond de ligne couvre la ligne ÉLARGIE


def test_a_widened_line_never_exceeds_the_zone():
  words = tuple(TimedWord(w, 1.0 + i * 0.3, 1.25 + i * 0.3) for i, w in enumerate(["Incroyable", "vraiment", "formidable", "extraordinaire", "magnifique"]))
  zone = {"x": 0.05, "y": 0.68, "w": 0.6, "h": 0.12}                         # 648 px : étroite
  _, rows = _events({"mode": "active_word", "active_scale": 1.25, "max_words_per_line": 5, "zone": zone}, words=words)
  zone_px = round(0.6 * 1080)
  lines = {tuple(_plain(r["text"]).split()) for r in rows if r["layer"] == 2}
  assert len(lines) >= 2                                                        # coupée en plusieurs lignes
  for line in lines:
    names = list(line)
    width, _ = metrics.line_layout("montserrat", 77, names, metrics.reserved_gap("montserrat", 77, names, 1.25))
    assert width <= zone_px or len(names) == 1, line                           # jamais plus large que la zone
  assert [w for line in sorted(lines, key=lambda l: _plain(" ".join(l))) for w in line].__len__() == 5   # aucun mot perdu


def test_without_a_scale_the_line_splitting_is_unchanged():
  words = tuple(TimedWord(w, 1.0 + i * 0.3, 1.25 + i * 0.3) for i, w in enumerate(["Incroyable", "vraiment", "formidable", "extraordinaire", "magnifique"]))
  zone = {"x": 0.05, "y": 0.68, "w": 0.6, "h": 0.12}
  _, rows = _events({"mode": "active_word", "active_scale": 1.0, "max_words_per_line": 5, "zone": zone}, words=words)
  assert {_plain(r["text"]) for r in rows if r["layer"] == 2} == {"Incroyable vraiment formidable extraordinaire magnifique"}
