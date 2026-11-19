"""Mesure du texte des sous-titres pour placer les pastilles (fonction pure).

Une pastille derrière UN mot d'une ligne demande la position de ce mot : libass
ne la donne pas. On la calcule avec les mêmes fichiers de police que libass
(registre montage/fonts.py), via Pillow comme services/text_render.py, mais avec
la bonne taille :

- libass interprète `Fontsize` comme la hauteur de cellule (winAscent +
  winDescent de la table OS/2), pas comme la taille de l'em que prend Pillow.
  Taille d'em réelle = Fontsize × unitsPerEm / (winAscent + winDescent).
  Vérifié sur des rendus libass réels : largeurs à ~1 % près (Montserrat,
  DejaVu, Bebas) — alors qu'une taille Pillow « brute » se trompait de 15 à 40 %.
- Les largeurs sont des avances (getlength) mesurées à 16× puis ramenées, pour
  ne pas perdre de précision sur de petits corps.
- Position verticale : libass centre la cellule (hauteur = Fontsize) sur le
  point d'ancrage `\\an5` ; la ligne de base est à winAscent sous le haut de la
  cellule. La pastille s'étend de ascender à descender (table hhea) autour de la
  ligne de base — l'emprise visuelle d'une ligne de texte.

Limites assumées : pas de crénage GPOS (libass le applique, Pillow en mode basique
non : écart de quelques pixels sur une ligne, absorbé par la marge de la pastille)
et pas d'emoji (le rendu ASS n'a pas de police emoji de toute façon)."""
import struct
from dataclasses import dataclass
from functools import lru_cache

from PIL import ImageFont

from .fonts import font_path

_SUPERSAMPLE = 16


@dataclass(frozen=True)
class FontMetrics:
  units_per_em: int
  win_ascent: int
  win_descent: int
  hhea_ascent: int
  hhea_descent: int  # positif


@lru_cache(maxsize=None)
def font_metrics(key: str) -> FontMetrics:
  """Lu dans les tables sfnt du fichier (head, hhea, OS/2)."""
  with open(font_path(key), "rb") as f:
    data = f.read()
  tables = {}
  for index in range(struct.unpack(">H", data[4:6])[0]):
    tag, _, offset, _ = struct.unpack(">4sIII", data[12 + 16 * index: 28 + 16 * index])
    tables[tag.decode("latin-1")] = offset
  units = struct.unpack(">H", data[tables["head"] + 18: tables["head"] + 20])[0]
  hhea_ascent, hhea_descent = struct.unpack(">hh", data[tables["hhea"] + 4: tables["hhea"] + 8])
  win_ascent, win_descent = hhea_ascent, -hhea_descent
  if "OS/2" in tables:
    win_ascent, win_descent = struct.unpack(">HH", data[tables["OS/2"] + 74: tables["OS/2"] + 78])
    if win_ascent + win_descent == 0:
      win_ascent, win_descent = hhea_ascent, -hhea_descent
  return FontMetrics(units, win_ascent, win_descent, hhea_ascent, -hhea_descent)


def em_px(key: str, fontsize_px: float) -> float:
  """Taille d'em réelle (px) d'un `Fontsize` ASS donné."""
  metrics = font_metrics(key)
  return fontsize_px * metrics.units_per_em / (metrics.win_ascent + metrics.win_descent)


@lru_cache(maxsize=256)
def _pil_font(path: str, size: int) -> ImageFont.FreeTypeFont:
  return ImageFont.truetype(path, size)


def text_width(key: str, fontsize_px: float, text: str) -> float:
  """Largeur d'avance de `text` (px), espaces compris."""
  if not text:
    return 0.0
  font = _pil_font(font_path(key), max(1, round(em_px(key, fontsize_px) * _SUPERSAMPLE)))
  return font.getlength(text) / _SUPERSAMPLE


@dataclass(frozen=True)
class WordBox:
  """Emprise horizontale d'un mot dans sa ligne centrée sur x = 0."""
  left: float
  width: float


def reserved_gap(key: str, fontsize_px: float, words: list[str], scale: float) -> float:
  """Écart (px) à AJOUTER à chaque espace d'une ligne pour qu'un mot grossi de
  `scale` (autour de son centre) laisse toujours au moins un espace normal à ses
  voisins : le mot déborde de (scale − 1) × sa largeur, la moitié de chaque côté ;
  on réserve la moitié du surplus du mot le plus large de la ligne."""
  if scale <= 1.0 or not words:
    return 0.0
  return (scale - 1.0) * max(text_width(key, fontsize_px, word) for word in words) / 2


def line_layout(key: str, fontsize_px: float, words: list[str], extra_gap: float = 0.0) -> tuple[float, list[WordBox]]:
  """(largeur de la ligne, emprise de chaque mot), ligne centrée sur x = 0.
  La position d'un mot se déduit de la largeur du texte qui le précède
  (« a b ») plus l'espace : c'est ce que libass avance avant de le dessiner.
  `extra_gap` : espace supplémentaire (px) ajouté à CHAQUE espace de la ligne."""
  total = text_width(key, fontsize_px, " ".join(words)) + extra_gap * max(0, len(words) - 1)
  boxes, left = [], -total / 2
  for index, word in enumerate(words):
    before = text_width(key, fontsize_px, " ".join(words[:index]) + " ") + extra_gap * index if index else 0.0
    boxes.append(WordBox(left + before, text_width(key, fontsize_px, word)))
  return total, boxes


def vertical_extent(key: str, fontsize_px: float, center_y: float) -> tuple[float, float]:
  """(haut, bas) en px de l'emprise d'une ligne ancrée en \\an5 à `center_y`."""
  metrics = font_metrics(key)
  scale = em_px(key, fontsize_px) / metrics.units_per_em
  baseline = center_y - fontsize_px / 2 + metrics.win_ascent * scale
  return baseline - metrics.hhea_ascent * scale, baseline + metrics.hhea_descent * scale
