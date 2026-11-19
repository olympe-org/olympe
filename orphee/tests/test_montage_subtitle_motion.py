"""Sous-titres animés : sur de VRAIS rendus libass, des frames extraites PENDANT
les animations et les transitions (pas seulement après) prouvent que
- les mots voisins du mot actif ne bougent pas d'un pixel ;
- la pastille reste alignée sur le mot (même centre) pendant tout le pop ;
- un mot qui apparaît (word_reveal) pope autour de son propre centre sans bouger.
Portrait et paysage ; fond noir, aucune vidéo, aucun appel payant.

Mesure : masque « texte blanc » = min(G, B) >= 240 (insensible à la couleur de
fond : une pastille rouge ne change pas ce masque, car G et B y valent 0 et le
blanc plein n'est atteint qu'au cœur des lettres)."""
import subprocess

import pytest
from PIL import Image, ImageChops

from app.config import MONTAGE_FONTS_DIR
from app.montage import subtitle_metrics as metrics
from app.montage.ass import ClipCaptions, build_ass
from app.montage.captions import TimedWord
from app.montage.geometry import height_px
from app.montage.limits import SceneLimits
from app.montage.validation import parse_scene

from montage_fixtures import LANDSCAPE, PORTRAIT, clip, scene, subtitle_track

WORDS = (TimedWord("Hello", 1.0, 1.7), TimedWord("brave", 1.7, 2.4), TimedWord("world", 2.4, 3.0))
NAMES = ("Hello", "brave", "world")
STYLE = {"font": "montserrat", "size": 0.05, "color": "0xFFFFFF", "border": 0.003}
ZONE = {"x": 0.05, "y": 0.45, "w": 0.9, "h": 0.1}
# Instants (en secondes après le début d'une tranche) : pendant le pop (120 ms) et après.
OFFSETS = (0.0, 0.03, 0.06, 0.09, 0.15, 0.3)
CANVASES = [pytest.param(PORTRAIT, id="portrait"), pytest.param(LANDSCAPE, id="landscape")]


class Rig:
  """Un rendu libass de la ligne, avec la géométrie mesurée de ses mots."""

  def __init__(self, canvas, tmp_path, track):
    self.canvas, self.tmp = canvas, tmp_path
    merged = {**subtitle_track(), "style": STYLE, "zone": ZONE, **track}
    self.parsed = parse_scene(scene(canvas=canvas, subtitles=[merged], clips=[clip(0, 5, source_type="moment", subtitles_enabled=True)]),
                              SceneLimits())
    self.ass = build_ass(self.parsed, self.parsed.subtitles[0], [ClipCaptions(0, WORDS)])
    self.fontsize = height_px(STYLE["size"], self.parsed.canvas)
    self.center_x = round((ZONE["x"] + ZONE["w"] / 2) * canvas["width"])
    self.center_y = round((ZONE["y"] + ZONE["h"] / 2) * canvas["height"])
    self.outline = height_px(STYLE["border"], self.parsed.canvas)
    scale = merged["active_scale"] if merged["mode"] == "active_word" else 1.0
    self.gap = metrics.reserved_gap("montserrat", self.fontsize, list(NAMES), scale)         # place réservée au mot grossi
    _, self.boxes = metrics.line_layout("montserrat", self.fontsize, list(NAMES), self.gap)
    self.band = (0, self.center_y - self.fontsize * 2, canvas["width"], self.center_y + self.fontsize * 2)

  def word_span(self, index, grow=0.0):
    box = self.boxes[index]
    return (self.center_x + box.left - grow, self.center_x + box.left + box.width + grow)

  def frames(self, name, times):
    """{t: image recadrée sur la bande des sous-titres}, une seule exécution ffmpeg."""
    ass_path = self.tmp / f"{name}.ass"
    ass_path.write_text(self.ass, encoding="utf-8")
    ordered = sorted(set(round(t, 2) for t in times))
    select = "+".join(f"eq(n\\,{round(t * 100)})" for t in ordered)
    left, top, right, bottom = self.band
    out = self.tmp / f"{name}_%03d.png"
    subprocess.run([
      "ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
      f"color=c=black:s={self.canvas['width']}x{self.canvas['height']}:r=100:d={max(ordered) + 0.5}",
      "-vf", f"subtitles={ass_path}:fontsdir={MONTAGE_FONTS_DIR},select={select},crop={right - left}:{bottom - top}:{left}:{top}",
      "-fps_mode", "passthrough", str(out),
    ], check=True)
    return {t: Image.open(self.tmp / f"{name}_{i + 1:03d}.png").convert("RGB") for i, t in enumerate(ordered)}


