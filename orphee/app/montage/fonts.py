"""Montage font registry, the single source of truth for scene validation, text PNGs
(services/text_render.py), ASS subtitles (fontsdir) and the files served to the front so that its
preview uses the very same fonts."""
import os
from dataclasses import dataclass
from functools import lru_cache

from PIL import ImageFont

from ..config import MONTAGE_FONTS_DIR

DEFAULT_FONT_KEY = "dejavu"


@dataclass(frozen=True)
class FontEntry:
  key: str
  filename: str

  @property
  def path(self) -> str:
    return os.path.join(MONTAGE_FONTS_DIR, self.filename)


_ENTRIES = (
  FontEntry("montserrat", "Montserrat-Bold.ttf"),
  FontEntry("montserrat-light", "Montserrat-Light.ttf"),
  FontEntry("montserrat-medium", "Montserrat-Medium.ttf"),
  FontEntry("montserrat-extrabold", "Montserrat-ExtraBold.ttf"),
  FontEntry("bebas", "BebasNeue-Regular.ttf"),
  FontEntry("inter", "Inter-Regular.ttf"),
  FontEntry("inter-medium", "Inter-Medium.ttf"),
  FontEntry("inter-semibold", "Inter-SemiBold.ttf"),
  FontEntry("dejavu", "DejaVuSans-Bold.ttf"),
  FontEntry("helvetica", "HelveticaNow-Regular.ttf"),
  FontEntry("helvetica-bold", "HelveticaNow-Bold.ttf"),
  FontEntry("helvetica-black", "HelveticaNow-Black.ttf"),
)

FONTS: dict[str, FontEntry] = {entry.key: entry for entry in _ENTRIES}


def font_path(key: str) -> str:
  """Path of the file. KeyError for an unknown key, which scene validation prevents."""
  return FONTS[key].path


@lru_cache(maxsize=None)
def font_family(key: str) -> tuple[str, bool]:
  """(family name, bold) read from the file: what libass expects in a style, never the file name."""
  family, style = ImageFont.truetype(font_path(key), size=12).getname()
  return family, style.lower() in ("bold", "black")
