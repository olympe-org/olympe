"""Schéma de scène v1 (Pydantic) — une scène décrit entièrement une vidéo.

Conventions (voir orphee/docs/montage_scene_v1.md) :
- coordonnées et tailles de zones normalisées dans [0, 1], rapportées au canevas ;
- `size` et `border` des textes : fraction de la HAUTEUR du canevas ;
- couleurs au format `0xRRGGBB` ;
- temps en secondes.

Ce module ne contient que la STRUCTURE (types, bornes simples). Les règles
qui croisent plusieurs champs (zones dans le canevas, polices au registre,
crops cohérents, limites, variables) sont dans montage/validation.py, pour
renvoyer toutes les erreurs d'un coup avec leur chemin."""
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

from .constants import (
  DEFAULT_BORDER_COLOR, DEFAULT_INACTIVE_COLOR, DEFAULT_MAX_WORDS_PER_LINE, DEFAULT_TEXT_COLOR,
  COLOR_PATTERN, MAX_AUDIO_VOLUME, MAX_SLOTS_PER_CLIP, MAX_SUBTITLE_TRACKS, MAX_TRANSITION_SECONDS,
  MAX_BOX_PADDING, MAX_BOX_RADIUS, MAX_SHADOW_OFFSET, MAX_WORDS_PER_GROUP, MAX_WORDS_PER_LINE_LIMIT,
  ACTIVE_SCALE_MAX, ACTIVE_SCALE_MIN, DEFAULT_ACTIVE_SCALE,
  DEFAULT_FADE_SECONDS, MAX_RANK_MARKER_LENGTH, MAX_VIDEO_MARGIN_PX, MAX_WATERMARK_LENGTH, WATERMARK_DEFAULT_OPACITY_PCT,
  Align, AnimationType, HighlightType, Shape, SubtitleMode,
)
from .fonts import DEFAULT_FONT_KEY

Unit = Annotated[float, Field(ge=0.0, le=1.0)]
PositiveUnit = Annotated[float, Field(gt=0.0, le=1.0)]
Color = Annotated[str, Field(pattern=COLOR_PATTERN)]
Seconds = Annotated[float, Field(ge=0.0)]


class _Model(BaseModel):
  model_config = ConfigDict(extra="forbid")


# ── Géométrie ────────────────────────────────────────────────────────────────

class Rect(_Model):
  """Zone normalisée (x, y = coin haut-gauche)."""
  x: Unit
  y: Unit
  w: PositiveUnit
  h: PositiveUnit


class TextDest(_Model):
  """Bande horizontale [x, x+w] dans laquelle le texte est aligné ; `y` =
  haut de la boîte du texte. Un texte plus large que `w` passe à la ligne."""
  x: Unit
  y: Unit
  w: PositiveUnit
  align: Align = "center"


# ── Textes ───────────────────────────────────────────────────────────────────

class TextStyle(_Model):
  font: str = DEFAULT_FONT_KEY
  size: PositiveUnit
  color: Color = DEFAULT_TEXT_COLOR
  border: Unit = 0.0
  border_color: Color = DEFAULT_BORDER_COLOR
  opacity: Unit = 1.0


class Animation(_Model):
  type: AnimationType = "none"
  # None = durée par défaut du type (constants.DEFAULT_ANIMATION_SECONDS).
  duration: Optional[Annotated[float, Field(gt=0.0, le=10.0)]] = None


class TimingAlways(_Model):
  type: Literal["always"] = "always"


class TimingRange(_Model):
  type: Literal["range"] = "range"
  start: Seconds
  end: Seconds


class TimingFirstSeconds(_Model):
  type: Literal["first_seconds"] = "first_seconds"
  seconds: Annotated[float, Field(gt=0.0)]


Timing = Annotated[Union[TimingAlways, TimingRange, TimingFirstSeconds], Field(discriminator="type")]


class TextElement(_Model):
  """Texte global (timing en temps de la vidéo finale) ou de clip (timing
  relatif au début du clip). Peut contenir des variables {{...}}."""
  id: Annotated[str, Field(min_length=1, max_length=64)]
  text: str
  dest: TextDest
  style: TextStyle
  animation: Animation = Animation()
  timing: Timing = TimingAlways()


# ── Fond ─────────────────────────────────────────────────────────────────────

class BackgroundBlur(_Model):
  type: Literal["blur"] = "blur"


