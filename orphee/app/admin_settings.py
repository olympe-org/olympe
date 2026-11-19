"""Réglages admin versionnés + audit (brief phase B, tâche 4, 2026-11-18) —
infrastructure générique réutilisée par tous les réglages du brief (prompts,
prix, modèles, paramètres clipper, plafonds, kill switches, quotas par
défaut) : une table, un mécanisme, jamais une table dédiée par réglage.

Principe : un `setting_key` n'est JAMAIS écrasé ni supprimé — chaque
changement ajoute une nouvelle version (`set_value`) ; un rollback
(`rollback_to_version`) ajoute lui aussi une NOUVELLE version, qui recopie
la valeur d'une version antérieure. La valeur "courante" à un instant donné
est la version la plus récente dont `effective_from` est passé — ce qui
donne gratuitement la sémantique "prix en vigueur au moment de l'appel"
nécessaire pour les tarifs (en passant `as_of=<date de l'appel>`), et la
sémantique "valeur active" pour tout le reste (as_of=None -> maintenant).

Repli env var : get_effective(key, env_fallback) renvoie la valeur DB si un
admin a DÉJÀ réglé cette clé au moins une fois, sinon `env_fallback` (lu
depuis config.py par l'appelant) — comportement actuel inchangé tant que
personne n'a rien réglé en base (brief : "fallback env var quand rien n'est
réglé en DB")."""
import time
from datetime import datetime, timezone
from typing import Any, Optional

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .config import DATABASE_URL, SETTINGS_CACHE_TTL_SECONDS

# Cache court, PAR PROCESS (brief phase B, tâche 4) — un process (api ou
# worker) voit sa propre écriture immédiatement (invalidation au write), les
# AUTRES process convergent dans la fenêtre TTL plutôt que par un mécanisme
# de notification inter-process (hors scope, pas demandé par le brief).
# Seules les lectures "maintenant" (as_of=None) sont cachées — une lecture
# historique (prix en vigueur à une date passée) ne l'est jamais : rare,
# et sa valeur ne doit jamais venir d'un cache périmé par erreur.
_cache: dict[str, tuple[float, Any]] = {}


def _cache_get(key: str) -> tuple[bool, Any]:
  entry = _cache.get(key)
  if entry is None:
    return False, None
  expires_at, value = entry
  if time.monotonic() > expires_at:
    del _cache[key]
    return False, None
  return True, value


def _cache_set(key: str, value: Any) -> None:
  _cache[key] = (time.monotonic() + SETTINGS_CACHE_TTL_SECONDS, value)


def _cache_invalidate(key: str) -> None:
  _cache.pop(key, None)


async def get_current_row(setting_key: str, as_of: Optional[datetime] = None) -> Optional[dict]:
  """Version en vigueur à `as_of` (now() si omis) — None si ce réglage n'a
  jamais été réglé par un admin (l'appelant retombe alors sur son défaut
  env var, voir get_effective)."""
  use_cache = as_of is None
  if use_cache:
    hit, cached = _cache_get(setting_key)
    if hit:
      return cached

  as_of = as_of or datetime.now(timezone.utc)
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT * FROM orphee_admin_settings WHERE setting_key = %s AND effective_from <= %s "
        "ORDER BY effective_from DESC, version DESC LIMIT 1",
        (setting_key, as_of),
      )
      row = await cur.fetchone()
  result = dict(row) if row else None
  if use_cache:
    _cache_set(setting_key, result)
  return result


async def get_effective(setting_key: str, env_fallback: Any, as_of: Optional[datetime] = None) -> Any:
  """Valeur à utiliser MAINTENANT (ou à `as_of`) — DB si réglée au moins une
  fois, sinon `env_fallback` tel que lu depuis config.py par l'appelant
  (comportement actuel inchangé tant que personne n'a rien réglé, brief
  phase B, tâche 4)."""
  row = await get_current_row(setting_key, as_of)
  return row["value"] if row is not None else env_fallback


