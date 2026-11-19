import pytest

from app import task_queue
from app.services import ffmpeg, source_audio, yt_dlp
from app.services.clipper_errors import ClipperError

pytestmark = pytest.mark.asyncio


def _async(value):
  async def f(*a, **kw):
    return value
  return f


async def test_only_the_needed_audio_range_is_downloaded(monkeypatch, tmp_path):
  seen = {}

  async def fake_download(job_id, url, out_dir, **kw):
    seen.update(kw, url=url)
    return str(tmp_path / "seg.mp3"), True
  monkeypatch.setattr(yt_dlp, "download", fake_download)
  monkeypatch.setattr(ffmpeg, "ensure_valid_media", _async(None))
  monkeypatch.setattr(source_audio, "record_pi_download_outcome", _async(None))

  path = await source_audio.download_audio_segment("m1", "https://x", "twitch", 120.0, 135.0, str(tmp_path), "fr")

  assert path.endswith("seg.mp3") and seen["audio_only"] is True
  assert (seen["start_time"], seen["duration"]) == ("120.000", 16)      # 15 s + 1 s de marge
  assert seen["allow_full_fallback"] is False                           # jamais la vidéo entière en silence


async def test_open_pi_circuit_requeues_without_consuming_an_attempt(monkeypatch, tmp_path):
  monkeypatch.setattr(source_audio, "YTDLP_PROXY_PLATFORMS", {"youtube"})
  monkeypatch.setattr(task_queue, "circuit_breaker_may_proceed", _async(False))
  with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
    await source_audio.download_audio_segment("m1", "https://x", "youtube", 0, 5, str(tmp_path), lease=task_queue.TaskLease("t", "w", 1))


async def test_range_failure_is_translated(monkeypatch, tmp_path):
  async def boom(*a, **kw):
    raise yt_dlp.RangeDownloadError("plage impossible")
  monkeypatch.setattr(yt_dlp, "download", boom)
  with pytest.raises(ClipperError) as exc:
    await source_audio.download_audio_segment("m1", "https://x", "twitch", 0, 5, str(tmp_path))
  assert exc.value.code == "RANGE_UNSUPPORTED_PLATFORM"
