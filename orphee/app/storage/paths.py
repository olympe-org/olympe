"""Arborescence unique du volume de stockage — SEUL endroit où un chemin de
fichier est construit (orphee/docs/storage.md).

    /storage/
      sources/{source_id}/          proxy.mp4, audio.mp3, lowres.mp4 (jetables), thumbnails/
      renders/{render_id}/          final.mp4, thumbnail.jpg (rendus finaux)
      tmp/{task_id}/                intermédiaires d'un rendu (clips, segments, ASS), reprise
      jobs/{user_id}/{job_id}/      anciens jobs (compilations / téléchargements simples)
      logs/                         journaux applicatifs

Un identifiant n'est jamais utilisé tel quel dans un chemin : `_component`
refuse tout ce qui pourrait en sortir (séparateur, `..`). Pour ranger un jour
les rendus sur un stockage objet S3 (OVH Object Storage), seul ce paquet
change : les appelants ne manipulent que des clés renvoyées ici."""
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
JOB_METADATA_FILENAME = "job.json"


def base() -> str:
  """Racine du volume (relue à chaque appel : les tests la déplacent)."""
  return config.STORAGE_BASE


def jobs_root() -> str:
  return config.STORAGE_ROOT


def _component(identifier: Identifier) -> str:
  """Un identifiant = un seul composant de chemin, jamais un chemin."""
  value = str(identifier)
  if not value or value in (".", "..") or "/" in value or "\\" in value or "\x00" in value:
    raise ValueError(f"Identifiant invalide pour un chemin de stockage : {value!r}")
  return value


# ── Sources (analyses clipper) ──────────────────────────────────────────────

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


def source_work_dir(source_id: Identifier, name: str) -> str:
  """Sous-dossier de travail d'un téléchargement (`_dl_*`), dans le dossier
  de la source : vidé/supprimé par le pipeline, jamais servi."""
  return os.path.join(source_dir(source_id), _component(name))


# ── Rendus finaux ────────────────────────────────────────────────────────────

def renders_root() -> str:
  return os.path.join(base(), RENDERS_DIRNAME)


def render_dir(render_id: Identifier) -> str:
  return os.path.join(renders_root(), _component(render_id))


def render_final_path(render_id: Identifier) -> str:
  return os.path.join(render_dir(render_id), RENDER_FINAL_FILENAME)


def render_thumbnail_path(render_id: Identifier) -> str:
  return os.path.join(render_dir(render_id), RENDER_THUMBNAIL_FILENAME)


# ── Temporaires (une tâche = un dossier) ────────────────────────────────────

def tmp_root() -> str:
  return os.path.join(base(), TMP_DIRNAME)


def tmp_dir(task_key: Identifier) -> str:
  """Dossier de travail d'une tâche (clé = id de tâche, à défaut id du rendu)."""
  return os.path.join(tmp_root(), _component(task_key))


# ── Anciens jobs ─────────────────────────────────────────────────────────────

def user_jobs_dir(user_id: Identifier) -> str:
  return os.path.join(jobs_root(), _component(user_id))


def job_dir(user_id: Identifier, job_id: Identifier) -> str:
  return os.path.join(user_jobs_dir(user_id), _component(job_id))


def job_final_path(user_id: Identifier, job_id: Identifier) -> str:
  return os.path.join(job_dir(user_id, job_id), JOB_FINAL_FILENAME)


def job_metadata_path(user_id: Identifier, job_id: Identifier) -> str:
  return os.path.join(job_dir(user_id, job_id), JOB_METADATA_FILENAME)


def job_subdir(user_id: Identifier, job_id: Identifier, name: str) -> str:
  return os.path.join(job_dir(user_id, job_id), _component(name))


# ── Divers ───────────────────────────────────────────────────────────────────

def logs_dir() -> str:
  return config.APP_LOG_DIR


def test_results_dir() -> str:
  """Sorties JSON des scripts de test réel (scripts/clipper_test.py)."""
  return os.path.join(base(), "clipper_test_results")


def is_under_storage(path: str) -> bool:
  """Vrai si `path` (liens résolus) est sous le volume — garde contre la
  traversée de répertoire pour tout fichier servi depuis un chemin en base."""
  roots = {os.path.realpath(base()), os.path.realpath(jobs_root())}
  real = os.path.realpath(path)
  return any(real == root or real.startswith(root + os.sep) for root in roots)
