"""Fabriques de scènes de test (dicts JSON, comme envoyés par le front)."""
import copy

PORTRAIT = {"width": 1080, "height": 1920, "fps": 30}
LANDSCAPE = {"width": 1920, "height": 1080, "fps": 30}

# Crop 9:16 centré dans une source 16:9.
CROP_916 = {"x": 0.341797, "y": 0.0, "w": 0.316406, "h": 1.0}

SHAPE_RATIOS = {"16:9": 16 / 9, "4:5": 4 / 5, "1:1": 1.0, "9:16": 9 / 16}


def slot(shape="16:9", canvas=PORTRAIT) -> dict:
  """Couche valide : recadrage centré dans une source 16:9, zone au ratio de la
  forme (pixels du canevas), la plus grande possible et centrée sur le canevas."""
  ratio = SHAPE_RATIOS[shape]
  source_aspect = 16 / 9
  crop_w, crop_h = (ratio / source_aspect, 1.0) if ratio <= source_aspect else (1.0, source_aspect / ratio)
  canvas_ratio = canvas["width"] / canvas["height"]
  w, h = (1.0, canvas_ratio / ratio) if canvas_ratio <= ratio else (ratio / canvas_ratio, 1.0)
  return {
    "shape": shape,
    "dest": {"x": round((1 - w) / 2, 6), "y": round((1 - h) / 2, 6), "w": round(w, 6), "h": round(h, 6)},
    "crop": {"x": round((1 - crop_w) / 2, 6), "y": round((1 - crop_h) / 2, 6), "w": round(crop_w, 6), "h": round(crop_h, 6)},
  }


# Les deux couches « cam + jeu » du preset clipper_cam_game (canevas portrait).
CAM_SLOT = {"shape": "16:9", "dest": {"x": 0, "y": 0, "w": 1, "h": 0.316667}, "crop": {"x": 0, "y": 0, "w": 0.25, "h": 0.25}}
GAME_SLOT = {"shape": "4:5", "dest": {"x": 0.013889, "y": 0.316667, "w": 0.972222, "h": 0.683333},
             "crop": {"x": 0.275, "y": 0, "w": 0.45, "h": 1}}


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
    "slots": [slot("16:9")],
  }
  base.update(overrides)
  return base


def scene(canvas=PORTRAIT, clips=None, **overrides) -> dict:
  clips = clips if clips is not None else [clip()]
  if canvas != PORTRAIT:  # couches par défaut de clip() : refaites pour ce canevas
    clips = [{**c, "slots": [slot(sl["shape"], canvas) if sl == slot(sl["shape"]) else sl for sl in c["slots"]]} for c in clips]
  base = {"version": 1, "canvas": copy.deepcopy(canvas), "timeline": clips}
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
