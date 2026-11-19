"""Limites appliquées aux scènes — variables d'environnement (config.py),
surchargées par les réglages admin versionnés (orphee_admin_settings) quand
un admin les a réglées."""
from dataclasses import dataclass

from .. import admin_settings
from ..config import (
  MONTAGE_CANVAS_FORMATS, MONTAGE_CANVAS_FPS, MONTAGE_MAX_CLIP_TEXTS, MONTAGE_MAX_CLIPS,
  MONTAGE_MAX_GLOBAL_TEXTS, MONTAGE_MAX_TEXT_LENGTH, MONTAGE_MAX_TOTAL_SECONDS,
  MONTAGE_MAX_TYPEWRITER_CHARS, MONTAGE_RANKED_LIST_VISIBLE_ITEMS,
)


@dataclass(frozen=True)
class SceneLimits:
  canvas_formats: tuple[tuple[int, int], ...] = MONTAGE_CANVAS_FORMATS
  canvas_fps: tuple[int, ...] = MONTAGE_CANVAS_FPS
  max_clips: int = MONTAGE_MAX_CLIPS
  max_total_seconds: float = MONTAGE_MAX_TOTAL_SECONDS
  max_global_texts: int = MONTAGE_MAX_GLOBAL_TEXTS
  max_clip_texts: int = MONTAGE_MAX_CLIP_TEXTS
  max_text_length: int = MONTAGE_MAX_TEXT_LENGTH
  max_typewriter_chars: int = MONTAGE_MAX_TYPEWRITER_CHARS
  ranked_list_visible_items: int = MONTAGE_RANKED_LIST_VISIBLE_ITEMS


# Réglage admin -> champ de SceneLimits (même nom préfixé "montage_").
ADMIN_SETTING_FIELDS: tuple[str, ...] = (
  "max_clips", "max_total_seconds", "max_global_texts", "max_clip_texts",
  "max_text_length", "max_typewriter_chars", "ranked_list_visible_items",
)


def admin_setting_key(field: str) -> str:
  return f"montage_{field}"


async def load_limits() -> SceneLimits:
  """Limites effectives maintenant (réglage admin si réglé, sinon env)."""
  defaults = SceneLimits()
  overrides = {}
  for field in ADMIN_SETTING_FIELDS:
    default = getattr(defaults, field)
    value = await admin_settings.get_effective(admin_setting_key(field), default)
    overrides[field] = type(default)(value)  # JSON ne distingue pas 5 de 5.0
  return SceneLimits(**overrides)
