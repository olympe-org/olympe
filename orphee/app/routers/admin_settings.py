"""API admin pour les réglages versionnés (brief phase B, tâche 4,
2026-11-18) — AUCUN front, consommé par l'admin via HTTP direct/scripts
seulement. Toutes les écritures passent par admin_settings.py (jamais de
SQL direct ici) pour garantir l'audit systématique."""
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import admin_settings, credit_costs
from ..config import (
  BUDGET_DAILY_CAP_USD, BUDGET_MONTHLY_CAP_USD, CLIPPER_CHUNK_CONCURRENCY, CLIPPER_CHUNK_OVERLAP_SECONDS,
  CLIPPER_CHUNK_SECONDS, GEMINI_INPUT_PRICE_PER_M_PROMO, GEMINI_MODEL, GEMINI_OUTPUT_PRICE_PER_M_PROMO,
  GEMINI_THINKING_LEVEL, GEMINI_TRANSLATE_INPUT_PRICE_PER_M, GEMINI_TRANSLATE_MODEL,
  GEMINI_TRANSLATE_OUTPUT_PRICE_PER_M, GEMINI_VERIFY_INPUT_PRICE_PER_M, GEMINI_VERIFY_MODEL, GEMINI_VERIFY_OUTPUT_PRICE_PER_M,
  WHISPER_PRICE_PER_MINUTE, YOUTUBE_SEARCH_CACHE_TTL_HOURS, YOUTUBE_SEARCH_USER_LIMIT_PER_HOUR,
)
from ..montage.limits import ADMIN_SETTING_FIELDS, SceneLimits, admin_setting_key
from ..storage.settings import SETTINGS as STORAGE_SETTINGS
from .admin import require_admin

_MONTAGE_DEFAULT_LIMITS = SceneLimits()

router = APIRouter()


def _positive_number(v: Any) -> None:
  if not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0:
    raise ValueError("doit être un nombre strictement positif.")


def _non_negative_number(v: Any) -> None:
  if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
    raise ValueError("doit être un nombre positif ou nul.")


def _percent(v: Any) -> None:
  if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 < v <= 100:
    raise ValueError("doit être un pourcentage entre 0 (exclu) et 100.")


def _non_empty_string(v: Any) -> None:
  if not isinstance(v, str) or not v.strip():
    raise ValueError("doit être une chaîne non vide.")


def _boolean(v: Any) -> None:
  if not isinstance(v, bool):
    raise ValueError("doit être un booléen (true/false).")


def _thinking_level(v: Any) -> None:
  if v not in ("LOW", "MEDIUM", "HIGH"):
    raise ValueError("doit être LOW, MEDIUM ou HIGH.")


