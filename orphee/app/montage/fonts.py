"""Registre des polices du montage — seule source de vérité pour la
validation des scènes, le rendu PNG des textes (services/text_render.py), les
sous-titres ASS (fontsdir) et les fichiers servis au front pour que son
aperçu utilise exactement les mêmes polices que le rendu réel."""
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


def font_keys() -> list[str]:
  return list(FONTS)


def font_path(key: str) -> str:
  """Chemin du fichier — KeyError si la clé n'est pas au registre (la
  validation de scène garantit qu'on n'arrive jamais ici avec une clé inconnue)."""
  return FONTS[key].path


@lru_cache(maxsize=None)
def font_family(key: str) -> tuple[str, bool]:
  """(nom de famille, gras) lus dans le fichier lui-même — c'est ce que
  libass attend dans un style ASS, jamais le nom du fichier."""
  family, style = ImageFont.truetype(font_path(key), size=12).getname()
  return family, style.lower() in ("bold", "black")