async def set_value(setting_key: str, value: Any, admin_user_id: str, effective_from: Optional[datetime] = None) -> int:
  """Nouvelle version — jamais un UPDATE sur une version existante (brief :
  "jamais supprimer, jamais écraser"). Journalise avant/après dans la MÊME
  transaction que l'insertion, pour que l'audit ne puisse jamais désynchroniser
  de la réalité des versions."""
  before = await get_current_row(setting_key)
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT coalesce(max(version), 0) AS v FROM orphee_admin_settings WHERE setting_key = %s", (setting_key,))
      next_version = (await cur.fetchone())["v"] + 1
      await cur.execute(
        "INSERT INTO orphee_admin_settings (setting_key, version, value, effective_from, created_by) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING version",
        (setting_key, next_version, Jsonb(value), effective_from or datetime.now(timezone.utc), admin_user_id),
      )
      await cur.execute(
        "INSERT INTO orphee_admin_settings_audit (setting_key, action, before_value, after_value, changed_by) "
        "VALUES (%s, 'set', %s, %s, %s)",
        (setting_key, Jsonb(before["value"]) if before else None, Jsonb(value), admin_user_id),
      )
    await conn.commit()
  _cache_invalidate(setting_key)
  return next_version


async def rollback_to_version(setting_key: str, target_version: int, admin_user_id: str) -> int:
  """Ajoute une NOUVELLE version qui recopie `target_version` — jamais une
  réactivation en place de l'ancienne ligne (brief : "rollback, jamais
  supprimer"). 404-like ValueError si la version visée n'existe pas."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT value FROM orphee_admin_settings WHERE setting_key = %s AND version = %s", (setting_key, target_version),
      )
      target = await cur.fetchone()
  if target is None:
    raise ValueError(f"Version {target_version} introuvable pour '{setting_key}'.")

  before = await get_current_row(setting_key)
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT coalesce(max(version), 0) AS v FROM orphee_admin_settings WHERE setting_key = %s", (setting_key,))
      next_version = (await cur.fetchone())["v"] + 1
      await cur.execute(
        "INSERT INTO orphee_admin_settings (setting_key, version, value, effective_from, created_by) "
        "VALUES (%s, %s, %s, now(), %s)",
        (setting_key, next_version, Jsonb(target["value"]), admin_user_id),
      )
      await cur.execute(
        "INSERT INTO orphee_admin_settings_audit (setting_key, action, before_value, after_value, changed_by) "
        "VALUES (%s, 'rollback', %s, %s, %s)",
        (setting_key, Jsonb(before["value"]) if before else None, Jsonb(target["value"]), admin_user_id),
      )
    await conn.commit()
  _cache_invalidate(setting_key)
  return next_version


async def list_versions(setting_key: str) -> list[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute(
        "SELECT version, value, effective_from, created_by, created_at FROM orphee_admin_settings "
        "WHERE setting_key = %s ORDER BY version DESC",
        (setting_key,),
      )
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def get_audit_log(setting_key: Optional[str] = None, limit: int = 100) -> list[dict]:
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      if setting_key:
        await cur.execute(
          "SELECT * FROM orphee_admin_settings_audit WHERE setting_key = %s ORDER BY changed_at DESC LIMIT %s",
          (setting_key, limit),
        )
      else:
        await cur.execute("SELECT * FROM orphee_admin_settings_audit ORDER BY changed_at DESC LIMIT %s", (limit,))
      rows = await cur.fetchall()
  return [dict(r) for r in rows]


async def write_audit(setting_key: str, after_value: Any, admin_user_id: str) -> None:
  """Écrit une entrée dans le journal d'audit pour une action admin qui n'est
  pas un changement de réglage (ex. purge de stockage : qui, quoi, combien
  d'espace libéré). Utilise action='set' — la contrainte du journal n'admet que
  set/rollback et les migrations sont additives ; la clé (`storage_purge:…`)
  et la valeur (JSON) disent de quoi il s'agit."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    await conn.execute(
      "INSERT INTO orphee_admin_settings_audit (setting_key, action, before_value, after_value, changed_by) "
      "VALUES (%s, 'set', NULL, %s, %s)",
      (setting_key, Jsonb(after_value), admin_user_id),
    )
    await conn.commit()
