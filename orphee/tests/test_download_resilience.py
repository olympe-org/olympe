"""Résistance des fichiers vidéo/audio produits par le pipeline clipper
(brief phase A, incident réel 2026-11-18 puis suite) : un worker tué en
plein téléchargement/encodage peut laisser un fichier au nom de sortie
final mais tronqué (pas de moov atom). Rien en amont ne vérifiait son
intégrité, seulement sa présence — la corruption se propageait en silence
jusqu'à un échec confus, bien plus tard dans le pipeline.

Invariant visé : CHAQUE fonction qui produit un fichier vidéo/audio
(yt_dlp.download, ffmpeg.cut_copy/make_proxy_720p/make_lowres_360p/
extract_chunk/extract_audio_mono/extract_verify_clip) le valide elle-même
via ffmpeg.ensure_valid_media avant de le retourner, avec un code dédié
(SOURCE_FILE_CORRUPT, jamais INTERNAL)."""
import asyncio
import os

import pytest

from app.services import clipper_pipeline, ffmpeg, yt_dlp
from app.services.clipper_errors import ClipperError

pytestmark = pytest.mark.asyncio


async def _make_real_video(path: str, duration: int = 1) -> None:
  proc = await asyncio.create_subprocess_exec(
    "ffmpeg", "-y", "-f", "lavfi", "-i", f"testsrc=duration={duration}:size=160x120:rate=10",
    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", path,
    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
  )
  await proc.wait()
  assert proc.returncode == 0, "génération de la vidéo de test (ffmpeg) a échoué"


# ── ffmpeg.ensure_valid_media (réel, ffprobe) ───────────────────────────────

async def test_ensure_valid_media_rejects_truncated_file(tmp_path):
  path = str(tmp_path / "truncated.mp4")
  with open(path, "wb") as f:
    f.write(b"not a real mp4 file, no moov atom here")

  with pytest.raises(ClipperError) as exc_info:
    await ffmpeg.ensure_valid_media(path)
  assert exc_info.value.code == "SOURCE_FILE_CORRUPT"


async def test_ensure_valid_media_rejects_missing_file(tmp_path):
  with pytest.raises(ClipperError) as exc_info:
    await ffmpeg.ensure_valid_media(str(tmp_path / "does-not-exist.mp4"))
  assert exc_info.value.code == "SOURCE_FILE_CORRUPT"


async def test_ensure_valid_media_accepts_a_real_video(tmp_path):
  path = str(tmp_path / "real.mp4")
  await _make_real_video(path)

  await ffmpeg.ensure_valid_media(path)  # ne doit pas lever


# ── Chaque producteur appelle bien la validation (mocké, logique de câblage) ─

@pytest.fixture
def fake_run(monkeypatch):
  """Remplace le vrai sous-process ffmpeg par un simple `touch` du fichier de
  sortie — isole le câblage (appelle-t-on ensure_valid_media ?) de ffmpeg
  lui-même, déjà couvert par les tests ci-dessus."""
  async def fake(job_id, *args, label="ffmpeg"):
    output_path = args[-1]
    with open(output_path, "wb") as f:
      f.write(b"fake output")
  monkeypatch.setattr(ffmpeg, "_run", fake)


@pytest.fixture
def fake_ensure_valid_media_raises(monkeypatch):
  calls = []
  async def fake(path):
    calls.append(path)
    raise ClipperError("SOURCE_FILE_CORRUPT", f"invalide ou incomplet ({path})")
  monkeypatch.setattr(ffmpeg, "ensure_valid_media", fake)
  return calls


async def test_cut_copy_validates_its_output(tmp_path, fake_run, fake_ensure_valid_media_raises):
  with pytest.raises(ClipperError, match="invalide ou incomplet"):
    await ffmpeg.cut_copy("s1", "source.mp4", "00:00:00", 5, str(tmp_path / "cut.mp4"))
  assert fake_ensure_valid_media_raises == [str(tmp_path / "cut.mp4")]


async def test_make_lowres_360p_validates_its_output(tmp_path, fake_run, fake_ensure_valid_media_raises):
  with pytest.raises(ClipperError, match="invalide ou incomplet"):
    await ffmpeg.make_lowres_360p("s1", "source.mp4", str(tmp_path / "lowres.mp4"))
  assert fake_ensure_valid_media_raises == [str(tmp_path / "lowres.mp4")]


async def test_extract_audio_mono_validates_its_output(tmp_path, fake_run, fake_ensure_valid_media_raises):
  with pytest.raises(ClipperError, match="invalide ou incomplet"):
    await ffmpeg.extract_audio_mono("s1", "source.mp4", str(tmp_path / "audio.mp3"))
  assert fake_ensure_valid_media_raises == [str(tmp_path / "audio.mp3")]


