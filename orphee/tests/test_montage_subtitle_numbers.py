"""Nombres dans les sous-titres : les jetons Whisper d'un même nombre (« 1 »,
« 500 ») deviennent UN mot, dans tous les modes et aussi pour les temps
approximatifs des pistes traduites. Cas réels du moment 4 (« 1 500 » était
coupé en deux dans le premier rendu) et cas voisins."""
import re
import subprocess

import pytest
from PIL import Image, ImageChops

from app.config import MONTAGE_FONTS_DIR
from app.montage import subtitle_metrics as metrics
from app.montage import subtitles as subtitles_module
from app.montage.ass import ClipCaptions, build_ass
from app.montage.captions import Phrase, TimedWord, approximate_words, merge_number_tokens, merge_number_words, split_lines
from app.montage.limits import SceneLimits
from app.montage.validation import parse_scene

from montage_fixtures import LANDSCAPE, PORTRAIT, clip, scene, subtitle_track


def _tokens(sentence: str) -> list[str]:
  return merge_number_tokens(sentence.split())


@pytest.mark.parametrize("sentence,expected", [
  ("we are sending 1 500 drones", ["we", "are", "sending", "1 500", "drones"]),         # le cas du moment 4
  ("2 000 000 dollars", ["2 000 000", "dollars"]),
  ("a prize of 250,000 dollars", ["a", "prize", "of", "250,000", "dollars"]),            # déjà un seul jeton
  ("a prize of 250 , 000 dollars", ["a", "prize", "of", "250,000", "dollars"]),
  ("a prize of 250, 000 dollars", ["a", "prize", "of", "250,000", "dollars"]),
  ("it is 3 .5 times", ["it", "is", "3.5", "times"]),
  ("it is 3.5 times", ["it", "is", "3.5", "times"]),
  ("won $ 250,000 today", ["won", "$250,000", "today"]),
  ("won $ 250 000 today", ["won", "$250 000", "today"]),
  ("won € 1 500 today", ["won", "€1 500", "today"]),
  ("up 50 % now", ["up", "50%", "now"]),
  ("10 K views", ["10K", "views"]),
  ("2 M subscribers", ["2M", "subscribers"]),
  ("a 1 v 1 fight", ["a", "1v1", "fight"]),
  ("a 1v1 fight", ["a", "1v1", "fight"]),                                                 # déjà collé
  ("10K views", ["10K", "views"]),
])
def test_tokens_of_one_number_become_one_word(sentence, expected):
  assert _tokens(sentence) == expected


@pytest.mark.parametrize("sentence", [
  "in 2020 500 people came",           # 2020 n'est pas un début de groupe de milliers
  "10 20 30",                          # pas des groupes de 3 chiffres
  "1 5",                               # idem
  "call 911 now",                      # un seul nombre
  "I have 100 apples and 3 pears",
  "level 5 boss",
  "we won. 500 people cheered",        # fin de phrase : pas de fusion
])
def test_other_numbers_and_words_are_left_alone(sentence):
  assert _tokens(sentence) == sentence.split()


def test_real_whisper_tokens_of_moment_4_are_merged_with_first_start_and_last_end():
  words = [TimedWord("sending", 851.32, 851.32), TimedWord("1", 851.32, 852.10), TimedWord("500", 852.10, 852.10),
           TimedWord("drones", 852.10, 852.70)]
  merged = merge_number_words(words)
  assert [(w.text, w.start, w.end) for w in merged] == [("sending", 851.32, 851.32), ("1 500", 851.32, 852.10), ("drones", 852.10, 852.70)]


def test_a_long_pause_or_a_sentence_end_between_tokens_prevents_the_merge():
  assert [w.text for w in merge_number_words([TimedWord("1", 0, 0.2), TimedWord("500", 2.0, 2.4)])] == ["1", "500"]
  assert [w.text for w in merge_number_words([TimedWord("1", 0, 0.2, breaks_after=True), TimedWord("500", 0.3, 0.6)])] == ["1", "500"]


