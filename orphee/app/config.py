import os

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
  raise RuntimeError("DATABASE_URL is not set. Provide it via docker-compose/.env")

# Root of the storage volume. Only app/storage/ builds paths under it (docs/storage.md).
# STORAGE_ROOT keeps the per-user download folders; sources, renders and temporary files live under STORAGE_BASE.
STORAGE_BASE = os.getenv("STORAGE_BASE", "/storage")
STORAGE_ROOT = os.getenv("STORAGE_ROOT", os.path.join(STORAGE_BASE, "jobs"))

JWT_SECRET = os.getenv("JWT_SECRET")
if not JWT_SECRET:
  raise RuntimeError("JWT_SECRET is not set. Provide it via docker-compose/.env")

JWT_EXPIRE_HOURS = int(os.getenv("JWT_EXPIRE_HOURS", "72"))

# `fake`: paid providers are never called (app/llm_mode.py). Any value other than real/fake stops the
# startup, so that a typo never falls back to real calls.
LLM_MODE = (os.getenv("LLM_MODE") or "real").strip().lower()
if LLM_MODE not in ("real", "fake"):
  raise RuntimeError(f"LLM_MODE invalide : '{LLM_MODE}' (attendu : real ou fake).")


def _paid_key(name: str) -> str:
  """Key of a paid service, always empty in fake mode."""
  return "" if LLM_MODE == "fake" else os.getenv(name, "")


RESEND_API_KEY = _paid_key("RESEND_API_KEY")
# Sender: "Name <address>" shows the name. notifications@ is not a mailbox: replies go to RESEND_REPLY_TO.
# `or`: an empty value (as in .env.example) falls back to the default instead of sending nothing.
RESEND_FROM    = os.getenv("RESEND_FROM") or "Vexia <notifications@vexia.studio>"
RESEND_REPLY_TO = os.getenv("RESEND_REPLY_TO") or "contact@vexia.studio"
# Base URL of the FRONT: deep links in emails and notifications, and the share link `{APP_URL}/v/{token}`.
APP_URL        = os.getenv("APP_URL", "https://vexia.studio")
API_URL        = os.getenv("API_URL", "https://orphee.olympe.center")

# ── AI clipper ──────────────────────────────────────────────────────────────
# Keys are optional: the service starts without them and each feature fails explicitly when called.
OPENAI_API_KEY = _paid_key("OPENAI_API_KEY")
GEMINI_API_KEY = _paid_key("GEMINI_API_KEY")

# Only used through services/transcribe.py, so it can be replaced here. whisper-1 provides the
# word timestamps the pipeline needs.
TRANSCRIBE_MODEL = os.getenv("TRANSCRIBE_MODEL", "whisper-1")

# No default on purpose: set it to a model name checked against ai.google.dev/gemini-api/docs/models.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "")

# Off by default: check the SDK parameter against the google-genai documentation before enabling it.
GEMINI_AGENTIC_MODE = os.getenv("GEMINI_AGENTIC_MODE", "false").lower() == "true"

# Light model for the verify step, which checks each moment against its own segments to catch a text
# attached to the wrong timecode. No default on purpose, like GEMINI_MODEL.
GEMINI_VERIFY_MODEL = os.getenv("GEMINI_VERIFY_MODEL", "")

# Language of the DISPLAY texts (history, interface, e-mails). The PUBLICATION language (subtitles,
# audio track) is resolved per analysis from audio_language. One global value for now.
SITE_LANGUAGE = os.getenv("SITE_LANGUAGE", "fr")

# Longest range analysed in one request, in seconds.
CLIPPER_MAX_ANALYSIS_SECONDS = int(os.getenv("CLIPPER_MAX_ANALYSIS_SECONDS", "3600"))

# "single": one Gemini call for the whole video. "chunked": one call per slice, in parallel.
# "single" is kept for comparison.
CLIPPER_ANALYSIS_MODE = os.getenv("CLIPPER_ANALYSIS_MODE", "chunked")

# Slice length and overlap between neighbours. The overlap equals the longest "solo"
# (SOLO_COMPILATION_MAX_SECONDS), so every moment is fully visible in at least one slice.
CLIPPER_CHUNK_SECONDS = float(os.getenv("CLIPPER_CHUNK_SECONDS", "600"))
CLIPPER_CHUNK_OVERLAP_SECONDS = float(os.getenv("CLIPPER_CHUNK_OVERLAP_SECONDS", "180"))

# Parallel Gemini calls in chunked mode: bounds the API rate and the local ffmpeg load.
CLIPPER_CHUNK_CONCURRENCY = int(os.getenv("CLIPPER_CHUNK_CONCURRENCY", "3"))