# Un réglage = (validateur, repli env var tel que lu dans config.py au
# démarrage, actif) — tout réglage non listé ici est refusé (404), jamais
# de SQL arbitraire sur une clé inconnue (brief : "validation de la
# valeur"). `actif=False` : la clé existe (visible dans GET /admin/settings
# avec `"active": false`) mais n'a AUCUN effet sur le pipeline — le PUT est
# refusé explicitement (brief, suite tâche 4, 2026-11-18 : "les réglages
# non câblés ne doivent pas être modifiables tant qu'ils n'ont aucun
# effet", pour ne jamais laisser un admin croire à tort qu'un changement a
# été pris en compte).
_REGISTRY: dict[str, tuple[Any, Any, bool]] = {
  "gemini_model":                      (_non_empty_string, GEMINI_MODEL, True),
  "gemini_verify_model":                (_non_empty_string, GEMINI_VERIFY_MODEL, True),
  "gemini_translate_model":             (_non_empty_string, GEMINI_TRANSLATE_MODEL, True),
  "gemini_translate_input_price_per_m":  (_non_negative_number, GEMINI_TRANSLATE_INPUT_PRICE_PER_M, True),
  "gemini_translate_output_price_per_m": (_non_negative_number, GEMINI_TRANSLATE_OUTPUT_PRICE_PER_M, True),
  "clipper_chunk_seconds":              (_positive_number, CLIPPER_CHUNK_SECONDS, True),
  "clipper_chunk_overlap_seconds":      (_non_negative_number, CLIPPER_CHUNK_OVERLAP_SECONDS, True),
  "clipper_chunk_concurrency":          (_positive_number, CLIPPER_CHUNK_CONCURRENCY, True),
  "clipper_thinking_level":             (_thinking_level, GEMINI_THINKING_LEVEL, True),
  # Prix — câblés (suite tâche 4, 2026-11-18) : pricing.py lit le prix en
  # vigueur AU MOMENT DE L'APPEL via admin_settings.get_effective, avant son
  # repli sur la coupure promo/standard par date (GEMINI_PROMO_END_DATE).
  "gemini_input_price_per_m":           (_non_negative_number, GEMINI_INPUT_PRICE_PER_M_PROMO, True),
  "gemini_output_price_per_m":          (_non_negative_number, GEMINI_OUTPUT_PRICE_PER_M_PROMO, True),
  "whisper_price_per_minute":           (_non_negative_number, WHISPER_PRICE_PER_MINUTE, True),
  "gemini_verify_input_price_per_m":    (_non_negative_number, GEMINI_VERIFY_INPUT_PRICE_PER_M, True),
  "gemini_verify_output_price_per_m":   (_non_negative_number, GEMINI_VERIFY_OUTPUT_PRICE_PER_M, True),
  "budget_daily_cap_usd":               (_non_negative_number, BUDGET_DAILY_CAP_USD, True),
  "budget_monthly_cap_usd":             (_non_negative_number, BUDGET_MONTHLY_CAP_USD, True),
  "kill_switch_analyses":               (_boolean, False, True),
  # Aucun point de consommation tant que les tâches 6 (téléchargement sur la
  # file) et 7 (rendu) n'existent pas — voir le rapport autonome. Prêtes à
  # être activées dès que ces tâches câbleront un garde-fou de lancement.
  "kill_switch_downloads":              (_boolean, False, False),
  # Câblé (montage) : refuse les nouveaux rendus et met en pause ceux en file.
  "kill_switch_renders":                (_boolean, False, True),
  # Limites des scènes de montage (montage/limits.py) — repli sur MONTAGE_*.
  **{
    admin_setting_key(field): (_positive_number, getattr(_MONTAGE_DEFAULT_LIMITS, field), True)
    for field in ADMIN_SETTING_FIELDS
  },
  # YouTube search (youtube_search.py): cache lifetime, and real searches per hour and user.
  "youtube_search_cache_ttl_hours":     (_positive_number, YOUTUBE_SEARCH_CACHE_TTL_HOURS, True),
  "youtube_search_user_limit_per_hour": (_non_negative_number, YOUTUBE_SEARCH_USER_LIMIT_PER_HOUR, True),
  # Credit costs (credit_costs.py), read by `GET /clipper/costs`. NOT wired: consumption does not read them
  # (1 credit per successful analysis, everything else free) and the grid is not decided yet, so they are
  # read-only while they have no effect, to never show a cost that would not be debited.
  **{credit_costs.setting_key(action): (_non_negative_number, default, False) for action, default in credit_costs.defaults().items()},
  "clipper_default_monthly_quota":      (_non_negative_number, 0, True),
  # Stockage : rétention, seuils disque, quotas, coefficients d'estimation
  # (storage/settings.py, orphee/docs/storage.md).
  **{
    key: ({"positive": _positive_number, "non_negative": _non_negative_number, "percent": _percent}[kind], default, True)
    for key, (kind, default) in STORAGE_SETTINGS.items()
  },
  # Pas encore consommé par le pipeline (voir rapport final) — le texte du
  # prompt de détection reste pour l'instant géré au niveau code
  # (PROMPT_VERSION, services/prompts/clipper_moments.py) ; exposé ici pour
  # que l'infrastructure soit prête le jour où ce refactor sera fait.
  "clipper_prompt_detection":           (_non_empty_string, None, False),
}


