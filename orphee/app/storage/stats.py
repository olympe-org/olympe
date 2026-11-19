"""Statistiques de stockage (admin) : disque, répartition par catégorie,
réservations, plus gros consommateurs. Lecture seule."""
import os

from ..pg import fetch_all
from . import fsops, paths, reservations
from .settings import Policy

TOP_COUNT = 10

SOURCE_FILE_CATEGORIES = {
  paths.PROXY_FILENAME: "proxies_720p",
  paths.AUDIO_FILENAME: "audio",
  paths.LOWRES_FILENAME: "lowres_360p",
}


def _empty_breakdown() -> dict[str, int]:
  return {"proxies_720p": 0, "audio": 0, "lowres_360p": 0, "thumbnails": 0, "sources_other": 0,
          "renders": 0, "render_thumbnails": 0, "intermediates_and_tmp": 0, "jobs_legacy": 0, "logs": 0, "other": 0}


def scan_sources() -> tuple[dict[str, int], dict[str, int]]:
  """(octets par catégorie, octets par source_id)."""
  breakdown = _empty_breakdown()
  per_source: dict[str, int] = {}
  root = paths.sources_root()
  if not os.path.isdir(root):
    return breakdown, per_source
  for source_id in os.listdir(root):
    directory = os.path.join(root, source_id)
    total = 0
    for file_path in fsops.iter_files(directory):
      size = fsops.path_size(file_path)
      relative = os.path.relpath(file_path, directory)
      if relative.startswith(paths.THUMBNAILS_DIRNAME + os.sep):
        breakdown["thumbnails"] += size
      else:
        breakdown[SOURCE_FILE_CATEGORIES.get(relative, "sources_other")] += size
      total += size
    per_source[source_id] = total
  return breakdown, per_source


def scan_renders() -> tuple[dict[str, int], dict[str, int]]:
  breakdown = _empty_breakdown()
  per_render: dict[str, int] = {}
  root = paths.renders_root()
  if not os.path.isdir(root):
    return breakdown, per_render
  for render_id in os.listdir(root):
    directory = os.path.join(root, render_id)
    total = 0
    for file_path in fsops.iter_files(directory):
      size = fsops.path_size(file_path)
      key = "renders" if os.path.basename(file_path) == paths.RENDER_FINAL_FILENAME else "render_thumbnails"
      breakdown[key] += size
      total += size
    per_render[render_id] = total
  return breakdown, per_render


async def collect(policy: Policy) -> dict:
  usage = fsops.disk_usage()
  state = await reservations.current_state(policy)

  by_category = _empty_breakdown()
  source_cat, per_source = scan_sources()
  render_cat, per_render = scan_renders()
  for part in (source_cat, render_cat):
    for key, value in part.items():
      by_category[key] += value
  by_category["intermediates_and_tmp"] = fsops.path_size(paths.tmp_root())
  by_category["jobs_legacy"] = fsops.path_size(paths.jobs_root())
  by_category["logs"] = fsops.path_size(paths.logs_dir())
  known = sum(by_category.values())
  # Le reste du volume (cookies, tokens, résultats de tests… et les systèmes de fichiers partagés).
  by_category["other"] = max(fsops.path_size(paths.base()) - known, 0)

  reservation_rows = await fetch_all(
    "SELECT kind, count(*)::int AS tasks, coalesce(sum(bytes), 0)::bigint AS bytes FROM orphee_storage_reservations "
    "WHERE released_at IS NULL GROUP BY kind ORDER BY kind")

  return {
    "disk": {"total_bytes": usage.total, "used_bytes": usage.used, "free_bytes": usage.free,
             "used_percent": round(usage.used_percent, 1)},
    "thresholds": {"purge_percent": policy.purge_threshold_percent, "block_percent": policy.block_threshold_percent,
                   "safety_margin_bytes": policy.safety_margin_bytes},
    "new_tasks_blocked": state.blocked,
    "available_for_new_tasks_bytes": state.available,
    "by_category_bytes": by_category,
    "reservations": {"total_bytes": state.reserved, "by_kind": [
      {"kind": r["kind"], "tasks": r["tasks"], "bytes": int(r["bytes"])} for r in reservation_rows]},
    "top_users": await _top_users(per_source, per_render),
    "top_sources": await _top_sources(per_source),
  }


async def _top_sources(per_source: dict[str, int]) -> list[dict]:
  top = sorted(per_source.items(), key=lambda kv: kv[1], reverse=True)[:TOP_COUNT]
  if not top:
    return []
  rows = {str(r["id"]): r for r in await fetch_all(
    "SELECT s.id, s.title, s.user_id, u.username FROM orphee_clipper_sources s JOIN orphee_users u ON u.id = s.user_id "
    "WHERE s.id::text = ANY(%s)", ([k for k, _ in top],))}
  return [{"source_id": sid, "bytes": size, "title": (rows.get(sid) or {}).get("title"),
           "user_id": str(rows[sid]["user_id"]) if sid in rows else None,
           "username": (rows.get(sid) or {}).get("username")} for sid, size in top]


async def _top_users(per_source: dict[str, int], per_render: dict[str, int]) -> list[dict]:
  totals: dict[str, dict] = {}

  def add(user_id: str, key: str, size: int) -> None:
    entry = totals.setdefault(user_id, {"user_id": user_id, "sources_bytes": 0, "renders_bytes": 0})
    entry[key] += size

  for table, sizes, key in (("orphee_clipper_sources", per_source, "sources_bytes"), ("orphee_montage_renders", per_render, "renders_bytes")):
    if not sizes:
      continue
    for row in await fetch_all(f"SELECT id, user_id FROM {table} WHERE id::text = ANY(%s)", (list(sizes),)):
      add(str(row["user_id"]), key, sizes[str(row["id"])])
  top = sorted(totals.values(), key=lambda e: e["sources_bytes"] + e["renders_bytes"], reverse=True)[:TOP_COUNT]
  if top:
    names = {str(r["id"]): r["username"] for r in await fetch_all(
      "SELECT id, username FROM orphee_users WHERE id::text = ANY(%s)", ([e["user_id"] for e in top],))}
    for entry in top:
      entry["username"] = names.get(entry["user_id"])
      entry["total_bytes"] = entry["sources_bytes"] + entry["renders_bytes"]
  return top


async def reservation_rows() -> list[dict]:
  return await fetch_all(
    "SELECT id, task_id, kind, bytes, created_at FROM orphee_storage_reservations WHERE released_at IS NULL ORDER BY created_at")


def delete_user_files_plan(source_ids: list[str], render_ids: list[str]) -> list[str]:
  return [paths.source_dir(i) for i in source_ids] + [paths.render_dir(i) for i in render_ids]


async def delete_user_files(user_id: str, reason: str = "utilisateur supprimé") -> int:
  """Supprime tous les fichiers (sources + rendus) d'un utilisateur avant que
  sa suppression ne cascade en base. Retourne les octets libérés."""
  sources = [str(r["id"]) for r in await fetch_all("SELECT id FROM orphee_clipper_sources WHERE user_id = %s", (user_id,))]
  renders = [str(r["id"]) for r in await fetch_all("SELECT id FROM orphee_montage_renders WHERE user_id = %s", (user_id,))]
  freed = 0
  for path in delete_user_files_plan(sources, renders):
    freed += fsops.delete_quietly(path, reason)
  return freed
