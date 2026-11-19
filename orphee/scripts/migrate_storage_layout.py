#!/usr/bin/env python3
"""Range les fichiers existants selon l'arborescence centralisée (app/storage) —
script IDEMPOTENT pour l'environnement de dev (relançable sans effet).

    docker exec -it olympe-orphee python3 scripts/migrate_storage_layout.py --dry-run
    docker exec -it olympe-orphee python3 scripts/migrate_storage_layout.py
    docker exec -it olympe-orphee python3 scripts/migrate_storage_layout.py --drop-raw

Avant :  {jobs}/{user}/clipper/{source_id}/…       {jobs}/{user}/montage/{render_id}/…
Après :  {base}/sources/{source_id}/…              {base}/renders/{render_id}/{final.mp4,thumbnail.jpg}

- les dossiers `_dl_*` (téléchargements interrompus) sont supprimés ;
- les fichiers intermédiaires d'un rendu (clips, overlays, subtitles.ass…) sont supprimés ;
- `raw.mp4` (brut 1080p, plus jamais produit) est déplacé tel quel, sauf avec
  --drop-raw qui le supprime (le nettoyeur de rétention le supprimerait de
  toute façon à l'expiration de la source) ;
- les anciens « jobs » ({jobs}/{user}/{job_id}) ne bougent pas ;
- les chemins en base (sources, miniatures de moments, rendus) sont alignés sur
  le disque à CHAQUE exécution (même sans rien à déplacer) : `raw_path` est
  remis à NULL ; un rejeu répare une base restée en arrière.
Aucune ligne n'est supprimée en base."""
import argparse
import asyncio
import os
import shutil
import sys
import uuid
from dataclasses import dataclass
from typing import Optional

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from app import config  # noqa: E402
from app.storage import fsops, paths  # noqa: E402

RENDER_KEPT_FILES = (paths.RENDER_FINAL_FILENAME, paths.RENDER_THUMBNAIL_FILENAME)
SOURCE_DB_FILES = {"proxy_path": paths.PROXY_FILENAME, "lowres_path": paths.LOWRES_FILENAME, "audio_path": paths.AUDIO_FILENAME}


@dataclass(frozen=True)
class Move:
  kind: str       # "source" | "render"
  entity_id: str
  old_dir: str
  new_dir: str


def plan(legacy_root: Optional[str] = None) -> list[Move]:
  """Les dossiers à déplacer, d'après l'ancienne arborescence par utilisateur."""
  root = legacy_root or paths.jobs_root()
  moves: list[Move] = []
  if not os.path.isdir(root):
    return moves
  for user in sorted(os.listdir(root)):
    for subdir, kind, target in (("clipper", "source", paths.source_dir), ("montage", "render", paths.render_dir)):
      parent = os.path.join(root, user, subdir)
      if not os.path.isdir(parent):
        continue
      for entity_id in sorted(os.listdir(parent)):
        old = os.path.join(parent, entity_id)
        if os.path.isdir(old):
          moves.append(Move(kind, entity_id, old, target(entity_id)))
  return moves


def _move_tree(old: str, new: str, keep: Optional[tuple[str, ...]] = None) -> None:
  """Fusionne `old` dans `new` (un fichier déjà présent à destination gagne),
  puis supprime `old`. Rejouable après interruption."""
  os.makedirs(new, exist_ok=True)
  for name in sorted(os.listdir(old)):
    if keep is not None and name not in keep:
      continue
    source, target = os.path.join(old, name), os.path.join(new, name)
    if os.path.exists(target):
      continue
    shutil.move(source, target)