class SetValueRequest(BaseModel):
  value: Any
  effective_from: Optional[datetime] = None


class RollbackRequest(BaseModel):
  version: int


def _registry_entry(key: str) -> tuple[Any, Any, bool]:
  entry = _REGISTRY.get(key)
  if entry is None:
    raise HTTPException(status_code=404, detail=f"Réglage inconnu : '{key}'.")
  return entry


@router.get("/settings")
async def list_settings(_: dict = Depends(require_admin)):
  """Vue d'ensemble : valeur effective (DB si réglée, sinon repli env var),
  si un admin l'a déjà réglée au moins une fois, et `active` — False pour
  un réglage qui existe mais n'a encore AUCUN effet sur le pipeline (brief,
  suite tâche 4, 2026-11-18)."""
  out = []
  for key, (_validator, fallback, active) in _REGISTRY.items():
    row = await admin_settings.get_current_row(key)
    out.append({
      "key": key,
      "effective_value": row["value"] if row is not None else fallback,
      "overridden_by_admin": row is not None,
      "env_fallback": fallback,
      "active": active,
    })
  return out


@router.get("/settings/audit")
async def get_settings_audit(key: Optional[str] = None, limit: int = 100, _: dict = Depends(require_admin)):
  if key is not None and key not in _REGISTRY:
    raise HTTPException(status_code=404, detail=f"Réglage inconnu : '{key}'.")
  entries = await admin_settings.get_audit_log(key, limit)
  return [
    {
      "setting_key":  e["setting_key"],
      "action":       e["action"],
      "before_value": e["before_value"],
      "after_value":  e["after_value"],
      "changed_by":   str(e["changed_by"]),
      "changed_at":   e["changed_at"],
    }
    for e in entries
  ]


@router.get("/settings/{key}")
async def get_setting(key: str, _: dict = Depends(require_admin)):
  _validator, fallback, active = _registry_entry(key)
  row = await admin_settings.get_current_row(key)
  return {
    "key": key,
    "effective_value": row["value"] if row is not None else fallback,
    "overridden_by_admin": row is not None,
    "env_fallback": fallback,
    "current_version": row["version"] if row is not None else None,
    "active": active,
  }


@router.get("/settings/{key}/history")
async def get_setting_history(key: str, _: dict = Depends(require_admin)):
  _registry_entry(key)  # 404 si clé inconnue
  versions = await admin_settings.list_versions(key)
  return [
    {
      "version": v["version"], "value": v["value"], "effective_from": v["effective_from"],
      "created_by": str(v["created_by"]) if v["created_by"] else None, "created_at": v["created_at"],
    }
    for v in versions
  ]


def _reject_if_inactive(key: str, active: bool) -> None:
  if not active:
    raise HTTPException(
      status_code=409,
      detail=(
        f"'{key}' n'est pas encore câblé dans le pipeline — le régler n'aurait "
        "aucun effet. Ce réglage est désactivé jusqu'à son câblage (voir "
        "GET /admin/settings, champ \"active\")."
      ),
    )


@router.put("/settings/{key}")
async def set_setting(key: str, body: SetValueRequest, admin: dict = Depends(require_admin)):
  validator, _fallback, active = _registry_entry(key)
  _reject_if_inactive(key, active)
  try:
    validator(body.value)
  except ValueError as e:
    raise HTTPException(status_code=400, detail=f"Valeur invalide pour '{key}' : {e}")

  new_version = await admin_settings.set_value(key, body.value, str(admin["id"]), body.effective_from)
  return {"key": key, "version": new_version, "value": body.value}


@router.post("/settings/{key}/rollback")
async def rollback_setting(key: str, body: RollbackRequest, admin: dict = Depends(require_admin)):
  _validator, _fallback, active = _registry_entry(key)  # 404 si clé inconnue
  _reject_if_inactive(key, active)
  try:
    new_version = await admin_settings.rollback_to_version(key, body.version, str(admin["id"]))
  except ValueError as e:
    raise HTTPException(status_code=404, detail=str(e))
  return {"key": key, "version": new_version}