# Default of `transcribe` for a new source.
CLIPPER_TRANSCRIBE_DEFAULT = os.getenv("CLIPPER_TRANSCRIBE_DEFAULT", "true").lower() == "true"

# ffmpeg threads for the 720p proxy, which runs alongside Gemini and Whisper and must not starve
# the container. 0 or empty: let ffmpeg decide.
CLIPPER_PROXY_FFMPEG_THREADS = int(os.getenv("CLIPPER_PROXY_FFMPEG_THREADS", "2"))

# File retention: see the "Storage" section at the end of this file.

# Platforms downloaded through the residential proxy (Raspberry Pi). Twitch does not block the server.
YTDLP_PROXY_PLATFORMS = {
  p.strip() for p in os.getenv("YTDLP_PROXY_PLATFORMS", "youtube,instagram,tiktok").split(",") if p.strip()
}

# Estimated cost of an analysis, shown to admins. Output tokens cost far more than input tokens, so
# both are priced separately. Check the rates at ai.google.dev/gemini-api/docs/pricing.
GEMINI_INPUT_PRICE_PER_M_PROMO     = float(os.getenv("GEMINI_INPUT_PRICE_PER_M_PROMO", "0.75"))
GEMINI_OUTPUT_PRICE_PER_M_PROMO    = float(os.getenv("GEMINI_OUTPUT_PRICE_PER_M_PROMO", "3.75"))
GEMINI_INPUT_PRICE_PER_M_STANDARD  = float(os.getenv("GEMINI_INPUT_PRICE_PER_M_STANDARD", "1.50"))
GEMINI_OUTPUT_PRICE_PER_M_STANDARD = float(os.getenv("GEMINI_OUTPUT_PRICE_PER_M_STANDARD", "7.50"))
GEMINI_PROMO_END_DATE              = os.getenv("GEMINI_PROMO_END_DATE", "2026-12-31")

WHISPER_PRICE_PER_MINUTE = float(os.getenv("WHISPER_PRICE_PER_MINUTE", "0.006"))

# Rates of the verify step, which uses its own (usually cheaper) model and is reported apart from
# cost_estimate. 0 until configured: a guessed rate would silently distort the displayed cost.
GEMINI_VERIFY_INPUT_PRICE_PER_M  = float(os.getenv("GEMINI_VERIFY_INPUT_PRICE_PER_M", "0"))
GEMINI_VERIFY_OUTPUT_PRICE_PER_M = float(os.getenv("GEMINI_VERIFY_OUTPUT_PRICE_PER_M", "0"))

# Gemini thinking level, set explicitly so that a change of the provider's default changes nothing here.
# Gemini 3+ takes thinking_level (LOW, MEDIUM or HIGH; MINIMAL is rejected). thinking_budget is only
# for Gemini 2.5 and older: sending both is an API error. scripts/clipper_test.py can override it.
GEMINI_THINKING_BUDGET = int(os.getenv("GEMINI_THINKING_BUDGET")) if os.getenv("GEMINI_THINKING_BUDGET") else None
GEMINI_THINKING_LEVEL  = os.getenv("GEMINI_THINKING_LEVEL", "MEDIUM") or None

# Without transcription (transcribe=false) there are no word timings: each boundary snaps to the
# nearest silence found within this window, or keeps Gemini's value.
SILENCE_SEARCH_WINDOW_SECONDS = float(os.getenv("SILENCE_SEARCH_WINDOW_SECONDS", "1.5"))
SILENCE_NOISE_DB              = os.getenv("SILENCE_NOISE_DB", "-30dB")
SILENCE_MIN_DURATION_SECONDS  = float(os.getenv("SILENCE_MIN_DURATION_SECONDS", "0.1"))

# ── Task queue (app/task_queue/) ────────────────────────────────────────────
# Queues served by a worker. A list, so that they can be split over several services by
# configuration only.
WORKER_QUEUES = [q.strip() for q in os.getenv("WORKER_QUEUES", "clipper,video").split(",") if q.strip()]
WORKER_CONCURRENCY = int(os.getenv("WORKER_CONCURRENCY", "2"))

# The lease is much longer than the heartbeat interval: a live worker keeps its task through a few
# missed beats (for instance a short database outage).
WORKER_LEASE_SECONDS = int(os.getenv("WORKER_LEASE_SECONDS", "120"))
WORKER_HEARTBEAT_SECONDS = int(os.getenv("WORKER_HEARTBEAT_SECONDS", "10"))

