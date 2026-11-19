"""Fabriques de scènes de test (dicts JSON, comme envoyés par le front)."""
import copy

PORTRAIT = {"width": 1080, "height": 1920, "fps": 30}
LANDSCAPE = {"width": 1920, "height": 1080, "fps": 30}

# Crop 9:16 centré dans une source 16:9.
CROP_916 = {"x": 0.341797, "y": 0.0, "w": 0.316406, "h": 1.0}


def text(text_id="t1", value="Bonjour", y=0.1, **overrides) -> dict:
  base = {
    "id": text_id, "text": value,
    "dest": {"x": 0.0, "y": y, "w": 1.0, "align": "center"},
    "style": {"font": "dejavu", "size": 0.04},
  }
  base.update(overrides)
  return base


def clip(start=0.0, end=5.0, source_type="url", **overrides) -> dict:
  source = (
    {"type": "url", "url": "https://www.youtube.com/watch?v=abc", "start": start, "end": end}
    if source_type == "url" else
    {"type": "moment", "moment_id": "11111111-1111-1111-1111-111111111111", "start": start, "end": end}
  )
  base = {
    "source": source,
    "slots": [{"shape": "16:9", "dest": {"x": 0.0, "y": 0.3, "w": 1.0, "h": 0.4}, "crop": {"x": 0, "y": 0, "w": 1, "h": 1}}],
  }
  base.update(overrides)
  return base


def scene(canvas=PORTRAIT, clips=None, **overrides) -> dict:
  base = {"version": 1, "canvas": copy.deepcopy(canvas), "timeline": clips if clips is not None else [clip()]}
  base.update(overrides)
  return base


def subtitle_track(language="fr") -> dict:
  return {
    "language": language, "zone": {"x": 0.05, "y": 0.7, "w": 0.9, "h": 0.12},
    "style": {"font": "montserrat", "size": 0.04, "border": 0.003},
  }


def ranked_list(items, **overrides) -> dict:
  base = {
    "type": "ranked_list", "id": "top", "zone": {"x": 0.05, "y": 0.18, "w": 0.95, "h": 0.32},
    "items": items,
    "rank_style": {"font": "dejavu", "size": 0.033},
    "title_style": {"font": "dejavu", "size": 0.023},
  }
  base.update(overrides)
  return base