async def test_extract_chunk_validates_its_output(tmp_path, fake_run, fake_ensure_valid_media_raises):
  with pytest.raises(ClipperError, match="invalide ou incomplet"):
    await ffmpeg.extract_chunk("s1", "source.mp4", 0.0, 10.0, str(tmp_path / "chunk_0.mp4"))
  assert fake_ensure_valid_media_raises == [str(tmp_path / "chunk_0.mp4")]


async def test_extract_verify_clip_validates_its_output(tmp_path, fake_run, fake_ensure_valid_media_raises):
  with pytest.raises(ClipperError, match="invalide ou incomplet"):
    await ffmpeg.extract_verify_clip("s1", "source.mp4", 1.0, 5.0, 1.0, str(tmp_path / "verify_clip.mp4"))
  assert fake_ensure_valid_media_raises == [str(tmp_path / "verify_clip.mp4")]


async def test_make_proxy_720p_remux_branch_validates_its_output(tmp_path, fake_run, fake_ensure_valid_media_raises, monkeypatch):
  monkeypatch.setattr(ffmpeg, "probe_video_stream", lambda source: _value(("h264", 480)))
  with pytest.raises(ClipperError, match="invalide ou incomplet"):
    await ffmpeg.make_proxy_720p("s1", "source.mp4", str(tmp_path / "proxy.mp4"))
  assert fake_ensure_valid_media_raises == [str(tmp_path / "proxy.mp4")]


async def test_make_proxy_720p_reencode_branch_validates_its_output(tmp_path, fake_run, fake_ensure_valid_media_raises, monkeypatch):
  monkeypatch.setattr(ffmpeg, "probe_video_stream", lambda source: _value(("av1", 1080)))
  with pytest.raises(ClipperError, match="invalide ou incomplet"):
    await ffmpeg.make_proxy_720p("s1", "source.mp4", str(tmp_path / "proxy.mp4"))
  assert fake_ensure_valid_media_raises == [str(tmp_path / "proxy.mp4")]


def _value(v):
  async def f():
    return v
  return f()


# ── yt_dlp.download valide aussi son fichier de sortie ──────────────────────

async def test_yt_dlp_download_validates_its_output(tmp_path, monkeypatch):
  async def fake_run_ytdlp(cmd, job_id, label=None):
    output_path = os.path.join(str(tmp_path), "video.mp4")
    with open(output_path, "wb") as f:
      f.write(b"not a real mp4 file, no moov atom here")
    return 0, b""
  monkeypatch.setattr(yt_dlp, "_run_ytdlp", fake_run_ytdlp)

  with pytest.raises(ClipperError) as exc_info:
    await yt_dlp.download("s1", "https://x", str(tmp_path))
  assert exc_info.value.code == "SOURCE_FILE_CORRUPT"


# ── _download_one_variant : dossier de travail vidé avant chaque tentative ──

async def test_download_one_variant_clears_stale_files_before_downloading(tmp_path, monkeypatch):
  work_dir = str(tmp_path / "_dl_low")
  os.makedirs(work_dir, exist_ok=True)
  stale = os.path.join(work_dir, "old-video-from-a-killed-attempt.mp4")
  with open(stale, "wb") as f:
    f.write(b"leftover from a previous, killed attempt")

  seen_dir_contents_at_download_time = {}

  async def fake_download(job_id, url, output_dir, **kw):
    seen_dir_contents_at_download_time["listing"] = os.listdir(output_dir)
    fresh = os.path.join(output_dir, "fresh.mp4")
    with open(fresh, "wb") as f:
      f.write(b"fresh download")
    return fresh, False

  monkeypatch.setattr(yt_dlp, "download", fake_download)

  result = await clipper_pipeline._download_one_variant(
    "s1", "https://x", work_dir, requested_start=0.0, requested_end=5.0, audio_language=None,
    apply_proxy=False, use_whole=False, source_duration=None, max_height=360,
  )

  assert seen_dir_contents_at_download_time["listing"] == []
  assert not os.path.exists(stale)
  assert result.endswith("fresh.mp4")


async def test_download_one_variant_propagates_corruption_from_yt_dlp(tmp_path, monkeypatch):
  work_dir = str(tmp_path / "_dl_low")

  async def fake_download_raises(job_id, url, output_dir, **kw):
    raise ClipperError("SOURCE_FILE_CORRUPT", "invalide ou incomplet")

  monkeypatch.setattr(yt_dlp, "download", fake_download_raises)

  with pytest.raises(ClipperError, match="invalide ou incomplet"):
    await clipper_pipeline._download_one_variant(
      "s1", "https://x", work_dir, requested_start=0.0, requested_end=5.0, audio_language=None,
      apply_proxy=False, use_whole=False, source_duration=None, max_height=360,
    )