# Hard limit of leased or running tasks per user, all queues together. Beyond it the user's tasks
# stay queued, so that one burst never blocks other users.
WORKER_MAX_CONCURRENT_TASKS_PER_USER = int(os.getenv("WORKER_MAX_CONCURRENT_TASKS_PER_USER", "2"))

# Retries after a transient failure use exponential backoff with jitter (RETRY_BACKOFF_* below).

# How often the reaper recovers tasks whose lease expired without a heartbeat (dead or frozen worker).
WORKER_REAPER_INTERVAL_SECONDS = int(os.getenv("WORKER_REAPER_INTERVAL_SECONDS", "30"))

# Time left to running tasks after SIGTERM before they are cancelled. Must stay below the Docker
# `stop_grace_period`, or SIGKILL arrives first.
WORKER_SHUTDOWN_GRACE_SECONDS = int(os.getenv("WORKER_SHUTDOWN_GRACE_SECONDS", "150"))

# `docker logs` is lost when a container is recreated, so app/log_setup.py also writes to the shared
# storage volume. They hold visitors' IP addresses (uvicorn access lines): the file is closed every day and
# the backups older than APP_LOG_RETENTION_DAYS (about 30 days) are deleted. Size is also bounded.
APP_LOG_DIR          = os.getenv("APP_LOG_DIR", os.path.join(STORAGE_BASE, "logs"))
APP_LOG_MAX_BYTES     = int(os.getenv("APP_LOG_MAX_BYTES", str(10 * 1024 * 1024)))  # 10 MiB per file
APP_LOG_BACKUP_COUNT = int(os.getenv("APP_LOG_BACKUP_COUNT", "40"))  # at most 40 backups (>= 30 days of daily files)
APP_LOG_RETENTION_DAYS = int(os.getenv("APP_LOG_RETENTION_DAYS", "30"))  # 0 = no age limit

# A hung Gemini or Whisper call cannot be interrupted (asyncio.to_thread cannot kill a thread), so
# an explicit timeout is the only safety net. Kept well above a normal slice call (about a minute).
GEMINI_CALL_TIMEOUT_SECONDS  = int(os.getenv("GEMINI_CALL_TIMEOUT_SECONDS", "600"))
WHISPER_CALL_TIMEOUT_SECONDS = int(os.getenv("WHISPER_CALL_TIMEOUT_SECONDS", "600"))

# Live stream (SSE) refresh. With LISTEN/NOTIFY working this only covers a missed notification and
# keeps a queued task visible; the slower fallback spares the database when LISTEN is down.
SSE_SAFETY_TIMEOUT_SECONDS      = float(os.getenv("SSE_SAFETY_TIMEOUT_SECONDS", "2.0"))
SSE_DISCONNECTED_POLL_SECONDS   = float(os.getenv("SSE_DISCONNECTED_POLL_SECONDS", "3.0"))

# ── Task queue: shared resources, retries and circuit breaker ───────────────
#
# Server-wide slots limiting the real concurrency on a shared resource, across all workers
# (orphee_task_resource_slots). "pi_download": there is a single residential Raspberry Pi.
RESOURCE_SLOTS_PI_DOWNLOAD   = int(os.getenv("RESOURCE_SLOTS_PI_DOWNLOAD", "1"))
RESOURCE_SLOTS_GEMINI        = int(os.getenv("RESOURCE_SLOTS_GEMINI", "3"))
RESOURCE_SLOTS_FFMPEG_CPU    = int(os.getenv("RESOURCE_SLOTS_FFMPEG_CPU", "2"))
RESOURCE_SLOTS_TRANSCRIPTION = int(os.getenv("RESOURCE_SLOTS_TRANSCRIPTION", "2"))

# "analysis": how many clipper analyses run at once. The slot is held for the whole task; without
# one, the task goes back to the queue and no attempt is consumed (clipper_task_handler.py).
RESOURCE_SLOTS_ANALYSIS = int(os.getenv("RESOURCE_SLOTS_ANALYSIS", "3"))

# "download": the same for plain downloads.
RESOURCE_SLOTS_DOWNLOAD = int(os.getenv("RESOURCE_SLOTS_DOWNLOAD", "3"))

# Delay before trying again when no slot is free. This is not a failure and consumes no attempt.
RESOURCE_CONTENTION_RETRY_SECONDS = float(os.getenv("RESOURCE_CONTENTION_RETRY_SECONDS", "5.0"))

# Backoff is base * 2^(n-1), capped, plus a random jitter so that tasks which failed together do
# not all retry together.
RETRY_BACKOFF_BASE_SECONDS = float(os.getenv("RETRY_BACKOFF_BASE_SECONDS", "10.0"))
RETRY_BACKOFF_MAX_SECONDS  = float(os.getenv("RETRY_BACKOFF_MAX_SECONDS", "300.0"))
RETRY_BACKOFF_JITTER_RATIO = float(os.getenv("RETRY_BACKOFF_JITTER_RATIO", "0.2"))

