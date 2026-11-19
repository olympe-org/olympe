import os

import pytest

from app.services import ffmpeg, yt_dlp


@pytest.fixture(autouse=True)
def fake_ensure_valid_media(monkeypatch):
  """Ces tests portent sur la CONSTRUCTION de la commande yt-dlp (sélecteurs
  de format, proxy...), pas sur l'intégrité du fichier produit (déjà testée
  dans test_download_resilience.py) — _touch_mp4 crée un .mp4 vide, que la
  vraie validation ffprobe rejetterait à juste titre mais hors sujet ici."""
  async def ok(path):
    return None
  monkeypatch.setattr(ffmpeg, "ensure_valid_media", ok)


@pytest.fixture
def proxy_env(monkeypatch):
  monkeypatch.setenv("YTDLP_PROXY", "socks5://127.0.0.1:1080")
  monkeypatch.setenv("FFMPEG_HTTP_PROXY", "http://privoxy:8118")


def _touch_mp4(output_dir: str) -> None:
  open(os.path.join(output_dir, "video.mp4"), "w").close()


def test_apply_proxy_true_adds_both_proxy_flags(tmp_path, proxy_env, monkeypatch):
  calls = []

  async def fake_run_ytdlp(cmd, job_id, label=None):
    calls.append(cmd)
    _touch_mp4(str(tmp_path))
    return 0, b""

  monkeypatch.setattr(yt_dlp, "_run_ytdlp", fake_run_ytdlp)

  import asyncio
  asyncio.run(yt_dlp.download("job1", "https://example.com/v", str(tmp_path), apply_proxy=True))

  cmd = calls[0]
  assert "--proxy" in cmd and "socks5://127.0.0.1:1080" in cmd
  assert "--downloader-args" in cmd
  assert "ffmpeg_i:-http_proxy http://privoxy:8118" in cmd


def test_apply_proxy_false_ignores_env_proxies(tmp_path, proxy_env, monkeypatch):
  calls = []

  async def fake_run_ytdlp(cmd, job_id, label=None):
    calls.append(cmd)
    _touch_mp4(str(tmp_path))
    return 0, b""

  monkeypatch.setattr(yt_dlp, "_run_ytdlp", fake_run_ytdlp)

  import asyncio
  asyncio.run(yt_dlp.download("job1", "https://example.com/v", str(tmp_path), apply_proxy=False))

  cmd = calls[0]
  assert "--proxy" not in cmd
  assert "ffmpeg_i:-http_proxy http://privoxy:8118" not in " ".join(cmd)


def test_allow_full_fallback_false_raises_without_retrying(tmp_path, monkeypatch):
  calls = []

  async def fake_run_ytdlp(cmd, job_id, label=None):
    calls.append(cmd)
    return 1, b"ERROR: ffmpeg does not support SOCKS proxies"

  monkeypatch.setattr(yt_dlp, "_run_ytdlp", fake_run_ytdlp)

  import asyncio
  with pytest.raises(yt_dlp.RangeDownloadError):
    asyncio.run(yt_dlp.download(
      "job1", "https://example.com/v", str(tmp_path),
      start_time="00:00:10", duration=20, allow_full_fallback=False,
    ))

  assert len(calls) == 1  # pas de retry sans bornes


def test_audio_language_none_uses_default_format(tmp_path, monkeypatch):
  calls = []

  async def fake_run_ytdlp(cmd, job_id, label=None):
    calls.append(cmd)
    _touch_mp4(str(tmp_path))
    return 0, b""

  monkeypatch.setattr(yt_dlp, "_run_ytdlp", fake_run_ytdlp)

  import asyncio
  asyncio.run(yt_dlp.download("job1", "https://example.com/v", str(tmp_path), audio_language=None))

  fmt = calls[0][calls[0].index("--format") + 1]
  assert fmt == yt_dlp._FORMAT
  assert "language=" not in fmt


def test_audio_language_set_builds_language_aware_format(tmp_path, monkeypatch):
  calls = []

  async def fake_run_ytdlp(cmd, job_id, label=None):
    calls.append(cmd)
    _touch_mp4(str(tmp_path))
    return 0, b""

  monkeypatch.setattr(yt_dlp, "_run_ytdlp", fake_run_ytdlp)

  import asyncio
  asyncio.run(yt_dlp.download("job1", "https://example.com/v", str(tmp_path), audio_language="fr"))

  fmt = calls[0][calls[0].index("--format") + 1]
  assert "bestaudio[language=fr]" in fmt
  assert fmt != yt_dlp._FORMAT
  # Pas de HLS combiné en tête : vérifié que les langues alternatives n'y
  # apparaissent que dans les formats DASH séparés (test réel en conversation).
  assert not fmt.startswith("best[protocol*=m3u8]")


def test_allow_full_fallback_true_retries_without_sections(tmp_path, monkeypatch):
  calls = []

  async def fake_run_ytdlp(cmd, job_id, label=None):
    calls.append(cmd)
    if "--download-sections" in cmd:
      return 1, b"ERROR: some transient failure"
    _touch_mp4(str(tmp_path))
    return 0, b""

  monkeypatch.setattr(yt_dlp, "_run_ytdlp", fake_run_ytdlp)

  import asyncio
  path, sections_used = asyncio.run(yt_dlp.download(
    "job1", "https://example.com/v", str(tmp_path),
    start_time="00:00:10", duration=20, allow_full_fallback=True,
  ))

  assert len(calls) == 2
  assert sections_used is False
  assert path.endswith("video.mp4")


def test_audio_only_asks_for_the_audio_track_as_mp3_and_a_section(tmp_path, monkeypatch):
  calls = []

  async def fake_run_ytdlp(cmd, job_id, label=None):
    calls.append(cmd)
    open(os.path.join(str(tmp_path), "seg.mp3"), "w").close()
    return 0, b""
  monkeypatch.setattr(yt_dlp, "_run_ytdlp", fake_run_ytdlp)

  import asyncio
  path, used = asyncio.run(yt_dlp.download("j", "https://x", str(tmp_path), start_time="100.000", duration=30,
                                           audio_only=True, audio_language="fr", allow_full_fallback=False))
  cmd = calls[0]
  assert path.endswith("seg.mp3") and used
  assert cmd[cmd.index("--format") + 1] == "bestaudio[language=fr]/bestaudio/best"
  assert "--extract-audio" in cmd and cmd[cmd.index("--audio-format") + 1] == "mp3"
  assert "--format-sort" not in cmd                      # aucun critère vidéo
  assert any(a.startswith("*00:01:40.000-") for a in cmd)  # seule la plage demandée
