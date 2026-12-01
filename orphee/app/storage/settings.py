"""Storage policy: retention periods, disk thresholds, quotas and estimate coefficients. Each value
has an environment fallback (config.py) and an admin setting (keys `storage_*`)."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from .. import admin_settings, config, pg

GB = 1024 ** 3
MB = 1024 ** 2

# key -> (validation kind, fallback), also used by routers/admin_settings.py.
#   positive      number > 0
#   non_negative  number >= 0   (0 = disabled or unlimited where noted)
#   percent       number in ]0, 100]
SETTINGS: dict[str, tuple[str, Any]] = {
  "storage_source_files_ttl_hours":        ("positive",     config.STORAGE_SOURCE_FILES_TTL_HOURS),
  "storage_failed_intermediate_ttl_hours": ("positive",     config.STORAGE_FAILED_INTERMEDIATE_TTL_HOURS),
  "storage_render_ttl_days":               ("positive",     config.STORAGE_RENDER_TTL_DAYS),
  "storage_download_ttl_days":             ("positive",     config.STORAGE_DOWNLOAD_TTL_DAYS),
  "storage_render_expiry_notice_days":     ("non_negative", config.STORAGE_RENDER_EXPIRY_NOTICE_DAYS),
  "storage_media_url_ttl_hours":           ("positive",     config.MEDIA_URL_TTL_HOURS),
  "storage_orphan_grace_hours":            ("positive",     config.STORAGE_ORPHAN_GRACE_HOURS),
  "storage_safety_margin_gb":              ("non_negative", config.STORAGE_SAFETY_MARGIN_GB),
  "storage_purge_threshold_percent":       ("percent",      config.STORAGE_PURGE_THRESHOLD_PERCENT),
  "storage_block_threshold_percent":       ("percent",      config.STORAGE_BLOCK_THRESHOLD_PERCENT),
  "storage_user_quota_gb":                 ("non_negative", config.STORAGE_USER_QUOTA_GB),         # 0 = no quota
  "storage_eviction_min_age_hours":        ("non_negative", config.STORAGE_EVICTION_MIN_AGE_HOURS),
  "render_daily_limit":                    ("non_negative", config.RENDER_DAILY_LIMIT),            # 0 = unlimited
  "storage_max_pinned_videos":             ("non_negative", config.STORAGE_MAX_PINNED_VIDEOS),     # 0 = pinning disabled
  "storage_mb_per_min_render":             ("positive",     config.STORAGE_MB_PER_MIN_RENDER),
  "storage_mb_per_min_proxy_720p":         ("positive",     config.STORAGE_MB_PER_MIN_PROXY_720P),
  "storage_mb_per_min_lowres_360p":        ("positive",     config.STORAGE_MB_PER_MIN_LOWRES_360P),
  "storage_mb_per_min_audio":              ("positive",     config.STORAGE_MB_PER_MIN_AUDIO),
  "storage_mb_per_min_source_1080p":       ("positive",     config.STORAGE_MB_PER_MIN_SOURCE_1080P),
  "storage_working_factor":                ("positive",     config.STORAGE_WORKING_FACTOR),
}


# Written ONCE, the first time this code reads the policy (the moment downloads get their own
# duration): when that was, and the duration that applied to downloads until then. Not a setting:
# it is absent from SETTINGS, so no admin route lists or changes it.
ACTIVATION_KEY = "storage_download_retention_activation"


@dataclass(frozen=True)
class DownloadRetention:
  """How long a download's file is kept.

  `ttl_days` applies only to downloads finished from `since` on (when the rule arrived). Older
  ones keep the deadline they had, `finished + previous_ttl_days`: the renders' duration as it
  was then, so that changing a setting afterwards never moves them.
  Same rule in SQL: retention.download_expiry_sql."""
  ttl_days: float
  since: datetime
  previous_ttl_days: float

  def expires_at(self, finished: datetime) -> datetime:
    return finished + timedelta(days=self.previous_ttl_days if finished < self.since else self.ttl_days)


async def record_activation(previous_ttl_days: float) -> dict:
  """Stores the activation if nobody has yet (API and worker may race: the first one wins), and
  returns the stored one. The date is the database's clock, like `finished_at`."""
  await pg.fetch_one(
    "INSERT INTO orphee_admin_settings (setting_key, version, value) "
    "VALUES (%s, 1, jsonb_build_object('since', now(), 'previous_ttl_days', %s::float8)) "
    "ON CONFLICT (setting_key, version) DO NOTHING RETURNING id",
    (ACTIVATION_KEY, previous_ttl_days))
  row = await pg.fetch_one(
    "SELECT value FROM orphee_admin_settings WHERE setting_key = %s AND version = 1", (ACTIVATION_KEY,))
  return row["value"]


async def _download_retention(ttl_days: float, render_ttl_days: float) -> DownloadRetention:
  value: Optional[dict] = await admin_settings.get_effective(ACTIVATION_KEY, None)
  if value is None:
    value = await record_activation(render_ttl_days)
  return DownloadRetention(ttl_days, datetime.fromisoformat(value["since"]), float(value["previous_ttl_days"]))


@dataclass(frozen=True)
class Policy:
  source_files_ttl_hours: float
  failed_intermediate_ttl_hours: float
  render_ttl_days: float                  # clips and montages only
  downloads: DownloadRetention
  render_expiry_notice_days: float
  media_url_ttl_hours: float
  orphan_grace_hours: float
  safety_margin_bytes: int
  purge_threshold_percent: float
  block_threshold_percent: float
  user_quota_bytes: int          # 0 = no quota
  eviction_min_age_hours: float
  render_daily_limit: int        # 0 = unlimited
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
  """Values in force NOW (admin setting if set, else environment)."""
  v = {key: await _get(key) for key in SETTINGS}
  return Policy(
    source_files_ttl_hours=float(v["storage_source_files_ttl_hours"]),
    failed_intermediate_ttl_hours=float(v["storage_failed_intermediate_ttl_hours"]),
    render_ttl_days=float(v["storage_render_ttl_days"]),
    downloads=await _download_retention(float(v["storage_download_ttl_days"]), float(v["storage_render_ttl_days"])),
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
