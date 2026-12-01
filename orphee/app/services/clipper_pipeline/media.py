"""Files derived from the source: low-resolution copy, audio, player proxy and thumbnails."""
import asyncio
import os
import shutil
from ... import clipper_store
from ...config import CLIPPER_PROXY_FFMPEG_THREADS
from .. import ffmpeg
from .common import _classify_non_clipper_error


async def _make_lowres_and_audio(
  source_id: str, source_task: "asyncio.Task | None", source_video: str, lowres: str, audio: str,
  lowres_native: str | None = None,
) -> None:
  """The 360p copy and the audio run in parallel and each posts its own message when done, so they can
  be timed separately on the live stream.

  lowres_native: a file already downloaded in 360p, copied as is. It also feeds the audio extraction
  (its cost does not depend on the video resolution), so neither waits for `source_task`. Without it,
  both are produced from `source_video`, after `source_task`."""
  async def _lowres():
    if lowres_native and os.path.exists(lowres_native):
      shutil.copy2(lowres_native, lowres)
    else:
      if source_task is not None:
        await source_task
      await ffmpeg.make_lowres_360p(source_id, source_video, lowres)
    await clipper_store.step_progress(source_id, "lowres_audio", "lowres_360p")
    await clipper_store.update_source(source_id, message="360p : terminé.")

  async def _audio():
    audio_source = lowres_native if (lowres_native and os.path.exists(lowres_native)) else None
    if audio_source is None and source_task is not None:
      await source_task
    await ffmpeg.extract_audio_mono(source_id, audio_source or source_video, audio)
    await clipper_store.step_progress(source_id, "lowres_audio", "audio")
    await clipper_store.update_source(source_id, message="Audio : terminé.")

  await asyncio.gather(_lowres(), _audio())
  if lowres_native and os.path.exists(lowres_native):
    shutil.rmtree(os.path.dirname(lowres_native), ignore_errors=True)


async def _run_proxy_step(
  source_id: str, source_task: "asyncio.Task | None", source_video: str, proxy: str, proxy_native: str | None = None,
) -> bool:
  """Non critical: a failure only adds a warning.

  Runs in the background and is not awaited by the main flow (`analyzed` never depends on it), so it
  persists its own result.

  proxy_native: a 720p file already downloaded, just moved. Without it, the proxy is encoded from
  `source_video`, after `source_task`."""
  await clipper_store.step_start(source_id, "proxy_720p")
  try:
    if proxy_native and os.path.exists(proxy_native):
      os.makedirs(os.path.dirname(proxy), exist_ok=True)
      shutil.move(proxy_native, proxy)
      shutil.rmtree(os.path.dirname(proxy_native), ignore_errors=True)
    else:
      if source_task is not None:
        await source_task
      await ffmpeg.make_proxy_720p(source_id, source_video, proxy, threads=CLIPPER_PROXY_FFMPEG_THREADS or None)
    await clipper_store.update_source(source_id, proxy_path=proxy)
    await clipper_store.step_done(source_id, "proxy_720p")
    return True
  except Exception as e:
    err = _classify_non_clipper_error(e)
    await clipper_store.step_failed(source_id, "proxy_720p", err.code, err.message)
    await clipper_store.add_warning(source_id, "Aperçu vidéo (lecture/scrub) indisponible pour cette analyse.")
    print(f"[clipper] source={source_id} proxy 720p non généré (non bloquant) : {e}")
    return False


async def _run_thumbnails_step(source_id: str, video: str, thumb_dir: str, contents: list[dict]) -> list[dict]:
  """Non critical: on failure the analysis stays `analyzed` with a warning and the front shows a
  placeholder instead of the thumbnail."""
  await clipper_store.step_start(source_id, "thumbnails")
  try:
    os.makedirs(thumb_dir, exist_ok=True)
    thumb_paths = [os.path.join(thumb_dir, f"content_{i}.jpg") for i in range(len(contents))]
    await asyncio.gather(*(
      ffmpeg.extract_frame(source_id, video, content["segments"][0]["start"] + 2, p)
      for content, p in zip(contents, thumb_paths)
    ))
    for content, p in zip(contents, thumb_paths):
      content["thumbnail_path"] = p
    await clipper_store.step_done(source_id, "thumbnails")
  except asyncio.CancelledError:
    raise
  except Exception as e:
    err = _classify_non_clipper_error(e)
    await clipper_store.step_failed(source_id, "thumbnails", err.code, err.message)
    await clipper_store.add_warning(source_id, "Miniatures indisponibles pour cette analyse.")
    print(f"[clipper] source={source_id} miniatures non générées (non bloquant) : {e}")
  return contents