def apply(moves: list[Move], drop_raw: bool = False, dry_run: bool = False) -> dict:
  """Déplace et nettoie ; retourne un compte rendu. `dry_run` : ne touche à rien."""
  report = {"moved": 0, "deleted_bytes": 0, "stale_dirs": 0, "skipped_existing": 0}
  for move in moves:
    if move.kind == "source":
      for name in sorted(os.listdir(move.old_dir)):
        stale = name.startswith("_dl_") or (drop_raw and name == "raw.mp4")
        if stale:
          full = os.path.join(move.old_dir, name)
          report["stale_dirs"] += 1
          report["deleted_bytes"] += fsops.path_size(full)
          if not dry_run:
            fsops.delete_path(full, "migration du stockage : fichier obsolète")
      if dry_run:
        report["moved"] += 1
        continue
      _move_tree(move.old_dir, move.new_dir)
    else:
      if dry_run:
        report["moved"] += 1
        continue
      _move_tree(move.old_dir, move.new_dir, keep=RENDER_KEPT_FILES)
    fsops.delete_quietly(move.old_dir, "migration du stockage : reste de l'ancien dossier")
    report["moved"] += 1
  if not dry_run:
    for user in os.listdir(paths.jobs_root()) if os.path.isdir(paths.jobs_root()) else []:
      for subdir in ("clipper", "montage"):
        parent = os.path.join(paths.jobs_root(), user, subdir)
        if os.path.isdir(parent) and not os.listdir(parent):
          os.rmdir(parent)
  return report


def _is_uuid(value: str) -> bool:
  try:
    uuid.UUID(value)
    return True
  except ValueError:
    return False


def db_updates() -> list[tuple[str, tuple]]:
  """Requêtes (SQL, paramètres) qui alignent la base sur ce qui est RÉELLEMENT
  dans la nouvelle arborescence — calculées depuis le disque, pas depuis le
  plan de déplacement : rejouer le script répare une base restée en arrière
  (interruption entre le déplacement et la mise à jour). Les dossiers dont le
  nom n'est pas un UUID (restes de tests) n'ont pas de ligne : ignorés."""
  queries: list[tuple[str, tuple]] = []
  sources_root, renders_root = paths.sources_root(), paths.renders_root()
  for source_id in sorted(os.listdir(sources_root)) if os.path.isdir(sources_root) else []:
    if not _is_uuid(source_id):
      continue
    directory = paths.source_dir(source_id)
    sets, params = ["raw_path = NULL"], []
    for column, filename in SOURCE_DB_FILES.items():
      new_file = os.path.join(directory, filename)
      if os.path.isfile(new_file):
        sets.append(f"{column} = %s")
        params.append(new_file)
    queries.append((f"UPDATE orphee_clipper_sources SET {', '.join(sets)} WHERE id = %s", (*params, source_id)))
    queries.append((
      "UPDATE orphee_clipper_moments SET thumbnail_path = %s || '/' || substring(thumbnail_path from '[^/]+$') "
      "WHERE source_id = %s AND thumbnail_path IS NOT NULL AND thumbnail_path NOT LIKE %s",
      (paths.thumbnails_dir(source_id), source_id, paths.thumbnails_dir(source_id) + "/%"),
    ))
  for render_id in sorted(os.listdir(renders_root)) if os.path.isdir(renders_root) else []:
    if not _is_uuid(render_id):
      continue
    queries.append((
      "UPDATE orphee_montage_renders SET output_path = %s, thumbnail_path = %s WHERE id = %s AND output_path IS NOT NULL",
      (paths.render_final_path(render_id), paths.render_thumbnail_path(render_id), render_id),
    ))
  return queries


async def main(args: argparse.Namespace) -> None:
  import psycopg
  moves = plan()
  print(f"{len(moves)} dossier(s) à ranger ({sum(m.kind == 'source' for m in moves)} sources, "
        f"{sum(m.kind == 'render' for m in moves)} rendus){' — simulation' if args.dry_run else ''}.")
  report = apply(moves, drop_raw=args.drop_raw, dry_run=args.dry_run)
  print(f"Terminé : {report['moved']} déplacé(s), {report['stale_dirs']} obsolète(s) supprimé(s) "
        f"({report['deleted_bytes'] / 1e9:.2f} Go).")
  if args.dry_run:
    return
  async with await psycopg.AsyncConnection.connect(config.DATABASE_URL) as conn:
    queries = db_updates()
    for query, params in queries:
      await conn.execute(query, params)
    await conn.commit()
  print(f"Base alignée sur le disque ({len(queries)} requête(s)). Rien n'a été supprimé en base.")


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
  parser.add_argument("--dry-run", action="store_true", help="Affiche ce qui serait fait, sans rien modifier")
  parser.add_argument("--drop-raw", action="store_true", help="Supprime les raw.mp4 (brut 1080p obsolète) au lieu de les déplacer")
  asyncio.run(main(parser.parse_args()))