def _threshold(channel, predicate):
  return channel.point(lambda v: 255 if predicate(v) else 0)


def white(image):
  _, g, b = image.split()
  return ImageChops.darker(_threshold(g, lambda v: v >= 240), _threshold(b, lambda v: v >= 240))


def red(image):
  r, g, b = image.split()
  return ImageChops.darker(ImageChops.darker(_threshold(r, lambda v: v > 200), _threshold(g, lambda v: v < 60)),
                           _threshold(b, lambda v: v < 60))


def green(image):
  r, g, b = image.split()
  return ImageChops.darker(ImageChops.darker(_threshold(g, lambda v: v > 200), _threshold(r, lambda v: v < 80)),
                           _threshold(b, lambda v: v < 80))


def _center(bbox):
  return ((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)


def _region(mask, span, exclude=()):
  """Le masque restreint aux colonnes `span`, avec des plages de colonnes exclues."""
  left, right = max(0, int(span[0]) - 3), min(mask.width, int(span[1]) + 3)
  cropped = mask.crop((left, 0, right, mask.height))
  for x0, x1 in exclude:
    a, b = max(left, int(x0)) - left, min(right, int(x1)) - left
    if b > a:
      cropped.paste(0, (a, 0, b, mask.height))
  return cropped


def _same(a, b):
  return ImageChops.difference(a, b).getbbox() is None


def _grow(rig, index, scale):
  """Colonnes que le mot `index` (grossi, avec sa pastille) peut occuper."""
  pad = height_px(0.006, rig.parsed.canvas) + rig.outline
  grow = rig.boxes[index].width * (scale - 1) / 2 + pad + 6
  return rig.word_span(index, grow)


# ── active_word : voisins immobiles, pastille alignée ───────────────────────

@pytest.mark.parametrize("canvas", CANVASES)
@pytest.mark.parametrize("scale", [1.0, 1.08, 1.15, 1.25])
@pytest.mark.parametrize("pill", [False, True], ids=["couleur", "pastille"])
def test_active_word_never_moves_its_neighbours(tmp_path, canvas, scale, pill):
  track = {"mode": "active_word", "active_scale": scale}
  if pill:
    track["highlight_style"] = {"type": "box", "box_color": "0xFF0000"}
  rig = Rig(canvas, tmp_path, track)
  starts = (1.0, 1.7, 2.4)
  times = {(k, o) for k, s in enumerate(starts) for o in OFFSETS if not (k == 0 and o < 0.15)}  # 1re tranche : la ligne fond (120 ms)
  times |= {(k, -0.01) for k in (1, 2)}                                                       # dernière image avant la transition
  frames = rig.frames("a", [starts[k] + o for k, o in times])
  settled = {k: white(frames[round(starts[k] + 0.3, 2)]) for k in range(3)}
  checked = 0
  for k, offset in sorted(times):
    mask = white(frames[round(starts[k] + offset, 2)])
    for j in range(3):
      if j == k:
        continue
      exclude = [_grow(rig, k, scale)]
      if offset == -0.01:                       # transition : l'ancien mot actif (k-1) a aussi sa pastille/son agrandissement
        exclude.append(_grow(rig, k - 1, scale))
      reference_slice = k if offset != -0.01 else k - 1
      if j == reference_slice:
        continue
      assert _same(_region(mask, rig.word_span(j), exclude), _region(settled[reference_slice], rig.word_span(j), exclude)), \
          f"{NAMES[j]} a bougé : tranche {k}, t={starts[k] + offset:.2f}, échelle {scale}, pastille={pill}"
      checked += 1
  assert checked >= 20


@pytest.mark.parametrize("canvas", CANVASES)
@pytest.mark.parametrize("scale", [1.0, 1.08, 1.15, 1.25])
def test_pill_stays_centred_on_the_word_during_the_whole_animation(tmp_path, canvas, scale):
  base = {"mode": "active_word", "active_scale": scale}
  pill_rig = Rig(canvas, tmp_path, {**base, "highlight_style": {"type": "box", "box_color": "0xFF0000"}})
  ink_rig = Rig(canvas, tmp_path, {**base, "highlight_color": "0x00FF00"})    # même timing : le mot actif en vert
  starts = (1.7, 2.4)                                                            # tranches 2 et 3 (hors fondu de la ligne)
  times = [s + o for s in starts for o in OFFSETS]
  pills = pill_rig.frames("pill", times)
  inks = ink_rig.frames("ink", times)
  for k, start in enumerate(starts, start=1):
    for offset in OFFSETS:
      t = round(start + offset, 2)
      pill, ink = red(pills[t]).getbbox(), green(inks[t]).getbbox()
      assert pill and ink, f"t={t}"
      (pill_x, _), (ink_x, _) = _center(pill), _center(ink)
      assert abs(pill_x - ink_x) <= 3, f"pastille décalée de {pill_x - ink_x:+.1f} px à t={t} (échelle {scale})"
      assert pill[0] <= ink[0] + 1 and pill[2] >= ink[2] - 1 and pill[1] <= ink[1] + 1 and pill[3] >= ink[3] - 1, \
          f"le mot dépasse de la pastille à t={t}"
      # et sur la position mesurée du mot
      assert abs(pill_x - sum(pill_rig.word_span(k)) / 2) <= 4, f"pastille hors de la position mesurée à t={t}"


@pytest.mark.parametrize("canvas", CANVASES)
def test_the_enlarged_word_really_is_larger_than_the_hidden_original(tmp_path, canvas):
  def width(scale):
    rig = Rig(canvas, tmp_path, {"mode": "active_word", "active_scale": scale, "animated": False, "highlight_color": "0x00FF00"})
    bbox = green(rig.frames(f"s{scale}", [2.0])[2.0]).getbbox()
    return bbox[2] - bbox[0]
  assert width(1.25) == pytest.approx(width(1.0) * 1.25, rel=0.06)


@pytest.mark.parametrize("canvas", CANVASES)
def test_overlay_at_scale_1_sits_on_the_slot_of_the_original_word(tmp_path, canvas):
  """Le mot redessiné (couche au-dessus) tombe à ~1-2 px de l'emplacement qu'il aurait eu dans la ligne."""
  inline = Rig(canvas, tmp_path, {"mode": "active_word", "animated": False, "active_scale": 1.0, "highlight_color": "0x00FF00"})
  layer = Rig(canvas, tmp_path, {"mode": "active_word", "animated": True, "active_scale": 1.0, "highlight_color": "0x00FF00"})
  a = green(inline.frames("inline", [2.2])[2.2]).getbbox()     # couleur inline : position exacte de libass
  b = green(layer.frames("layer", [2.2])[2.2]).getbbox()       # couche mesurée, après le pop (animation finie)
  assert max(abs(x - y) for x, y in zip(a, b)) <= 2


# ── word_reveal : pop autour de son propre centre ───────────────────────────

@pytest.mark.parametrize("canvas", CANVASES)
@pytest.mark.parametrize("pill", [False, True], ids=["sans pastille", "avec pastille"])
def test_word_reveal_pops_around_its_own_centre_without_moving_anything(tmp_path, canvas, pill):
  track = {"mode": "word_reveal", "words_per_group": 2}
  if pill:
    track["highlight_style"] = {"type": "box", "box_color": "0xFF0000"}
  rig = Rig(canvas, tmp_path, track)
  # groupe [Hello, brave] : « brave » apparaît à 1.7 s, « Hello » est déjà là depuis 1.0 s
  _, group = metrics.line_layout("montserrat", rig.fontsize, ["Hello", "brave"])    # word_reveal : pas d'écart réservé
  rig.boxes = list(group) + [None]
  times = [1.7 - 0.01] + [1.7 + o for o in OFFSETS]
  frames = rig.frames("reveal", times)
  settled = frames[round(1.7 + 0.3, 2)]
  hello_span, brave_span = rig.word_span(0), rig.word_span(1)
  reference_hello = _region(white(frames[1.69]), hello_span)
  reference_center = _center(white(settled).crop(tuple(int(v) for v in (brave_span[0] - 3, 0, brave_span[1] + 3, rig.band[3] - rig.band[1]))).getbbox())
  for offset in OFFSETS:
    t = round(1.7 + offset, 2)
    mask = white(frames[t])
    assert _same(_region(mask, hello_span), reference_hello), f"« Hello » a bougé à t={t}"            # voisin immobile
    box = white(frames[t]).crop((int(brave_span[0]) - 3, 0, int(brave_span[1]) + 3, mask.height)).getbbox()
    assert box, f"« brave » absent à t={t}"
    assert abs(_center(box)[0] - reference_center[0]) <= 2 and abs(_center(box)[1] - reference_center[1]) <= 2, \
        f"« brave » se déplace pendant son pop (t={t})"
    if pill:
      pill_box = red(frames[t]).getbbox()
      assert pill_box and abs(_center(pill_box)[0] - sum(brave_span) / 2) <= 4, f"pastille décalée à t={t}"


@pytest.mark.parametrize("canvas", CANVASES)
def test_word_reveal_one_word_at_a_time_stays_centred_during_the_pop(tmp_path, canvas):
  rig = Rig(canvas, tmp_path, {"mode": "word_reveal", "highlight_style": {"type": "box", "box_color": "0xFF0000"}})
  frames = rig.frames("one", [1.7 + o for o in OFFSETS])
  centers = [_center(red(frames[round(1.7 + o, 2)]).getbbox())[0] for o in OFFSETS]
  assert max(centers) - min(centers) <= 3          # la pastille ne bouge pas d'un bout à l'autre du pop
  _, boxes = metrics.line_layout("montserrat", rig.fontsize, ["brave"])
  assert abs(centers[-1] - rig.center_x) <= 3      # un mot seul : centré sur la zone


# ── Modes à fondu : la ligne ne bouge pas non plus ──────────────────────────

@pytest.mark.parametrize("mode", ["karaoke_fill", "plain"])
@pytest.mark.parametrize("canvas", CANVASES)
def test_fading_lines_keep_their_geometry(tmp_path, canvas, mode):
  fading = Rig(canvas, tmp_path, {"mode": mode})
  static = Rig(canvas, tmp_path, {"mode": mode, "animated": False})
  # opacité du fondu : monte de 0 à 1 ; la forme (bbox des pixels non noirs) ne change jamais
  early = fading.frames(f"{mode}_fade", [1.0 + 0.03, 1.0 + 0.3])
  reference = static.frames(f"{mode}_static", [1.3])[1.3]
  def ink(image):
    return image.convert("L").point(lambda v: 255 if v > 40 else 0).getbbox()
  settled = ink(early[1.3])
  assert settled == ink(reference)
  partial = ink(early[1.03])
  assert partial is None or all(abs(a - b) <= 2 for a, b in zip(partial, settled)) or partial[2] - partial[0] <= settled[2] - settled[0]


# ── Le mot grossi ne touche jamais ses voisins ──────────────────────────────

RATIOS: list = []   # relevé des écarts mesurés (affiché avec -s)


def _ink_edges(mask, span, margin):
  """(bord gauche, bord droit) de l'encre blanche dans les colonnes `span` ± marge."""
  left = max(0, int(span[0]) - margin)
  box = mask.crop((left, 0, min(mask.width, int(span[1]) + margin), mask.height)).getbbox()
  return (left + box[0], left + box[2]) if box else None


@pytest.mark.parametrize("canvas", CANVASES)
@pytest.mark.parametrize("scale", [1.08, 1.15, 1.25])
def test_enlarged_word_never_touches_its_neighbours(tmp_path, canvas, scale):
  """Frames réelles, pendant le pop ET après : entre l'encre du mot grossi (vert) et celle de
  chaque voisin (blanc), il reste au moins ~un espace normal (mesuré sur la même ligne sans
  grossissement), et jamais moins de quelques pixels."""
  reference = Rig(canvas, tmp_path, {"mode": "active_word", "active_scale": 1.0, "animated": False, "highlight_color": "0x00FF00"})
  rig = Rig(canvas, tmp_path, {"mode": "active_word", "active_scale": scale, "highlight_color": "0x00FF00"})
  starts = (1.0, 1.7, 2.4)
  ref_frames = {k: reference.frames(f"ref{k}", [starts[k] + 0.3])[round(starts[k] + 0.3, 2)] for k in range(3)}
  times = [s + o for s in starts for o in (0.06, 0.09, 0.15, 0.3)]
  frames = rig.frames(f"gap{scale}", times)
  margin = 40
  checked = 0
  for k, start in enumerate(starts):
    ref_ink, ref_mask = green(ref_frames[k]).getbbox(), white(ref_frames[k])
    for offset in (0.06, 0.09, 0.15, 0.3):
      if k == 0 and offset < 0.15:
        continue                                                               # la ligne fond encore (120 ms) : texte pas encore blanc plein
      image = frames[round(start + offset, 2)]
      ink, mask = green(image).getbbox(), white(image)
      assert ink, f"mot actif absent (tranche {k}, +{offset})"
      for j in (k - 1, k + 1):
        if not 0 <= j < 3:
          continue
        edges = _ink_edges(mask, rig.word_span(j), margin)
        ref_edges = _ink_edges(ref_mask, reference.word_span(j), margin)
        # espace d'encre à encre : à droite du mot actif (j > k) ou à sa gauche (j < k)
        gap = edges[0] - ink[2] if j > k else ink[0] - edges[1]
        normal = ref_edges[0] - ref_ink[2] if j > k else ref_ink[0] - ref_edges[1]
        RATIOS.append((canvas["width"], scale, offset, gap, normal))
        assert gap >= 3, f"le mot grossi touche « {NAMES[j]} » ({gap} px) : échelle {scale}, tranche {k}, +{offset}"
        if offset >= 0.15:                                                     # pop terminé : taille finale
          assert gap >= 0.8 * normal, f"espace réduit à {gap} px (normal : {normal} px), échelle {scale}, tranche {k}"
        checked += 1
  assert checked >= 12


@pytest.mark.parametrize("canvas", CANVASES)
@pytest.mark.parametrize("scale", [1.08, 1.15, 1.25])
def test_widened_line_stays_inside_its_zone_and_centred(tmp_path, canvas, scale):
  rig = Rig(canvas, tmp_path, {"mode": "active_word", "active_scale": scale, "highlight_color": "0x00FF00"})
  image = rig.frames(f"zone{scale}", [2.0])[2.0]
  ink = ImageChops.lighter(white(image), green(image)).getbbox()
  zone_left, zone_right = ZONE["x"] * canvas["width"], (ZONE["x"] + ZONE["w"]) * canvas["width"]
  assert ink[0] >= zone_left and ink[2] <= zone_right
  assert abs((ink[0] + ink[2]) / 2 - rig.center_x) <= 6                             # la ligne élargie reste centrée