def test_merged_block_keeps_the_sentence_break_of_its_last_token():
  [word] = merge_number_words([TimedWord("1", 0, 0.2), TimedWord("500", 0.2, 0.6, breaks_after=True)])
  assert (word.text, word.breaks_after) == ("1 500", True)


def test_a_symbol_and_its_number_keep_the_symbol_attached():
  words = [TimedWord("$", 1.0, 1.1), TimedWord("250,000", 1.1, 1.8), TimedWord("dollars", 1.9, 2.3)]
  assert [w.text for w in merge_number_words(words)] == ["$250,000", "dollars"]


def test_merging_is_idempotent():
  words = [TimedWord("sending", 0, 0.3), TimedWord("1", 0.3, 0.5), TimedWord("500", 0.5, 0.9)]
  once = merge_number_words(words)
  assert merge_number_words(once) == once


# ── Un seul mot dans tous les traitements ───────────────────────────────────

WORDS = (TimedWord("sending", 1.0, 1.3), TimedWord("1", 1.4, 1.7), TimedWord("500", 1.7, 2.1), TimedWord("drones", 2.2, 2.6))


def _events(track, words=WORDS, canvas=PORTRAIT):
  merged = {**subtitle_track(), **track}
  parsed = parse_scene(scene(canvas=canvas, subtitles=[merged], clips=[clip(0, 5, source_type="moment", subtitles_enabled=True)]), SceneLimits())
  ass = build_ass(parsed, parsed.subtitles[0], [ClipCaptions(0, tuple(merge_number_words(list(words))))])
  return [l.split(",", 9) for l in ass.splitlines() if l.startswith("Dialogue")]


def _plain(text):
  return re.sub(r"\{[^}]*\}", "", text)


def test_line_splitting_counts_a_number_as_one_word():
  lines = split_lines(merge_number_words(list(WORDS)), max_words=2)
  assert [[w.text for w in line] for line in lines] == [["sending", "1 500"], ["drones"]]   # pas ["sending", "1"], ["500", "drones"]


def test_karaoke_fill_colours_the_number_as_one_word():
  [event] = _events({"mode": "karaoke_fill", "animated": False})
  assert "{\\k" in event[9] and re.findall(r"\\k\d+\}([^{]+)", event[9]) == ["sending ", "1 500 ", "drones"]


def test_word_reveal_shows_the_number_at_once():
  texts = [_plain(e[9]) for e in _events({"mode": "word_reveal"}) if e[0].endswith(" 2")]
  assert texts == ["sending", "1 500", "drones"]


def test_active_word_highlights_the_whole_number():
  rows = _events({"mode": "active_word", "animated": False, "active_scale": 1.0})
  assert [re.findall(r"\\1c&H00D7FF&\}([^{]+)\{", e[9]) for e in rows if e[0].endswith(" 2")] == [["sending"], ["1 500"], ["drones"]]


def test_active_word_overlay_and_pill_cover_the_whole_number():
  rows = _events({"mode": "active_word", "highlight_style": {"type": "box"}})
  overlay = [e for e in rows if e[0].endswith(" 3")][1]
  assert _plain(overlay[9]) == "1 500"
  _, boxes = metrics.line_layout("montserrat", 77, ["sending", "1 500", "drones"])
  assert int(re.search(r"pos\((\d+),", overlay[9]).group(1)) == round(540 + boxes[1].left + boxes[1].width / 2)
  assert boxes[1].width > metrics.text_width("montserrat", 77, "500")          # la mesure porte sur « 1 500 » entier


def test_translated_track_merges_numbers_before_approximating_word_times():
  words = approximate_words(Phrase("Il envoie 1 500 drones.", 10.0, 13.0))
  assert [w.text for w in words] == ["Il", "envoie", "1 500", "drones."]
  assert words[0].start == 10.0 and words[-1].end == pytest.approx(13.0)
  total = sum(len(w.text) for w in words)
  for word in words:                                                              # durée au prorata de la longueur (« 1 500 » = 5 caractères)
    assert word.end - word.start == pytest.approx(3.0 * len(word.text) / total)