class BackgroundColor(_Model):
  type: Literal["color"] = "color"
  color: Color


Background = Annotated[Union[BackgroundBlur, BackgroundColor], Field(discriminator="type")]


# ── Sous-titres ──────────────────────────────────────────────────────────────

class SubtitleStyle(_Model):
  font: str = DEFAULT_FONT_KEY
  size: PositiveUnit
  color: Color = DEFAULT_TEXT_COLOR
  border: Unit = 0.0
  border_color: Color = DEFAULT_BORDER_COLOR


# Rayon, marge et décalage : fraction de la HAUTEUR du canevas (comme `size`).
BoxRadius = Annotated[float, Field(ge=0.0, le=MAX_BOX_RADIUS)]
BoxPadding = Annotated[float, Field(ge=0.0, le=MAX_BOX_PADDING)]


class HighlightStyle(_Model):
  """Mise en avant du mot. `color` : le mot prend `highlight_color` (karaoke_fill,
  active_word ; sans effet en word_reveal). `box` (active_word, word_reveal) :
  pastille derrière le mot, le texte garde sa couleur."""
  type: HighlightType = "color"
  box_color: Color = "0xFFD700"
  box_opacity: Unit = 1.0
  box_radius: BoxRadius = 0.01
  box_padding: BoxPadding = 0.006


class SubtitleShadow(_Model):
  color: Color = "0x000000"
  opacity: Unit = 0.6
  offset: Annotated[float, Field(ge=0.0, le=MAX_SHADOW_OFFSET)] = 0.003


class LineBox(_Model):
  """Fond derrière toute la ligne (lisibilité sur vidéo claire)."""
  color: Color = "0x000000"
  opacity: Unit = 0.55
  radius: BoxRadius = 0.012
  padding: BoxPadding = 0.01


class SubtitleTrack(_Model):
  language: Annotated[str, Field(min_length=2, max_length=16)]
  zone: Rect
  style: SubtitleStyle
  mode: SubtitleMode = "karaoke_fill"
  highlight_color: Color = "0xFFD700"
  highlight_style: HighlightStyle = HighlightStyle()
  max_words_per_line: Annotated[int, Field(ge=1, le=MAX_WORDS_PER_LINE_LIMIT)] = DEFAULT_MAX_WORDS_PER_LINE
  uppercase: bool = False
  words_per_group: Annotated[int, Field(ge=1, le=MAX_WORDS_PER_GROUP)] = 1
  # Animation INTÉGRÉE à chaque mode (jamais de déplacement de la mise en page) ;
  # False : rendu totalement statique.
  animated: bool = True
  # active_word : grossissement du mot actif autour de son centre (1 = aucun).
  active_scale: Annotated[float, Field(ge=ACTIVE_SCALE_MIN, le=ACTIVE_SCALE_MAX)] = DEFAULT_ACTIVE_SCALE
  shadow: Optional[SubtitleShadow] = None
  line_box: Optional[LineBox] = None


# ── Composants ───────────────────────────────────────────────────────────────

class RankedItem(_Model):
  rank: Annotated[str, Field(max_length=16)]
  title: str
  subtitle: Optional[str] = None
  # Index (0-based) du clip de la timeline lié à cet item ; None = teaser
  # (item texte seul, révélé dans les `teaser_seconds` finales de la vidéo).
  clip: Optional[Annotated[int, Field(ge=0)]] = None
  rank_style: Optional[TextStyle] = None
  title_style: Optional[TextStyle] = None
  subtitle_style: Optional[TextStyle] = None


class RankedList(_Model):
  """Liste classée (le « Top ») en primitive générique : items affichés de
  haut en bas dans l'ordre de la liste, chacun révélé quand son clip joue."""
  type: Literal["ranked_list"] = "ranked_list"
  id: Annotated[str, Field(min_length=1, max_length=64)]
  zone: Rect
  items: list[RankedItem] = []
  # Largeur (fraction du canevas) réservée au rang ; le titre commence après.
  rank_column_width: Unit = 0.1111
  title_align: Align = "left"
  rank_style: TextStyle
  title_style: TextStyle
  subtitle_style: Optional[TextStyle] = None
  title_animation: Animation = Animation(type="fade")
  highlight_active: bool = False
  inactive_color: Color = DEFAULT_INACTIVE_COLOR
  # None = MONTAGE_RANKED_LIST_VISIBLE_ITEMS ; au-delà, fenêtre glissante.
  visible_items: Optional[Annotated[int, Field(ge=1, le=20)]] = None
  teaser_seconds: Optional[Annotated[float, Field(gt=0.0)]] = None
  # true: the items are DERIVED from the extracts (each clip's title, subtitle and marker) and `items`
  # must stay empty. Place 1 is at the top and plays last: the timeline goes from the last place to the
  # 1st. A place not played yet only shows its marker.
  from_clips: bool = False


