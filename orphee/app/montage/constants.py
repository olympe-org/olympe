"""Constantes du schéma de scène v1 — listes de valeurs autorisées et
valeurs par défaut partagées par la validation, le rendu et la doc."""
from typing import Literal

SCENE_VERSION = 1

# ── Formes des couches vidéo (largeur/hauteur) ──────────────────────────────
Shape = Literal["16:9", "4:5", "1:1", "9:16"]
SHAPE_RATIOS: dict[str, float] = {"16:9": 16 / 9, "4:5": 4 / 5, "1:1": 1.0, "9:16": 9 / 16}

# Ratio largeur/hauteur supposé d'une source quand il n'est pas encore connu
# (validation avant téléchargement) — le rendu revérifie sur la vraie source.
DEFAULT_SOURCE_ASPECT = 16 / 9
# Écart relatif toléré entre le ratio de la forme d'une couche et celui de son
# crop (en pixels de la source) ET celui de sa dest (en pixels du canevas).
CROP_ASPECT_TOLERANCE = 0.01
DEST_ASPECT_TOLERANCE = 0.01
# Au-delà de cet agrandissement d'une couche, un avertissement est renvoyé.
UPSCALE_WARNING_FACTOR = 2.0

MAX_SLOTS_PER_CLIP = 2
MAX_SUBTITLE_TRACKS = 1

# ── Textes ───────────────────────────────────────────────────────────────────
Align = Literal["left", "center", "right"]
AnimationType = Literal["none", "fade", "slide-left", "slide-bottom", "typewriter"]
ANIMATION_TYPES: tuple[str, ...] = ("none", "fade", "slide-left", "slide-bottom", "typewriter")

# Durées par défaut (secondes) quand `animation.duration` est omise — celles
# du moteur historique, pour que les presets reproduisent son rendu.
DEFAULT_ANIMATION_SECONDS: dict[str, float] = {
  "none": 0.0, "fade": 0.5, "slide-left": 0.3, "slide-bottom": 0.3, "typewriter": 0.5,
}
# Distance de glissement des animations slide, en fraction de la hauteur du
# canevas (40 px sur 1920 dans le moteur historique).
SLIDE_DISTANCE_RATIO = 40 / 1920

DEFAULT_TEXT_COLOR = "0xFFFFFF"
DEFAULT_BORDER_COLOR = "0x000000"
COLOR_PATTERN = r"^0x[0-9A-Fa-f]{6}$"

# ── Sous-titres ──────────────────────────────────────────────────────────────
# karaoke_fill : les mots se colorent progressivement et restent colorés ;
# word_reveal : les mots apparaissent quand ils sont prononcés (par groupes) ;
# active_word : ligne entière, seul le mot en cours est mis en avant ;
# plain : phrase simple.
SubtitleMode = Literal["karaoke_fill", "word_reveal", "active_word", "plain"]
SUBTITLE_MODES: tuple[str, ...] = ("karaoke_fill", "word_reveal", "active_word", "plain")
HighlightType = Literal["color", "box"]
DEFAULT_MAX_WORDS_PER_LINE = 4
MAX_WORDS_PER_LINE_LIMIT = 12
MAX_WORDS_PER_GROUP = 5
# Grossissement du mot actif (active_word) : 1 = aucun.
ACTIVE_SCALE_MIN = 1.0
ACTIVE_SCALE_MAX = 1.25
DEFAULT_ACTIVE_SCALE = 1.08
# Bornes (fraction de la HAUTEUR du canevas) des pastilles, fonds de ligne et ombres.
MAX_BOX_RADIUS = 0.05
MAX_BOX_PADDING = 0.05
MAX_SHADOW_OFFSET = 0.02

# ── Transitions ──────────────────────────────────────────────────────────────
TransitionType = Literal["cut", "fade"]
DEFAULT_FADE_SECONDS = 0.3
MAX_TRANSITION_SECONDS = 2.0

# ── Ranked list ──────────────────────────────────────────────────────────────
# Mise en avant : opacité des items inactifs (moteur historique : 0.6).
RANKED_LIST_INACTIVE_OPACITY = 0.6
DEFAULT_INACTIVE_COLOR = "0x888888"
# Durée du glissement de la fenêtre (secondes).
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
MAX_RANK_MARKER_LENGTH = 16
