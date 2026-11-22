"""Politique de stockage : durées de rétention, seuils disque, quotas,
coefficients d'estimation. Chaque valeur a un repli env var (config.py) et
peut être réglée par l'admin sans redéployer, via l'infrastructure de
réglages versionnés existante (admin_settings, clés `storage_*`)."""
from dataclasses import dataclass
from typing import Any

from .. import admin_settings, config

GB = 1024 ** 3
MB = 1024 ** 2

# clé -> (type de validation, valeur de repli) — consommé par
# routers/admin_settings.py pour exposer et valider ces réglages.
#   positive      nombre > 0
#   non_negative  nombre >= 0   (0 = désactivé / illimité quand précisé)
#   percent       nombre dans ]0, 100]
SETTINGS: dict[str, tuple[str, Any]] = {
  "storage_source_files_ttl_hours":        ("positive",     config.STORAGE_SOURCE_FILES_TTL_HOURS),
  "storage_failed_intermediate_ttl_hours": ("positive",     config.STORAGE_FAILED_INTERMEDIATE_TTL_HOURS),
  "storage_render_ttl_days":               ("positive",     config.STORAGE_RENDER_TTL_DAYS),
  "storage_render_expiry_notice_days":     ("non_negative", config.STORAGE_RENDER_EXPIRY_NOTICE_DAYS),
  "storage_media_url_ttl_hours":           ("positive",     config.MEDIA_URL_TTL_HOURS),
  "storage_orphan_grace_hours":            ("positive",     config.STORAGE_ORPHAN_GRACE_HOURS),
  "storage_safety_margin_gb":              ("non_negative", config.STORAGE_SAFETY_MARGIN_GB),
  "storage_purge_threshold_percent":       ("percent",      config.STORAGE_PURGE_THRESHOLD_PERCENT),
  "storage_block_threshold_percent":       ("percent",      config.STORAGE_BLOCK_THRESHOLD_PERCENT),
  "storage_user_quota_gb":                 ("non_negative", config.STORAGE_USER_QUOTA_GB),         # 0 = pas de quota
  "storage_eviction_min_age_hours":        ("non_negative", config.STORAGE_EVICTION_MIN_AGE_HOURS),
  "render_daily_limit":                    ("non_negative", config.RENDER_DAILY_LIMIT),            # 0 = illimité
  "storage_max_pinned_videos":             ("non_negative", config.STORAGE_MAX_PINNED_VIDEOS),     # 0 = pinning disabled
  "storage_mb_per_min_render":             ("positive",     config.STORAGE_MB_PER_MIN_RENDER),
  "storage_mb_per_min_proxy_720p":         ("positive",     config.STORAGE_MB_PER_MIN_PROXY_720P),
  "storage_mb_per_min_lowres_360p":        ("positive",     config.STORAGE_MB_PER_MIN_LOWRES_360P),
  "storage_mb_per_min_audio":              ("positive",     config.STORAGE_MB_PER_MIN_AUDIO),
  "storage_mb_per_min_source_1080p":       ("positive",     config.STORAGE_MB_PER_MIN_SOURCE_1080P),
  "storage_working_factor":                ("positive",     config.STORAGE_WORKING_FACTOR),
}


@dataclass(frozen=True)
class Policy:
  source_files_ttl_hours: float
  failed_intermediate_ttl_hours: float
  render_ttl_days: float
  render_expiry_notice_days: float
  media_url_ttl_hours: float
  orphan_grace_hours: float
  safety_margin_bytes: int
  purge_threshold_percent: float
  block_threshold_percent: float
  user_quota_bytes: int          # 0 = pas de quota
  eviction_min_age_hours: float
  render_daily_limit: int        # 0 = illimité
  max_pinned_videos: int         # 0 = pinning disabled
  mb_per_min_render: float
  mb_per_min_proxy_720p: float
  mb_per_min_lowres_360p: float
  mb_per_min_audio: float
  mb_per_min_source_1080p: float
  working_factor: float


async def _get(key: str) -> Any:
  return await admin_settings.get_effective(key, SETTINGS[key][1])


async def load_policy() -> Policy:
  """Valeurs effectives MAINTENANT (réglage admin si posé, sinon repli env)."""
  v = {key: await _get(key) for key in SETTINGS}
  return Policy(
    source_files_ttl_hours=float(v["storage_source_files_ttl_hours"]),
    failed_intermediate_ttl_hours=float(v["storage_failed_intermediate_ttl_hours"]),
    render_ttl_days=float(v["storage_render_ttl_days"]),
    render_expiry_notice_days=float(v["storage_render_expiry_notice_days"]),
    media_url_ttl_hours=float(v["storage_media_url_ttl_hours"]),
    orphan_grace_hours=float(v["storage_orphan_grace_hours"]),
    safety_margin_bytes=int(float(v["storage_safety_margin_gb"]) * GB),
    purge_threshold_percent=float(v["storage_purge_threshold_percent"]),
    block_threshold_percent=float(v["storage_block_threshold_percent"]),
    user_quota_bytes=int(float(v["storage_user_quota_gb"]) * GB),
    eviction_min_age_hours=float(v["storage_eviction_min_age_hours"]),
    render_daily_limit=int(v["render_daily_limit"]),
    max_pinned_videos=int(v["storage_max_pinned_videos"]),
    mb_per_min_render=float(v["storage_mb_per_min_render"]),
    mb_per_min_proxy_720p=float(v["storage_mb_per_min_proxy_720p"]),
    mb_per_min_lowres_360p=float(v["storage_mb_per_min_lowres_360p"]),
    mb_per_min_audio=float(v["storage_mb_per_min_audio"]),
    mb_per_min_source_1080p=float(v["storage_mb_per_min_source_1080p"]),
    working_factor=float(v["storage_working_factor"]),
  )