# Circuit breaker of the residential proxy: after N consecutive proxy errors (403, 429, refused
# connection, SOCKS timeout) no proxy task is tried for a while, then a single probe is let through.
PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD = int(os.getenv("PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD", "5"))
PI_CIRCUIT_BREAKER_OPEN_SECONDS      = float(os.getenv("PI_CIRCUIT_BREAKER_OPEN_SECONDS", "600"))
# At most one admin alert per opening: no new alert within this window of the previous one.
PI_CIRCUIT_BREAKER_ALERT_DEDUP_SECONDS = float(os.getenv("PI_CIRCUIT_BREAKER_ALERT_DEDUP_SECONDS", "1800"))

# ── Money ───────────────────────────────────────────────────────────────────
# A cap of 0 is disabled: nothing is blocked until an admin sets a real limit in dollars.
BUDGET_DAILY_CAP_USD   = float(os.getenv("BUDGET_DAILY_CAP_USD", "0"))
BUDGET_MONTHLY_CAP_USD = float(os.getenv("BUDGET_MONTHLY_CAP_USD", "0"))
# Share of a cap from which the admins are warned, once per period.
BUDGET_WARNING_RATIO = float(os.getenv("BUDGET_WARNING_RATIO", "0.8"))

# Versioned admin settings are cached per process and invalidated on write in the writing process;
# the others catch up within this delay.
SETTINGS_CACHE_TTL_SECONDS = float(os.getenv("SETTINGS_CACHE_TTL_SECONDS", "10"))

# ── Montage (render engine driven by a JSON scene) ──────────────────────────
# See docs/montage_scene_v1.md. Every limit can be set by an admin (orphee_admin_settings, keys
# "montage_*"); these are the fallbacks.

def _parse_canvas_formats(raw: str) -> tuple[tuple[int, int], ...]:
  """"1080x1920,1920x1080" -> ((1080, 1920), (1920, 1080))."""
  formats = []
  for item in raw.split(","):
    item = item.strip().lower()
    if item:
      width, height = item.split("x")
      formats.append((int(width), int(height)))
  return tuple(formats)


MONTAGE_CANVAS_FORMATS = _parse_canvas_formats(os.getenv("MONTAGE_CANVAS_FORMATS", "1080x1920,1920x1080"))
MONTAGE_CANVAS_FPS = tuple(int(f) for f in os.getenv("MONTAGE_CANVAS_FPS", "30").split(",") if f.strip())

MONTAGE_MAX_CLIPS              = int(os.getenv("MONTAGE_MAX_CLIPS", "10"))
# Rules of the Montage journey, published in GET /montage/config (`montage_rules`). The maximum number
# of extracts is MONTAGE_MAX_CLIPS (admin setting `montage_max_clips`). The ranking minimum applies
# when a render is LAUNCHED, never to a project being edited.
MONTAGE_RANKING_MIN_CLIPS        = int(os.getenv("MONTAGE_RANKING_MIN_CLIPS", "3"))
MONTAGE_VERTICAL_WARNING_SECONDS = int(os.getenv("MONTAGE_VERTICAL_WARNING_SECONDS", "180"))
MONTAGE_DEFAULT_PASSAGE_SECONDS  = int(os.getenv("MONTAGE_DEFAULT_PASSAGE_SECONDS", "30"))
# Sites the front ADVERTISES, for the three tools (`supported_sources`): "id:Label", comma-separated.
# It is not the list of accepted links (services/platform.py): TikTok and Instagram are accepted too.
SUPPORTED_SOURCES = [
  {"id": item.split(":", 1)[0].strip(), "label": item.split(":", 1)[-1].strip()}
  for item in os.getenv("SUPPORTED_SOURCES", "youtube:YouTube,twitch:Twitch").split(",") if item.strip()
]
MONTAGE_MAX_TOTAL_SECONDS      = float(os.getenv("MONTAGE_MAX_TOTAL_SECONDS", "600"))
MONTAGE_MAX_GLOBAL_TEXTS       = int(os.getenv("MONTAGE_MAX_GLOBAL_TEXTS", "10"))
MONTAGE_MAX_CLIP_TEXTS         = int(os.getenv("MONTAGE_MAX_CLIP_TEXTS", "5"))
MONTAGE_MAX_TEXT_LENGTH        = int(os.getenv("MONTAGE_MAX_TEXT_LENGTH", "200"))
# The typewriter effect renders one PNG per text prefix, hence a hard limit.
MONTAGE_MAX_TYPEWRITER_CHARS   = int(os.getenv("MONTAGE_MAX_TYPEWRITER_CHARS", "60"))
# Items visible in a ranked_list before it starts scrolling.
MONTAGE_RANKED_LIST_VISIBLE_ITEMS = int(os.getenv("MONTAGE_RANKED_LIST_VISIBLE_ITEMS", "5"))

