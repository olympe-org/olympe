"""RenderPlan -> arguments ffmpeg (fonction pure, testable par snapshot).

Graphe généré :
1. par clip : découpe exacte, cadence fixe, fond (flou du clip ou couleur),
   couches recadrées puis mises à l'échelle en « cover » dans leur zone ;
   audio rééchantillonné, volume, complété en silence jusqu'à la durée ;
2. enchaînement : concat (cut) ou xfade + acrossfade (fade) ;
3. calques des composants (ranked_list), textes, sous-titres ASS ;
4. encodage final (réglages du moteur historique)."""
import os
from dataclasses import dataclass
from typing import Union

from .plan import ClipPlan, RenderPlan, TextOverlay

# Encodage final (moteur historique).
VIDEO_CODEC_ARGS = ("-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p")
AUDIO_CODEC_ARGS = ("-c:a", "aac", "-b:a", "192k")
MUX_ARGS = ("-max_muxing_queue_size", "9999", "-movflags", "+faststart")
AUDIO_SAMPLE_RATE = 48000

# Fond flou (recette historique) : flou calculé sur une image réduite 4x
# puis remise à l'échelle, et assombri.
BLUR_DOWNSCALE = 4
BLUR_BOX = "6:2"
BLUR_BRIGHTNESS = 0.3

# Fond d'un clip sans source (aperçu avant téléchargement).
PLACEHOLDER_COLOR = "0x303030"


@dataclass(frozen=True)
class VideoOutput:
  path: str


@dataclass(frozen=True)
class FrameOutput:
  """Une seule image PNG à l'instant `at` (aperçu)."""
  path: str
  at: float


Output = Union[VideoOutput, FrameOutput]


def _escape(value: str) -> str:
  """Échappement d'une valeur entre quotes dans un filtergraph."""
  return value.replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")


class _Graph:
  def __init__(self) -> None:
    self.parts: list[str] = []
    self._labels = 0

  def label(self, prefix: str) -> str:
    self._labels += 1
    return f"{prefix}{self._labels}"

  def add(self, chain: str) -> None:
    self.parts.append(chain)

  def render(self) -> str:
    return ";".join(self.parts)


def _inputs(plan: RenderPlan, overlay_dir: str) -> list[str]:
  args: list[str] = []
  for clip in plan.clips:
    media = clip.media
    if media.path is None:
      args += ["-f", "lavfi", "-i", f"color=c={PLACEHOLDER_COLOR}:s={media.width}x{media.height}:r={plan.fps}:d={clip.duration:.4f}"]
      continue
    if media.seek > 0:
      args += ["-ss", f"{media.seek:.4f}"]
    args += ["-i", media.path]
  for spec in plan.png_specs():
    args += ["-framerate", str(plan.fps), "-loop", "1", "-t", f"{plan.duration:.4f}", "-i", os.path.join(overlay_dir, spec.filename)]
  return args


def _clip_video(graph: _Graph, plan: RenderPlan, index: int, clip: ClipPlan) -> str:
  w, h, fps = plan.width, plan.height, plan.fps
  branches = [graph.label("s") for _ in clip.slots]
  background = graph.label("bg")
  if plan.background.blur:
    blur_src = graph.label("b")
    outputs = "".join(f"[{b}]" for b in [blur_src, *branches])
    graph.add(f"[{index}:v]trim=duration={clip.duration:.4f},setpts=PTS-STARTPTS,fps={fps},setsar=1,split={len(branches) + 1}{outputs}")
    small_w, small_h = w // BLUR_DOWNSCALE, h // BLUR_DOWNSCALE
    graph.add(
      f"[{blur_src}]scale={small_w}:{small_h}:force_original_aspect_ratio=increase,crop={small_w}:{small_h},setsar=1,"
      f"boxblur={BLUR_BOX},scale={w}:{h},"
      f"colorchannelmixer=rr={BLUR_BRIGHTNESS}:gg={BLUR_BRIGHTNESS}:bb={BLUR_BRIGHTNESS},format=yuv420p[{background}]"
    )
  else:
    outputs = "".join(f"[{b}]" for b in branches)
    graph.add(f"[{index}:v]trim=duration={clip.duration:.4f},setpts=PTS-STARTPTS,fps={fps},setsar=1,split={len(branches)}{outputs}")
    graph.add(f"color=c={plan.background.color}:s={w}x{h}:r={fps}:d={clip.duration:.4f},format=yuv420p[{background}]")

  current = background
  for branch, slot in zip(branches, clip.slots):
    layer, composed = graph.label("l"), graph.label("c")
    dest = slot.dest
    graph.add(
      f"[{branch}]crop=w=iw*{slot.crop_w:.6f}:h=ih*{slot.crop_h:.6f}:x=iw*{slot.crop_x:.6f}:y=ih*{slot.crop_y:.6f},"
      f"scale={dest.w}:{dest.h}:force_original_aspect_ratio=increase,crop={dest.w}:{dest.h},setsar=1[{layer}]"
    )
    graph.add(f"[{current}][{layer}]overlay={dest.x}:{dest.y}[{composed}]")
    current = composed
  out = graph.label("v")
  graph.add(f"[{current}]format=yuv420p,settb=1/{fps}[{out}]")
  return out


