"""Constants of scene schema v1: allowed values and defaults shared by validation, rendering and docs."""
from typing import Literal

SCENE_VERSION = 1

# ── Video layer shapes (width/height) ───────────────────────────────────────
# "free": no fixed ratio, the layer has the ratio of its `dest` in canvas pixels.
Shape = Literal["16:9", "4:5", "1:1", "9:16", "free"]
FREE_SHAPE = "free"
SHAPE_RATIOS: dict[str, float] = {"16:9": 16 / 9, "4:5": 4 / 5, "1:1": 1.0, "9:16": 9 / 16}

# Assumed source ratio while unknown (validation before download); rendering checks the real one.
DEFAULT_SOURCE_ASPECT = 16 / 9
# Tolerated relative gap between a layer's shape ratio and that of its crop (source pixels) AND of
# its dest (canvas pixels).
CROP_ASPECT_TOLERANCE = 0.01
DEST_ASPECT_TOLERANCE = 0.01
# beyond this upscaling of a layer, a warning is returned
UPSCALE_WARNING_FACTOR = 2.0

MAX_SLOTS_PER_CLIP = 2
MAX_SUBTITLE_TRACKS = 1

# ── Texts ─────────────────────────────────────────────────────────────────
Align = Literal["left", "center", "right"]
AnimationType = Literal["none", "fade", "slide-left", "slide-bottom", "typewriter"]
ANIMATION_TYPES: tuple[str, ...] = ("none", "fade", "slide-left", "slide-bottom", "typewriter")

# Default durations in seconds when `animation.duration` is omitted.
DEFAULT_ANIMATION_SECONDS: dict[str, float] = {
  "none": 0.0, "fade": 0.5, "slide-left": 0.3, "slide-bottom": 0.3, "typewriter": 0.5,
}
# Slide distance of slide animations, as a fraction of the canvas height.
SLIDE_DISTANCE_RATIO = 40 / 1920

DEFAULT_TEXT_COLOR = "0xFFFFFF"
DEFAULT_BORDER_COLOR = "0x000000"
COLOR_PATTERN = r"^0x[0-9A-Fa-f]{6}$"

# ── Title decorations (see montage/title_render.py) ──────────────────────────
DecorationType = Literal["plain", "highlight", "box", "outline", "shadow"]
DECORATION_TYPES: tuple[str, ...] = ("plain", "highlight", "box", "outline", "shadow")
DEFAULT_ACCENT_COLOR = "0xF2C94C"
DEFAULT_ACCENT_TEXT_COLOR = "0x0C0C0E"
DEFAULT_TITLE_LINE_HEIGHT = 1.18
MIN_TITLE_LINE_HEIGHT = 0.8
MAX_TITLE_LINE_HEIGHT = 3.0
MAX_HIGHLIGHTED_WORDS = 300
# `below.gap` and `ranked_list.rank_gap`: fraction of the canvas height / width.
MAX_BELOW_GAP = 0.5
MAX_RANK_GAP = 0.5
TextOverflow = Literal["wrap", "ellipsis"]

# ── Subtitles ────────────────────────────────────────────────────────────────
# karaoke_fill: words colour progressively and stay coloured; word_reveal: words appear as spoken,
# in groups; active_word: whole line with only the current word highlighted; plain: simple sentence.
SubtitleMode = Literal["karaoke_fill", "word_reveal", "active_word", "plain"]
SUBTITLE_MODES: tuple[str, ...] = ("karaoke_fill", "word_reveal", "active_word", "plain")
HighlightType = Literal["color", "box"]
DEFAULT_MAX_WORDS_PER_LINE = 4
MAX_WORDS_PER_LINE_LIMIT = 12
MAX_WORDS_PER_GROUP = 5
# active word scale (active_word): 1 = none
ACTIVE_SCALE_MIN = 1.0
ACTIVE_SCALE_MAX = 1.25
DEFAULT_ACTIVE_SCALE = 1.08
# Bounds (fraction of the canvas HEIGHT) of pills, line backgrounds and shadows.
MAX_BOX_RADIUS = 0.05
MAX_BOX_PADDING = 0.05
MAX_SHADOW_OFFSET = 0.02

# ── Transitions ──────────────────────────────────────────────────────────────
DEFAULT_FADE_SECONDS = 0.3
MAX_TRANSITION_SECONDS = 2.0

# ── Ranked list ──────────────────────────────────────────────────────────────
# Highlighting: opacity of inactive items.
RANKED_LIST_INACTIVE_OPACITY = 0.6
DEFAULT_INACTIVE_COLOR = "0x888888"
# duration of the scrolling window's slide, in seconds
RANKED_LIST_SLIDE_SECONDS = 0.4

# ── Variables ────────────────────────────────────────────────────────────────
VARIABLES: tuple[str, ...] = ("title", "channel", "rank", "index", "source_url")

MAX_AUDIO_VOLUME = 4.0

# ── Video margin, watermark, per-clip ranking ────────────────────────────────

# Side margin of the video (canvas px): left and right only, and only with a colour background
# (over the blurred background the video would just spill onto blur).
MAX_VIDEO_MARGIN_PX = 540
# Minimum width (px) a layer keeps once the margins are applied.
MIN_SLOT_WIDTH_PX = 16

# The scene watermark (always bottom-left). Every value is a fraction of the frame, so the front
# applies them as they are to its 9:16 preview.
WATERMARK_FONT = "montserrat"
WATERMARK_SIZE = 0.01875  # font height / canvas height
WATERMARK_MARGIN_X = 0.03  # distance to the left edge / canvas width
WATERMARK_MARGIN_BOTTOM = 0.03  # distance to the bottom edge / canvas height
WATERMARK_MAX_WIDTH = 0.6  # max text width / canvas width
WATERMARK_DEFAULT_OPACITY_PCT = 70.0
MAX_WATERMARK_LENGTH = 100

# Default ranking marker of an extract: "3." (the place followed by a dot).
DEFAULT_RANK_MARKER_SUFFIX = "."
# In CODE POINTS: a composed emoji counts several (a family of four = 7). Shared by the clip's
# `rank_marker` and the ranked list's `items[].rank`.
MAX_RANK_MARKER_LENGTH = 32