# Fonts folder (registry in montage/fonts.py, and fontsdir of the ASS subtitles).
MONTAGE_FONTS_DIR = os.getenv("MONTAGE_FONTS_DIR", "/app/fonts")
# Previews are single PNG images rendered in the API process at low CPU priority: how many at once.
MONTAGE_PREVIEW_CONCURRENCY = int(os.getenv("MONTAGE_PREVIEW_CONCURRENCY", "1"))

# Translation of subtitles and titles uses its own model, by default the verify one. Rates stay at 0
# until configured.
GEMINI_TRANSLATE_MODEL = os.getenv("GEMINI_TRANSLATE_MODEL", "") or GEMINI_VERIFY_MODEL
GEMINI_TRANSLATE_INPUT_PRICE_PER_M  = float(os.getenv("GEMINI_TRANSLATE_INPUT_PRICE_PER_M", "") or GEMINI_VERIFY_INPUT_PRICE_PER_M)
GEMINI_TRANSLATE_OUTPUT_PRICE_PER_M = float(os.getenv("GEMINI_TRANSLATE_OUTPUT_PRICE_PER_M", "") or GEMINI_VERIFY_OUTPUT_PRICE_PER_M)
# Sentences sent per translation call.
TRANSLATE_BATCH_SIZE = int(os.getenv("TRANSLATE_BATCH_SIZE", "40"))

# Sources of a render: margin downloaded around each extract, and the largest gap between two
# extracts of one video that are still downloaded as a single segment.
MONTAGE_SEGMENT_MARGIN_SECONDS = float(os.getenv("MONTAGE_SEGMENT_MARGIN_SECONDS", "3"))
MONTAGE_SEGMENT_MERGE_GAP_SECONDS = float(os.getenv("MONTAGE_SEGMENT_MERGE_GAP_SECONDS", "30"))
# Highest resolution of the sources downloaded for a render.
MONTAGE_SOURCE_MAX_HEIGHT = int(os.getenv("MONTAGE_SOURCE_MAX_HEIGHT", "1080"))
# While the admin switch `kill_switch_renders` is on: delay before a render is picked up again.
MONTAGE_RENDERS_PAUSED_RETRY_SECONDS = float(os.getenv("MONTAGE_RENDERS_PAUSED_RETRY_SECONDS", "60"))


# ── Storage: retention, space reservation, quotas ───────────────────────────
# Files are caches that expire (docs/storage.md). Database rows about an account (projects, analyses,
# settings, credits, shares) are kept until the account is deleted; only technical TRACES age out, see
# TRACE_RETENTION_DAYS and docs/conservation.md. These values are
# FALLBACKS: an admin overrides them without redeploying (keys "storage_*", app/storage/settings.py).

# Retention periods, in hours or days.
STORAGE_SOURCE_FILES_TTL_HOURS      = float(os.getenv("STORAGE_SOURCE_FILES_TTL_HOURS", "48"))    # 720p proxy and audio, after the last access
STORAGE_FAILED_INTERMEDIATE_TTL_HOURS = float(os.getenv("STORAGE_FAILED_INTERMEDIATE_TTL_HOURS", "48"))  # intermediate files of a failed render
STORAGE_RENDER_TTL_DAYS             = float(os.getenv("STORAGE_RENDER_TTL_DAYS", "30"))          # final renders (clips, montages)
STORAGE_DOWNLOAD_TTL_DAYS           = float(os.getenv("STORAGE_DOWNLOAD_TTL_DAYS", "2"))         # plain downloads (2 days = 48 h)
MEDIA_URL_TTL_HOURS                 = float(os.getenv("MEDIA_URL_TTL_HOURS", "6"))               # lifetime of a signed playback URL
STORAGE_RENDER_EXPIRY_NOTICE_DAYS   = float(os.getenv("STORAGE_RENDER_EXPIRY_NOTICE_DAYS", "2")) # e-mail sent before expiry
STORAGE_ORPHAN_GRACE_HOURS          = float(os.getenv("STORAGE_ORPHAN_GRACE_HOURS", "24"))       # orphan files and folders