def _clip_audio(graph: _Graph, index: int, clip: ClipPlan) -> str:
  out = graph.label("a")
  layout = f"aresample={AUDIO_SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo"
  if clip.media.path is not None and clip.media.has_audio:
    source = f"[{index}:a]atrim=duration={clip.duration:.4f},asetpts=PTS-STARTPTS,{layout},volume={clip.volume:.3f}"
  else:
    source = f"anullsrc=r={AUDIO_SAMPLE_RATE}:cl=stereo,atrim=duration={clip.duration:.4f},{layout}"
  graph.add(f"{source},apad=whole_dur={clip.duration:.4f}[{out}]")
  return out


def _join(graph: _Graph, plan: RenderPlan, streams: list[tuple[str, str]]) -> tuple[str, str]:
  video, audio = streams[0]
  length = plan.clips[0].duration
  for clip, (next_video, next_audio) in zip(plan.clips[1:], streams[1:]):
    joined_video, joined_audio = graph.label("jv"), graph.label("ja")
    if clip.fade_in > 0:
      graph.add(f"[{video}][{next_video}]xfade=transition=fade:duration={clip.fade_in:.4f}:offset={length - clip.fade_in:.4f}[{joined_video}]")
      graph.add(f"[{audio}][{next_audio}]acrossfade=d={clip.fade_in:.4f}:c1=tri:c2=tri[{joined_audio}]")
    else:
      graph.add(f"[{video}][{audio}][{next_video}][{next_audio}]concat=n=2:v=1:a=1[{joined_video}][{joined_audio}]")
    length += clip.duration - clip.fade_in
    video, audio = joined_video, joined_audio
  return video, audio


def _overlay(graph: _Graph, base: str, overlay: TextOverlay, input_index: int) -> str:
  processed, out = graph.label("p"), graph.label("o")
  filters = ["format=rgba", *overlay.alpha_filters]
  if overlay.opacity < 1.0:
    filters.append(f"colorchannelmixer=aa={overlay.opacity:.3f}")
  graph.add(f"[{input_index}:v]{','.join(filters)}[{processed}]")
  enable = f":enable='{overlay.enable}'" if overlay.enable else ""
  graph.add(f"[{base}][{processed}]overlay=x='{overlay.x}':y='{overlay.y}'{enable}[{out}]")
  return out


def build_filter_complex(plan: RenderPlan, sink_audio: bool = False) -> tuple[str, str, str]:
  """(filter_complex, label vidéo de sortie, label audio de sortie).
  sink_audio : l'audio est consommé dans le graphe (sortie image seule)."""
  graph = _Graph()
  streams = [(_clip_video(graph, plan, i, c), _clip_audio(graph, i, c)) for i, c in enumerate(plan.clips)]
  video, audio = _join(graph, plan, streams)

  png_index = len(plan.clips)
  for group in plan.groups:
    canvas = graph.label("cv")
    zone = group.zone
    graph.add(f"color=c=black@0.0:s={zone.w}x{zone.h}:r={plan.fps}:d={plan.duration:.4f},format=rgba[{canvas}]")
    for overlay in group.overlays:
      canvas = _overlay(graph, canvas, overlay, png_index)
      png_index += 1
    merged = graph.label("g")
    graph.add(f"[{video}][{canvas}]overlay={zone.x}:{zone.y}[{merged}]")
    video = merged
  for overlay in plan.overlays:
    video = _overlay(graph, video, overlay, png_index)
    png_index += 1

  if plan.subtitles_file:
    subtitled = graph.label("st")
    fonts = f":fontsdir='{_escape(plan.fonts_dir)}'" if plan.fonts_dir else ""
    graph.add(f"[{video}]subtitles=filename='{_escape(plan.subtitles_file)}'{fonts}[{subtitled}]")
    video = subtitled

  graph.add(f"[{video}]format=yuv420p[vout]")
  graph.add(f"[{audio}]anullsink" if sink_audio else f"[{audio}]anull[aout]")
  return graph.render(), "vout", "aout"


def build_command(plan: RenderPlan, overlay_dir: str, output: Output) -> list[str]:
  """Arguments ffmpeg complets, sans le binaire ni les options d'exécution
  (-y, -progress), ajoutées par montage/renderer.py."""
  frame = isinstance(output, FrameOutput)
  filter_complex, video, audio = build_filter_complex(plan, sink_audio=frame)
  args = _inputs(plan, overlay_dir) + ["-filter_complex", filter_complex, "-map", f"[{video}]"]
  if frame:
    return args + ["-ss", f"{output.at:.4f}", "-frames:v", "1", output.path]
  return args + [
    "-map", f"[{audio}]", *VIDEO_CODEC_ARGS, "-r", str(plan.fps), *AUDIO_CODEC_ARGS, *MUX_ARGS,
    "-t", f"{plan.duration:.4f}", output.path,
  ]
