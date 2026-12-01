"""Scene schema v1 (Pydantic): a scene fully describes a video.

Conventions (docs/montage_scene_v1.md):
- coordinates and area sizes are normalised in [0, 1] relative to the canvas;
- text `size` and `border` are fractions of the canvas HEIGHT;
- colours are `0xRRGGBB`;
- times are in seconds.

Only the STRUCTURE lives here (types, simple bounds). Rules across fields are in
montage/validation.py, which reports all errors at once with their paths."""
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

from .constants import (
  DEFAULT_BORDER_COLOR, DEFAULT_INACTIVE_COLOR, DEFAULT_MAX_WORDS_PER_LINE, DEFAULT_TEXT_COLOR,
  COLOR_PATTERN, MAX_AUDIO_VOLUME, MAX_SLOTS_PER_CLIP, MAX_SUBTITLE_TRACKS, MAX_TRANSITION_SECONDS,
  MAX_BOX_PADDING, MAX_BOX_RADIUS, MAX_SHADOW_OFFSET, MAX_WORDS_PER_GROUP, MAX_WORDS_PER_LINE_LIMIT,
  ACTIVE_SCALE_MAX, ACTIVE_SCALE_MIN, DEFAULT_ACTIVE_SCALE,
  DEFAULT_FADE_SECONDS, MAX_RANK_MARKER_LENGTH, MAX_VIDEO_MARGIN_PX, MAX_WATERMARK_LENGTH, WATERMARK_DEFAULT_OPACITY_PCT,
  Align, AnimationType, HighlightType, Shape, SubtitleMode,
  DEFAULT_ACCENT_COLOR, DEFAULT_ACCENT_TEXT_COLOR, DEFAULT_TITLE_LINE_HEIGHT, MAX_BELOW_GAP,
  MAX_HIGHLIGHTED_WORDS, MAX_RANK_GAP, MAX_TITLE_LINE_HEIGHT, MIN_TITLE_LINE_HEIGHT, DecorationType, TextOverflow,
)
from .fonts import DEFAULT_FONT_KEY

Unit = Annotated[float, Field(ge=0.0, le=1.0)]
PositiveUnit = Annotated[float, Field(gt=0.0, le=1.0)]
Color = Annotated[str, Field(pattern=COLOR_PATTERN)]
Seconds = Annotated[float, Field(ge=0.0)]


class _Model(BaseModel):
  model_config = ConfigDict(extra="forbid")


# ── Geometry ─────────────────────────────────────────────────────────────────

class Rect(_Model):
  """Normalised area (x, y = top left corner)."""
  x: Unit
  y: Unit
  w: PositiveUnit
  h: PositiveUnit


class TextDest(_Model):
  """Horizontal band [x, x+w] in which text is aligned; `y` is the top of the text box.
  Text wider than `w` wraps."""
  x: Unit
  y: Unit
  w: PositiveUnit
  align: Align = "center"


# ── Texts ─────────────────────────────────────────────────────────────────

class TextStyle(_Model):
  font: str = DEFAULT_FONT_KEY
  size: PositiveUnit
  color: Color = DEFAULT_TEXT_COLOR
  border: Unit = 0.0
  border_color: Color = DEFAULT_BORDER_COLOR
  opacity: Unit = 1.0


class Animation(_Model):
  type: AnimationType = "none"
  # None: the type's default duration (constants.DEFAULT_ANIMATION_SECONDS).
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


class TextDecoration(_Model):
  """Title style. Its PRESENCE switches the text to the browser layout (montage/title_render.py):
  line boxes of `line_height` × font size, one baseline per line; `style.border` is then ignored."""
  type: DecorationType = "plain"
  # Indices (0-based) in text.split(); an index outside the text is ignored.
  words: Annotated[list[Annotated[int, Field(ge=0)]], Field(max_length=MAX_HIGHLIGHTED_WORDS)] = []
  accent: Color = DEFAULT_ACCENT_COLOR
  accent_text: Color = DEFAULT_ACCENT_TEXT_COLOR
  line_height: Annotated[float, Field(ge=MIN_TITLE_LINE_HEIGHT, le=MAX_TITLE_LINE_HEIGHT)] = DEFAULT_TITLE_LINE_HEIGHT


class TextBelow(_Model):
  """Places a text under another one of the SAME list: its top = the other's top + its rendered
  lines × their height + `gap` (fraction of the canvas height). `dest.y` is then ignored."""
  id: Annotated[str, Field(min_length=1, max_length=64)]
  gap: Annotated[float, Field(ge=0.0, le=MAX_BELOW_GAP)] = 0.0


class TextElement(_Model):
  """Global text (timed on the final video) or clip text (timed from the start of the clip).
  May contain {{...}} variables."""
  id: Annotated[str, Field(min_length=1, max_length=64)]
  text: str
  dest: TextDest
  style: TextStyle
  animation: Animation = Animation()
  timing: Timing = TimingAlways()
  decoration: Optional[TextDecoration] = None
  below: Optional[TextBelow] = None
  # "ellipsis": one single line, cut with "…" when wider than dest.w.
  overflow: TextOverflow = "wrap"