# Security and technical traces (admin journals, export events, e-mail links, closed sessions, search log,
# access requests that never became an account): deleted after this many days (6 months). 0 = keep.
TRACE_RETENTION_DAYS = int(os.getenv("TRACE_RETENTION_DAYS", "183"))

# An account over its storage quota (offer lowered, quota reduced by hand) is warned, then its oldest videos
# (pinned included) are removed after this many days. 0 = removed at once, without notice.
STORAGE_OVERAGE_GRACE_DAYS = int(os.getenv("STORAGE_OVERAGE_GRACE_DAYS", "7"))

# Periodic cleaner (a single one active, through an advisory lock).
STORAGE_CLEANER_INTERVAL_SECONDS    = float(os.getenv("STORAGE_CLEANER_INTERVAL_SECONDS", "900"))

# Space reservation: a margin that is never reserved, and disk usage thresholds (%) that first
# trigger an early purge, then block new tasks.
STORAGE_SAFETY_MARGIN_GB            = float(os.getenv("STORAGE_SAFETY_MARGIN_GB", "3"))
STORAGE_PURGE_THRESHOLD_PERCENT     = float(os.getenv("STORAGE_PURGE_THRESHOLD_PERCENT", "75"))
STORAGE_BLOCK_THRESHOLD_PERCENT     = float(os.getenv("STORAGE_BLOCK_THRESHOLD_PERCENT", "85"))
STORAGE_RESERVATION_RETRY_SECONDS   = float(os.getenv("STORAGE_RESERVATION_RETRY_SECONDS", "60"))
STORAGE_ALERT_DEDUP_SECONDS         = float(os.getenv("STORAGE_ALERT_DEDUP_SECONDS", "21600"))   # at most one admin alert every 6 h

# Space estimate of a task, in MB per minute of video, from measured sizes (docs/storage.md:
# 1080x1920 render ≈ 46-53, 720p proxy ≈ 8.7, 360p ≈ 3.7, audio ≈ 0.24), rounded up on purpose.
STORAGE_MB_PER_MIN_RENDER           = float(os.getenv("STORAGE_MB_PER_MIN_RENDER", "55"))
STORAGE_MB_PER_MIN_PROXY_720P       = float(os.getenv("STORAGE_MB_PER_MIN_PROXY_720P", "12"))
STORAGE_MB_PER_MIN_LOWRES_360P      = float(os.getenv("STORAGE_MB_PER_MIN_LOWRES_360P", "5"))
STORAGE_MB_PER_MIN_AUDIO            = float(os.getenv("STORAGE_MB_PER_MIN_AUDIO", "0.5"))
STORAGE_MB_PER_MIN_SOURCE_1080P     = float(os.getenv("STORAGE_MB_PER_MIN_SOURCE_1080P", "30"))  # 1080p segments downloaded by a render
# Transcoding goes through temporary files, hence a working factor.
STORAGE_WORKING_FACTOR              = float(os.getenv("STORAGE_WORKING_FACTOR", "1.5"))

# Per-user quota (GB) for the files kept on the server. It never blocks: the oldest are evicted.
# Can be overridden per user.
STORAGE_USER_QUOTA_GB               = float(os.getenv("STORAGE_USER_QUOTA_GB", "2"))
STORAGE_EVICTION_MIN_AGE_HOURS      = float(os.getenv("STORAGE_EVICTION_MIN_AGE_HOURS", "24"))   # never evict anything more recent
# Renders per user and per day, 0 = unlimited.
RENDER_DAILY_LIMIT                  = int(os.getenv("RENDER_DAILY_LIMIT", "0"))
# ── Pins, projects, tracking, YouTube search, credits (orphee/docs/projects.md) ──

def _env(name: str, default, cast=int):
  """An environment variable cast to `cast`; one left EMPTY in .env takes its default."""
  return cast(os.getenv(name) or default)


# Pinned videos never expire, but still count toward the quota, which may evict them (oldest first).
# Maximum per user; 0 disables pinning. The admin can change it.
STORAGE_MAX_PINNED_VIDEOS = _env("STORAGE_MAX_PINNED_VIDEOS", 10)

# Projects: limits checked by the server and exposed to the front by GET /montage/config.
PROJECT_MAX_PER_USER = _env("PROJECT_MAX_PER_USER", 500)  # non-archived projects
PROJECT_MAX_SOURCES = _env("PROJECT_MAX_SOURCES", 20)  # active sources per project
PROJECT_MAX_SELECTIONS = _env("PROJECT_MAX_SELECTIONS", 100)  # active selections per project
PROJECT_MAX_SEGMENTS = _env("PROJECT_MAX_SEGMENTS", 20)  # passages per selection
PROJECT_STATE_MAX_BYTES = _env("PROJECT_STATE_MAX_BYTES", 64 * 1024)  # one step state
PROJECT_SCENE_MAX_BYTES = _env("PROJECT_SCENE_MAX_BYTES", 512 * 1024)  # one scene draft
PROJECT_TITLE_MAX_LENGTH = _env("PROJECT_TITLE_MAX_LENGTH", 100)

