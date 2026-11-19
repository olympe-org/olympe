"""Persistance du montage (migration 77) : scènes versionnées, lots,
rendus, presets personnels, recadrages mémorisés. Aucune suppression :
on ajoute des versions/lignes, on ne met à jour que l'état d'un rendu."""
import uuid
from typing import Optional

from psycopg import sql
from psycopg.types.json import Jsonb

from .pg import fetch_all, fetch_one

# Statuts d'un rendu.
QUEUED, PREPARING, RENDERING, DONE, FAILED, CANCELLED = "queued", "preparing", "rendering", "done", "failed", "cancelled"
TERMINAL_STATUSES = (DONE, FAILED, CANCELLED)

_JSON_COLUMNS = {"warnings", "credits"}
_UPDATABLE_COLUMNS = {
  "status", "progress", "message", "error", "error_code", "error_action", "warnings", "output_path",
  "thumbnail_path", "width", "height", "duration_seconds", "file_size_bytes", "language", "title",
  "description", "hashtags", "credits", "finished_at",
}


# ── Scènes ───────────────────────────────────────────────────────────────────

async def create_scene(user_id: str, scene: dict, lineage_id: Optional[str] = None) -> dict:
  """Nouvelle version (1 pour une nouvelle lignée, max+1 sinon)."""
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


# ── Lots ─────────────────────────────────────────────────────────────────────

async def create_batch(user_id: str, source_id: Optional[str], title: Optional[str]) -> dict:
  return await fetch_one(
    "INSERT INTO orphee_montage_batches (user_id, source_id, title) VALUES (%s, %s, %s) RETURNING *",
    (user_id, source_id, title),
  )


async def get_batch(batch_id: str) -> Optional[dict]:
  return await fetch_one("SELECT * FROM orphee_montage_batches WHERE id = %s", (batch_id,))


async def claim_batch_email(batch_id: str) -> bool:
  """True une seule fois par lot (le premier appelant gagne)."""
  row = await fetch_one(
    "UPDATE orphee_montage_batches SET email_sent_at = now() WHERE id = %s AND email_sent_at IS NULL RETURNING id",
    (batch_id,),
  )
  return row is not None


# ── Rendus ───────────────────────────────────────────────────────────────────

async def create_render(
  user_id: str, batch_id: str, scene_id: str, moment_id: Optional[str], language: Optional[str],
  previous_render_id: Optional[str] = None,
) -> dict:
  return await fetch_one(
    """
    INSERT INTO orphee_montage_renders (user_id, batch_id, scene_id, moment_id, language, previous_render_id, message)
    VALUES (%s, %s, %s, %s, %s, %s, 'En file d''attente.') RETURNING *
    """,
    (user_id, batch_id, scene_id, moment_id, language, previous_render_id),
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


async def list_videos(user_id: Optional[str], limit: int, offset: int) -> list[dict]:
  """Rendus prêts, du plus récent au plus ancien (user_id None = tous, admin)."""
  return await fetch_all(
    """
    SELECT r.*,
      (SELECT n.id FROM orphee_montage_renders n WHERE n.previous_render_id = r.id ORDER BY n.created_at DESC LIMIT 1)
        AS regenerated_render_id
    FROM orphee_montage_renders r
    WHERE r.status = 'done' AND (%(user)s::uuid IS NULL OR r.user_id = %(user)s::uuid)
    ORDER BY r.finished_at DESC NULLS LAST LIMIT %(limit)s OFFSET %(offset)s
    """,
    {"user": user_id, "limit": limit, "offset": offset},
  )


async def count_videos(user_id: Optional[str]) -> int:
  row = await fetch_one(
    "SELECT count(*) AS n FROM orphee_montage_renders WHERE status = 'done' AND (%(user)s::uuid IS NULL OR user_id = %(user)s::uuid)",
    {"user": user_id},
  )
  return int(row["n"])


# ── Presets personnels ──────────────────────────────────────────────────────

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


# ── Recadrages mémorisés par chaîne ─────────────────────────────────────────

async def add_channel_crops(user_id: str, platform: str, channel_id: str, slots: list[dict]) -> None:
  """slots : [{"slot_index", "shape", "crop"}] — ajout seul (historique)."""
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