@pytest.mark.asyncio
async def test_the_full_pipeline_merges_before_translation_and_ass(tmp_path, monkeypatch):
  """Transcription → fusion → traduction → ASS, avec les jetons réels du moment 4."""
  seen = {}

  async def transcript(moment_id, start, end, lease=None):
    return {"id": "t1", "words": [{"word": w.text, "start": 851.0 + w.start, "end": 851.0 + w.end} for w in WORDS]}

  async def translated(extract_id, words, source, target):
    seen["source_words"] = [w.text for w in words]
    return [Phrase("Nous envoyons 1 500 drones.", words[0].start, words[-1].end)]

  monkeypatch.setattr(subtitles_module, "transcribe_extract", transcript)
  monkeypatch.setattr(subtitles_module, "translated_phrases", translated)
  track = {**subtitle_track("fr"), "mode": "word_reveal"}
  parsed = parse_scene(scene(subtitles=[track], clips=[clip(851.0, 856.0, source_type="moment", subtitles_enabled=True)]), SceneLimits())
  path = await subtitles_module.build_subtitles_file(parsed, {0: "en"}, str(tmp_path))
  assert seen["source_words"] == ["sending", "1 500", "drones"]                  # le texte envoyé à la traduction
  shown = [_plain(l.split(",", 9)[9]) for l in open(path, encoding="utf-8").read().splitlines() if l.startswith("Dialogue")]
  assert shown == ["Nous", "envoyons", "1 500", "drones."]                        # un seul mot « 1 500 » à l'écran


# ── Rendu réel : le nombre est mis en avant d'un seul bloc ───────────────────

@pytest.mark.parametrize("canvas", [PORTRAIT, LANDSCAPE], ids=["portrait", "landscape"])
def test_real_render_highlights_and_encloses_the_whole_number(tmp_path, canvas):
  style = {"font": "montserrat", "size": 0.05, "color": "0xFFFFFF", "border": 0.0}
  zone = {"x": 0.05, "y": 0.45, "w": 0.9, "h": 0.1}

  def frame(name, extra):
    parsed = parse_scene(scene(canvas=canvas, subtitles=[{**subtitle_track(), "style": style, "zone": zone, "mode": "active_word",
                                                           "animated": False, "active_scale": 1.0, **extra}],
                               clips=[clip(0, 5, source_type="moment", subtitles_enabled=True)]), SceneLimits())
    ass = tmp_path / f"{name}.ass"
    ass.write_text(build_ass(parsed, parsed.subtitles[0], [ClipCaptions(0, tuple(merge_number_words(list(WORDS))))]), encoding="utf-8")
    out = tmp_path / f"{name}.png"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color=c=black:s={canvas['width']}x{canvas['height']}:d=3",
                    "-vf", f"subtitles={ass}:fontsdir={MONTAGE_FONTS_DIR}", "-ss", "1.9", "-frames:v", "1", str(out)], check=True)
    return Image.open(out).convert("RGB")

  def bbox(image, keep):
    r, g, b = image.split()
    masks = [c.point(lambda v, k=k: 255 if k(v) else 0) for c, k in zip((r, g, b), keep)]
    return ImageChops.darker(ImageChops.darker(masks[0], masks[1]), masks[2]).getbbox()

  ink = bbox(frame("ink", {"highlight_color": "0x00FF00"}), (lambda v: v < 80, lambda v: v > 200, lambda v: v < 80))
  pill = bbox(frame("pill", {"highlight_style": {"type": "box", "box_color": "0xFF0000"}}), (lambda v: v > 200, lambda v: v < 60, lambda v: v < 60))
  fontsize = round(0.05 * canvas["height"])
  expected = metrics.text_width("montserrat", fontsize, "1 500")
  assert ink[2] - ink[0] == pytest.approx(expected, rel=0.08)                      # « 1 » ET « 500 » colorés ensemble
  assert metrics.text_width("montserrat", fontsize, "500") < (ink[2] - ink[0]) * 0.8
  assert pill[0] <= ink[0] and pill[2] >= ink[2]                                    # la pastille entoure tout le nombre