# Tracking: "my tasks" shows the active ones plus those finished less than N hours ago.
# ── Account ──────────────────────────────────────────────────────────────────
PASSWORD_MIN_LENGTH = _env("PASSWORD_MIN_LENGTH", 8)
PASSWORD_RESET_TTL_MINUTES = _env("PASSWORD_RESET_TTL_MINUTES", 60)
EMAIL_CHANGE_TTL_MINUTES = _env("EMAIL_CHANGE_TTL_MINUTES", 1440)
# Login: after this many wrong passwords on one account from one address, that pair waits this long.
LOGIN_MAX_FAILURES = _env("LOGIN_MAX_FAILURES", 5)
LOGIN_PAUSE_SECONDS = _env("LOGIN_PAUSE_SECONDS", 180)
# Per hour: per caller address on the public routes, and per account for the mails sent.
PASSWORD_RESET_LIMIT_PER_HOUR = _env("PASSWORD_RESET_LIMIT_PER_HOUR", 5)
ACCESS_REQUEST_LIMIT_PER_HOUR = _env("ACCESS_REQUEST_LIMIT_PER_HOUR", 5)
# Front pages the mailed links open (APP_URL + path + ?token=).
PASSWORD_RESET_PATH = os.getenv("PASSWORD_RESET_PATH", "/reset-password")
EMAIL_CONFIRM_PATH = os.getenv("EMAIL_CONFIRM_PATH", "/confirm-email")
# `last_seen_at` of a device is rewritten at most this often.
SESSION_TOUCH_SECONDS = _env("SESSION_TOUCH_SECONDS", 60)

# ── Filmstrip of a source (choosing a passage) ───────────────────────────────
FILMSTRIP_FRAMES = _env("FILMSTRIP_FRAMES", 60)
FILMSTRIP_FRAME_WIDTH = _env("FILMSTRIP_FRAME_WIDTH", 160)

# ── Service status (GET /status) ─────────────────────────────────────────────
STATUS_CHECK_INTERVAL_SECONDS = _env("STATUS_CHECK_INTERVAL_SECONDS", 60)
STATUS_HISTORY_DAYS = _env("STATUS_HISTORY_DAYS", 30)
STATUS_CACHE_SECONDS = _env("STATUS_CACHE_SECONDS", 30)
# A worker silent for longer is considered stopped; it writes every STATUS_HEARTBEAT_SECONDS.
STATUS_HEARTBEAT_SECONDS = _env("STATUS_HEARTBEAT_SECONDS", 30)
STATUS_WORKER_STALE_SECONDS = _env("STATUS_WORKER_STALE_SECONDS", 120)
# "Degraded": that many tasks of a kind ended in the window and ALL failed, or one waits too long.
STATUS_FAILURE_WINDOW_MINUTES = _env("STATUS_FAILURE_WINDOW_MINUTES", 60)
STATUS_FAILED_TASKS_DEGRADED = _env("STATUS_FAILED_TASKS_DEGRADED", 3)
STATUS_QUEUE_WAIT_DEGRADED_SECONDS = _env("STATUS_QUEUE_WAIT_DEGRADED_SECONDS", 900)

# Lifetime of the signed addresses an ADMINISTRATOR gets for another account's videos.
ADMIN_MEDIA_URL_TTL_MINUTES = _env("ADMIN_MEDIA_URL_TTL_MINUTES", 15)

# ── Data archive of an account (POST /me/data-export) ────────────────────────
DATA_EXPORT_TTL_DAYS = _env("DATA_EXPORT_TTL_DAYS", 7)
DATA_EXPORT_URL_TTL_MINUTES = _env("DATA_EXPORT_URL_TTL_MINUTES", 5)
DATA_EXPORT_MIN_INTERVAL_HOURS = _env("DATA_EXPORT_MIN_INTERVAL_HOURS", 24)   # after a successful archive
DATA_EXPORT_MAX_PER_DAY = _env("DATA_EXPORT_MAX_PER_DAY", 3)                  # failed requests included
DATA_EXPORT_MAX_ATTEMPTS = _env("DATA_EXPORT_MAX_ATTEMPTS", 3)
DATA_EXPORT_MAX_WAIT_HOURS = _env("DATA_EXPORT_MAX_WAIT_HOURS", 24)           # waiting for disk space, then failed
DATA_EXPORT_RESERVED_MB = _env("DATA_EXPORT_RESERVED_MB", 200)
DATA_EXPORT_PASSWORD_TRIES_PER_HOUR = _env("DATA_EXPORT_PASSWORD_TRIES_PER_HOUR", 10)

