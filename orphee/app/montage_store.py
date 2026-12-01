"""Montage persistence (migration 77): versioned scenes, batches, renders, personal presets and
remembered crops. Nothing is deleted: versions and rows are added, only a render's state changes."""
import uuid
from typing import Optional

from psycopg import sql
from psycopg.types.json import Jsonb

from .pg import fetch_all, fetch_one

# Statuses of a render.
QUEUED, PREPARING, RENDERING, DONE, FAILED, CANCELLED = "queued", "preparing", "rendering", "done", "failed", "cancelled"
TERMINAL_STATUSES = (DONE, FAILED, CANCELLED)

_JSON_COLUMNS = {"warnings", "credits"}
_UPDATABLE_COLUMNS = {
  "status", "progress", "message", "error", "error_code", "error_action", "warnings", "output_path",
  "thumbnail_path", "width", "height", "duration_seconds", "file_size_bytes", "language", "title",
  "description", "hashtags", "credits", "finished_at",
}


# ── Scenes ───────────────────────────────────────────────────────────────────

async def create_scene(user_id: str, scene: dict, lineage_id: Optional[str] = None) -> dict:
  """New version: 1 for a new lineage, else max + 1."""
  lineage = lineage_id or str(uuid.uuid4())
  return await fetch_one(
    """
    INSERT INTO orphee_montage_scenes (user_id, lineage_id, version, scene)
    SELECT %s, %s, coalesce(max(version), 0) + 1, %s FROM orphee_montage_scenes WHERE lineage_id = %s
    RETURNING *
    """,
    (user_id, lineage, Jsonb(scene), lineage),
  )


async def get_scene(scene_id: str) -> Optional[dict]:
  return await fetch_one("SELECT * FROM orphee_montage_scenes WHERE id = %s", (scene_id,))


async def list_scene_versions(lineage_id: str) -> list[dict]:
  return await fetch_all(
    "SELECT id, version, created_at FROM orphee_montage_scenes WHERE lineage_id = %s ORDER BY version", (lineage_id,),
  )


# ── Batches ───────────────────────────────────────────────────────────────

async def create_batch(user_id: str, source_id: Optional[str], title: Optional[str], project_id: Optional[str] = None) -> dict:
  return await fetch_one(
    "INSERT INTO orphee_montage_batches (user_id, source_id, title, project_id) VALUES (%s, %s, %s, %s) RETURNING *",
    (user_id, source_id, title, project_id),
  )


async def get_batch(batch_id: str) -> Optional[dict]:
  return await fetch_one("SELECT * FROM orphee_montage_batches WHERE id = %s", (batch_id,))


async def claim_batch_email(batch_id: str) -> bool:
  """True only once per batch (the first caller wins)."""
  row = await fetch_one(
    "UPDATE orphee_montage_batches SET email_sent_at = now() WHERE id = %s AND email_sent_at IS NULL RETURNING id",
    (batch_id,),
  )
  return row is not None


# ── Renders ───────────────────────────────────────────────────────────────

async def create_render(
  user_id: str, batch_id: str, scene_id: str, moment_id: Optional[str], language: Optional[str],
  previous_render_id: Optional[str] = None, project_id: Optional[str] = None,
) -> dict:
  return await fetch_one(
    """
    INSERT INTO orphee_montage_renders (user_id, batch_id, scene_id, moment_id, language, previous_render_id, project_id, message)
    VALUES (%s, %s, %s, %s, %s, %s, %s, 'En file d''attente.') RETURNING *
    """,
    (user_id, batch_id, scene_id, moment_id, language, previous_render_id, project_id),
  )


async def get_render(render_id: str) -> Optional[dict]:
  return await fetch_one("SELECT * FROM orphee_montage_renders WHERE id = %s", (render_id,))


async def list_batch_renders(batch_id: str) -> list[dict]:
  return await fetch_all("SELECT * FROM orphee_montage_renders WHERE batch_id = %s ORDER BY created_at", (batch_id,))


async def update_render(render_id: str, **fields) -> None:
  unknown = set(fields) - _UPDATABLE_COLUMNS
  if unknown:
    raise ValueError(f"Colonnes non modifiables : {sorted(unknown)}")
  assignments = sql.SQL(", ").join(
    sql.SQL("{} = %s").format(sql.Identifier(column)) for column in fields
  )
  values = [Jsonb(v) if column in _JSON_COLUMNS else v for column, v in fields.items()]
  await fetch_one(
    sql.SQL("UPDATE orphee_montage_renders SET {} WHERE id = %s RETURNING id").format(assignments),
    (*values, render_id),
  )


async def list_failed_renders(user_id: str, limit: int, offset: int) -> tuple[list[dict], int]:
  """(page, total) of one account's failed renders, latest first, each with the latest render
  started from it (`relaunched_*`)."""
  rows = await fetch_all(
    """
    SELECT r.id, coalesce(r.title, b.title) AS title, r.created_at, r.finished_at, r.error, r.error_code,
           n.id AS relaunched_id, n.status AS relaunched_status
    FROM orphee_montage_renders r
    JOIN orphee_montage_batches b ON b.id = r.batch_id
    LEFT JOIN LATERAL (
      SELECT id, status FROM orphee_montage_renders c WHERE c.previous_render_id = r.id
      ORDER BY c.created_at DESC LIMIT 1) n ON true
    WHERE r.user_id = %s AND r.status = 'failed'
    ORDER BY r.created_at DESC, r.id LIMIT %s OFFSET %s
    """,
    (user_id, limit, offset),
  )
  total = await fetch_one(
    "SELECT count(*)::int AS n FROM orphee_montage_renders WHERE user_id = %s AND status = 'failed'", (user_id,))
  return rows, total["n"]


# ── Personal presets ──────────────────────────────────────────────────────

async def create_user_preset(user_id: str, name: str, description: Optional[str], template: dict) -> dict:
  return await fetch_one(
    "INSERT INTO orphee_montage_user_presets (user_id, name, description, template) VALUES (%s, %s, %s, %s) RETURNING *",
    (user_id, name, description, Jsonb(template)),
  )


async def list_user_presets(user_id: str) -> list[dict]:
  return await fetch_all(
    "SELECT * FROM orphee_montage_user_presets WHERE user_id = %s ORDER BY created_at DESC", (user_id,),
  )


async def get_user_preset(preset_id: str) -> Optional[dict]:
  return await fetch_one("SELECT * FROM orphee_montage_user_presets WHERE id = %s", (preset_id,))


# ── Crops remembered per channel ────────────────────────────────────────────

async def add_channel_crops(user_id: str, platform: str, channel_id: str, slots: list[dict]) -> None:
  """slots: [{"slot_index", "shape", "crop"}], append only."""
  for slot in slots:
    await fetch_one(
      "INSERT INTO orphee_montage_channel_crops (user_id, platform, channel_id, slot_index, shape, crop) "
      "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
      (user_id, platform, channel_id, slot["slot_index"], slot["shape"], Jsonb(slot["crop"])),
    )


async def latest_channel_crops(user_id: str, platform: str, channel_id: str) -> list[dict]:
  return await fetch_all(
    """
    SELECT DISTINCT ON (slot_index) slot_index, shape, crop, created_at FROM orphee_montage_channel_crops
    WHERE user_id = %s AND platform = %s AND channel_id = %s
    ORDER BY slot_index, created_at DESC
    """,
    (user_id, platform, channel_id),
  )
