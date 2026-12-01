"""Layout of the storage volume: the ONLY place where a file path is built (docs/storage.md).

/storage/
  sources/{source_id}/      proxy.mp4, audio.mp3, lowres.mp4 (disposable), thumbnails/
  renders/{render_id}/      final.mp4, thumbnail.jpg
  tmp/{task_id}/            intermediates of a render (clips, segments, ASS), kept for a resume
  jobs/{user_id}/{job_id}/  plain downloads
  logs/                     application logs

An identifier is never used as is: `_component` refuses anything that could escape (separator,
`..`). Moving renders to object storage later only changes this package."""
import os
from typing import Union

from .. import config

Identifier = Union[str, int]

SOURCES_DIRNAME = "sources"
RENDERS_DIRNAME = "renders"
TMP_DIRNAME = "tmp"

PROXY_FILENAME = "proxy.mp4"
LOWRES_FILENAME = "lowres.mp4"
AUDIO_FILENAME = "audio.mp3"
THUMBNAILS_DIRNAME = "thumbnails"
RENDER_FINAL_FILENAME = "final.mp4"
RENDER_THUMBNAIL_FILENAME = "thumbnail.jpg"
JOB_FINAL_FILENAME = "final.mp4"


def base() -> str:
  """Root of the volume, read at every call so that tests can move it."""
  return config.STORAGE_BASE


def jobs_root() -> str:
  return config.STORAGE_ROOT


def _component(identifier: Identifier) -> str:
  """An identifier is a single path component, never a path."""
  value = str(identifier)
  if not value or value in (".", "..") or "/" in value or "\\" in value or "\x00" in value:
    raise ValueError(f"Identifiant invalide pour un chemin de stockage : {value!r}")
  return value


# ── Sources (clipper analyses) ────────────────────────────────────────────

def sources_root() -> str:
  return os.path.join(base(), SOURCES_DIRNAME)


def source_dir(source_id: Identifier) -> str:
  return os.path.join(sources_root(), _component(source_id))


def proxy_path(source_id: Identifier) -> str:
  return os.path.join(source_dir(source_id), PROXY_FILENAME)


def lowres_path(source_id: Identifier) -> str:
  return os.path.join(source_dir(source_id), LOWRES_FILENAME)


def audio_path(source_id: Identifier) -> str:
  return os.path.join(source_dir(source_id), AUDIO_FILENAME)


def thumbnails_dir(source_id: Identifier) -> str:
  return os.path.join(source_dir(source_id), THUMBNAILS_DIRNAME)


# ── Final renders ─────────────────────────────────────────────────────────

def renders_root() -> str:
  return os.path.join(base(), RENDERS_DIRNAME)


def render_dir(render_id: Identifier) -> str:
  return os.path.join(renders_root(), _component(render_id))


def render_final_path(render_id: Identifier) -> str:
  return os.path.join(render_dir(render_id), RENDER_FINAL_FILENAME)


def render_thumbnail_path(render_id: Identifier) -> str:
  return os.path.join(render_dir(render_id), RENDER_THUMBNAIL_FILENAME)


# ── Temporary files (one folder per task) ───────────────────────────────────

def tmp_root() -> str:
  return os.path.join(base(), TMP_DIRNAME)


def tmp_dir(task_key: Identifier) -> str:
  """Working folder of a task (keyed by task id, else render id)."""
  return os.path.join(tmp_root(), _component(task_key))


# ── Download jobs ─────────────────────────────────────────────────────────

def user_jobs_dir(user_id: Identifier) -> str:
  return os.path.join(jobs_root(), _component(user_id))


def job_dir(user_id: Identifier, job_id: Identifier) -> str:
  return os.path.join(user_jobs_dir(user_id), _component(job_id))


JOB_AUDIO_FILENAME = "final.mp3"


def job_final_path(user_id: Identifier, job_id: Identifier) -> str:
  """The download's file: its MP3 for an audio download, else the MP4 (also the answer when
  neither exists yet)."""
  directory = job_dir(user_id, job_id)
  audio = os.path.join(directory, JOB_AUDIO_FILENAME)
  return audio if os.path.isfile(audio) else os.path.join(directory, JOB_FINAL_FILENAME)


def job_output_path(user_id: Identifier, job_id: Identifier, audio: bool) -> str:
  """Where the pipeline writes the file of a new download."""
  return os.path.join(job_dir(user_id, job_id), JOB_AUDIO_FILENAME if audio else JOB_FINAL_FILENAME)


def job_thumbnail_path(user_id: Identifier, job_id: Identifier) -> str:
  return os.path.join(job_dir(user_id, job_id), "thumbnail.jpg")


def job_subdir(user_id: Identifier, job_id: Identifier, name: str) -> str:
  return os.path.join(job_dir(user_id, job_id), _component(name))


# ── Account data archives ───────────────────────────────────────────────────

def exports_root() -> str:
  return os.path.join(base(), "exports")


def export_path(user_id: Identifier, export_id: Identifier) -> str:
  return os.path.join(exports_root(), _component(user_id), _component(export_id) + ".zip")


# ── Misc ──────────────────────────────────────────────────────────────────

def logs_dir() -> str:
  return config.APP_LOG_DIR


def test_results_dir() -> str:
  """JSON outputs of the manual test scripts (scripts/clipper_test.py)."""
  return os.path.join(base(), "clipper_test_results")


def is_under_storage(path: str) -> bool:
  """True if `path`, links resolved, is inside the volume: the guard against path traversal for any
  file served from a path stored in the database."""
  roots = {os.path.realpath(base()), os.path.realpath(jobs_root())}
  real = os.path.realpath(path)
  return any(real == root or real.startswith(root + os.sep) for root in roots)