# ── Background ────────────────────────────────────────────────────────────

class BackgroundBlur(_Model):
  type: Literal["blur"] = "blur"


class BackgroundColor(_Model):
  type: Literal["color"] = "color"
  color: Color


Background = Annotated[Union[BackgroundBlur, BackgroundColor], Field(discriminator="type")]


# ── Subtitles ────────────────────────────────────────────────────────────────

class SubtitleStyle(_Model):
  font: str = DEFAULT_FONT_KEY
  size: PositiveUnit
  color: Color = DEFAULT_TEXT_COLOR
  border: Unit = 0.0
  border_color: Color = DEFAULT_BORDER_COLOR


# Radius, padding and offset: fractions of the canvas HEIGHT, like `size`.
BoxRadius = Annotated[float, Field(ge=0.0, le=MAX_BOX_RADIUS)]
BoxPadding = Annotated[float, Field(ge=0.0, le=MAX_BOX_PADDING)]


class HighlightStyle(_Model):
  """Word highlighting. `color`: the word takes `highlight_color` (karaoke_fill, active_word; no effect
  in word_reveal). `box` (active_word, word_reveal): a pill behind the word, whose colour is unchanged."""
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
  """Background behind the whole line, for readability on bright video."""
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
  # Animation built into each mode (never moves the layout); False: static.
  animated: bool = True
  # active_word: scale of the active word around its centre (1 = none).
  active_scale: Annotated[float, Field(ge=ACTIVE_SCALE_MIN, le=ACTIVE_SCALE_MAX)] = DEFAULT_ACTIVE_SCALE
  shadow: Optional[SubtitleShadow] = None
  line_box: Optional[LineBox] = None


# ── Components ────────────────────────────────────────────────────────────

class RankedItem(_Model):
  rank: Annotated[str, Field(max_length=MAX_RANK_MARKER_LENGTH)]
  title: str
  subtitle: Optional[str] = None
  # 0-based index of the timeline clip of this item; None = teaser (a text-only item revealed in the
  # last `teaser_seconds` of the video).
  clip: Optional[Annotated[int, Field(ge=0)]] = None
  rank_style: Optional[TextStyle] = None
  title_style: Optional[TextStyle] = None
  subtitle_style: Optional[TextStyle] = None


class RankedList(_Model):
  """Generic ranked list (the "Top"): items shown from top to bottom in list order, each revealed when
  its clip plays."""
  type: Literal["ranked_list"] = "ranked_list"
  id: Annotated[str, Field(min_length=1, max_length=64)]
  zone: Rect
  items: list[RankedItem] = []
  # Width (fraction of the canvas) reserved for the rank; the title starts after it.
  rank_column_width: Unit = 0.1111
  title_align: Align = "left"
  # Any of the next three set to a non-default value switches the WHOLE list to the layout by font
  # metrics: marker and title of a place centred on the same axis.
  rank_align: Literal["left", "center"] = "left"
  # Fraction of the canvas WIDTH. When set, the widest marker W is measured by the server: markers
  # are aligned in [0, W], titles start at W + rank_gap, and rank_column_width is ignored.
  rank_gap: Optional[Annotated[float, Field(ge=0.0, le=MAX_RANK_GAP)]] = None
  title_overflow: TextOverflow = "wrap"
  rank_style: TextStyle
  title_style: TextStyle
  subtitle_style: Optional[TextStyle] = None
  title_animation: Animation = Animation(type="fade")
  highlight_active: bool = False
  inactive_color: Color = DEFAULT_INACTIVE_COLOR
  # None: MONTAGE_RANKED_LIST_VISIBLE_ITEMS; beyond it the list scrolls.
  visible_items: Optional[Annotated[int, Field(ge=1, le=20)]] = None
  teaser_seconds: Optional[Annotated[float, Field(gt=0.0)]] = None
  # true: the items are DERIVED from the extracts (each clip's title, subtitle and marker) and `items`
  # must stay empty. Place 1 is at the top and plays last: the timeline goes from the last place to the
  # 1st. A place not played yet only shows its marker.
  from_clips: bool = False


Component = Annotated[Union[RankedList], Field(discriminator="type")]


# ── Timeline ─────────────────────────────────────────────────────────────────

class MomentSource(_Model):
  """Clipper extract: start and end in seconds of the SOURCE video."""
  type: Literal["moment"] = "moment"
  moment_id: str
  start: Seconds
  end: Seconds


class UrlSource(_Model):
  """Classic montage: a URL (YouTube, Instagram, TikTok...)."""
  type: Literal["url"] = "url"
  url: Annotated[str, Field(min_length=8, max_length=2048)]
  start: Seconds
  end: Seconds


ClipSource = Annotated[Union[MomentSource, UrlSource], Field(discriminator="type")]


class Slot(_Model):
  """Video layer: `crop` (normalised area of the source, with the ratio of `shape`) rendered in "cover"
  mode into `dest` (area of the canvas)."""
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


# ── Scene ────────────────────────────────────────────────────────────────────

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