Component = Annotated[Union[RankedList], Field(discriminator="type")]


# ── Timeline ─────────────────────────────────────────────────────────────────

class MomentSource(_Model):
  """Extrait du clipper — start/end en secondes de la vidéo SOURCE."""
  type: Literal["moment"] = "moment"
  moment_id: str
  start: Seconds
  end: Seconds


class UrlSource(_Model):
  """Montage classique — une URL (YouTube, Instagram, TikTok...)."""
  type: Literal["url"] = "url"
  url: Annotated[str, Field(min_length=8, max_length=2048)]
  start: Seconds
  end: Seconds


ClipSource = Annotated[Union[MomentSource, UrlSource], Field(discriminator="type")]


class Slot(_Model):
  """Couche vidéo : `crop` (zone normalisée de la source, au ratio de
  `shape`) rendue en mode « cover » dans `dest` (zone du canevas)."""
  shape: Shape
  dest: Rect
  crop: Rect = Rect(x=0.0, y=0.0, w=1.0, h=1.0)


class Transition(_Model):
  type: Literal["cut", "fade"] = "cut"
  duration: Optional[Annotated[float, Field(gt=0.0, le=MAX_TRANSITION_SECONDS)]] = None


class Audio(_Model):
  volume: Annotated[float, Field(ge=0.0, le=MAX_AUDIO_VOLUME)] = 1.0


class Clip(_Model):
  source: ClipSource
  # Ranking texts (ranked_list `from_clips`): title, optional subtitle, free marker
  # (emoji allowed; default "3." = the place and a dot).
  title: Optional[Annotated[str, Field(max_length=300)]] = None
  subtitle: Optional[Annotated[str, Field(max_length=300)]] = None
  rank_marker: Optional[Annotated[str, Field(max_length=MAX_RANK_MARKER_LENGTH)]] = None
  slots: Annotated[list[Slot], Field(min_length=1, max_length=MAX_SLOTS_PER_CLIP)]
  texts: list[TextElement] = []
  subtitles_enabled: bool = False
  transition_in: Optional[Transition] = None
  audio: Audio = Audio()


# ── Scène ────────────────────────────────────────────────────────────────────

class Canvas(_Model):
  width: Annotated[int, Field(gt=0)]
  height: Annotated[int, Field(gt=0)]
  fps: Annotated[int, Field(gt=0)]


class VideoMargin(_Model):
  """The video's margin in canvas pixels, left and right only. Valid with a colour background only."""
  left: Annotated[int, Field(ge=0, le=MAX_VIDEO_MARGIN_PX)] = 0
  right: Annotated[int, Field(ge=0, le=MAX_VIDEO_MARGIN_PX)] = 0


class SceneTransition(_Model):
  """A cross-fade between all clips (a clip's own explicit `transition_in` wins)."""
  enabled: bool = False
  duration: Annotated[float, Field(gt=0.0, le=MAX_TRANSITION_SECONDS)] = DEFAULT_FADE_SECONDS


class Watermark(_Model):
  """Watermark: always bottom-left, in Montserrat (fixed position and size)."""
  enabled: bool = False
  text: Annotated[str, Field(max_length=MAX_WATERMARK_LENGTH)] = ""
  color: Color = DEFAULT_TEXT_COLOR
  opacity_pct: Annotated[float, Field(ge=0.0, le=100.0)] = WATERMARK_DEFAULT_OPACITY_PCT


class Scene(_Model):
  version: Literal[1] = 1
  canvas: Canvas
  background: Background = BackgroundBlur()
  video_margin: VideoMargin = VideoMargin()
  transition: SceneTransition = SceneTransition()
  watermark: Watermark = Watermark()
  texts: list[TextElement] = []
  subtitles: Annotated[list[SubtitleTrack], Field(max_length=MAX_SUBTITLE_TRACKS)] = []
  components: list[Component] = []
  timeline: Annotated[list[Clip], Field(min_length=1)]