# ── Plain downloads ──────────────────────────────────────────────────────────
# Longest download, whole or one passage. A longer video (or one of unknown duration) needs a passage.
ADMIN_TASKS_MAX_ITEMS = _env("ADMIN_TASKS_MAX_ITEMS", 100)   # GET /admin/users/{id}/tasks
# Reading a link (preview, check, launch): time limit, readings at once for the whole server process,
# and for the PUBLIC preview: calls per minute and per address, and readings at once.
LINK_READ_TIMEOUT_SECONDS = _env("LINK_READ_TIMEOUT_SECONDS", 45)
LINK_READ_CONCURRENCY = _env("LINK_READ_CONCURRENCY", 4)
PREVIEW_LIMIT_PER_MINUTE = _env("PREVIEW_LIMIT_PER_MINUTE", 20)
PREVIEW_CONCURRENCY = _env("PREVIEW_CONCURRENCY", 2)
DOWNLOAD_MAX_FULL_SECONDS = _env("DOWNLOAD_MAX_FULL_SECONDS", 3600)
# Total duration of one account's downloads queued or running (administrators included).
DOWNLOAD_MAX_TOTAL_SECONDS = _env("DOWNLOAD_MAX_TOTAL_SECONDS", 10800)
# A whole video whose duration the platform does not give (Instagram only): the download is stopped
# past this size or this time; its duration is then measured on the file (limit above).
DOWNLOAD_UNKNOWN_MAX_MB = _env("DOWNLOAD_UNKNOWN_MAX_MB", 500)
DOWNLOAD_UNKNOWN_TIMEOUT_SECONDS = _env("DOWNLOAD_UNKNOWN_TIMEOUT_SECONDS", 600)
# Downloads queued or running at once per account (admin setting `download_max_active_per_user`).
DOWNLOAD_MAX_ACTIVE_PER_USER = _env("DOWNLOAD_MAX_ACTIVE_PER_USER", 10)

TRACKING_RECENT_HOURS = _env("TRACKING_RECENT_HOURS", 24, float)
TRACKING_ACTIVE_MAX_ITEMS = _env("TRACKING_ACTIVE_MAX_ITEMS", 50)
TRACKING_HISTORY_DAYS = _env("TRACKING_HISTORY_DAYS", 7, float)
# Time-left estimate: the median duration of the latest TRACKING_ETA_SAMPLE successful tasks of the same
# kind (re-read at most every TRACKING_ETA_CACHE_SECONDS); with no history, the kind's default duration.
TRACKING_ETA_SAMPLE = _env("TRACKING_ETA_SAMPLE", 20)
TRACKING_ETA_CACHE_SECONDS = _env("TRACKING_ETA_CACHE_SECONDS", 60, float)

# YouTube search (yt-dlp ytsearch through the Pi's proxy).
YOUTUBE_SEARCH_CACHE_TTL_HOURS = _env("YOUTUBE_SEARCH_CACHE_TTL_HOURS", 24, float)  # admin setting youtube_search_cache_ttl_hours
YOUTUBE_SEARCH_USER_LIMIT_PER_HOUR = _env("YOUTUBE_SEARCH_USER_LIMIT_PER_HOUR", 30)  # real searches per user and hour; 0 = unlimited
YOUTUBE_SEARCH_PAGE_SIZE = _env("YOUTUBE_SEARCH_PAGE_SIZE", 10)
YOUTUBE_SEARCH_MAX_RESULTS = _env("YOUTUBE_SEARCH_MAX_RESULTS", 50)  # per query, "see more" included
YOUTUBE_SEARCH_COOLDOWN_SECONDS = _env("YOUTUBE_SEARCH_COOLDOWN_SECONDS", 30, float)  # pause after a failed Pi connection
YOUTUBE_SEARCH_TIMEOUT_SECONDS = _env("YOUTUBE_SEARCH_TIMEOUT_SECONDS", 30, float)  # longest a yt-dlp call may take

# Credits: what the front shows as the cost of an AI analysis (consumption is 1 per successful analysis, see clipper_store).
CLIPPER_ANALYSIS_CREDITS_PER_MINUTE = _env("CLIPPER_ANALYSIS_CREDITS_PER_MINUTE", 2)   # per minute analysed, rounded up
