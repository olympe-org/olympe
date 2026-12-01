"""YouTube search (yt-dlp `ytsearch` through the Pi's proxy) with a PostgreSQL cache, "see more
results" pagination, a per-user limit, and a pasted link (YouTube, Twitch, TikTok) that returns the
video's metadata directly instead of searching.

- Cache: key = normalized query; lifetime = admin setting `youtube_search_cache_ttl_hours` (24 h by
  default), read at every lookup. A cached page costs no yt-dlp call; "see more" only fetches what is missing.
- Limit: `youtube_search_user_limit_per_hour` REAL searches per hour and user (0 = unlimited, admins
  exempt); cache hits do not count.
- Pi offline: never a burst of failures. With the Pi's circuit breaker open, or a recent connection
  failure (a pause of YOUTUBE_SEARCH_COOLDOWN_SECONDS), the answer is an immediate `SEARCH_UNAVAILABLE`
  without launching yt-dlp; an expired cache entry is served as a fallback (`stale: true`) instead of an
  error. Connection failures feed the Pi's shared circuit breaker (services/pi_circuit_breaker.py).
See orphee/docs/projects.md ("Recherche YouTube")."""
import asyncio
import math
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from psycopg.types.json import Jsonb

from . import admin_settings, config, pg, task_queue
from .services import yt_dlp
from .services.clipper_errors import ClipperError, map_read_error
from .services.pi_circuit_breaker import PI_CONNECTIVITY_ERROR_PATTERN, record_pi_download_outcome
from .services.platform import detect_platform, normalize_url
from .youtube_results import covers, entry_to_item, link_of, normalize_query, page_slice, published_at  # noqa: F401 (re-exported)

SEARCH_UNAVAILABLE = "SEARCH_UNAVAILABLE"
SEARCH_LIMIT_REACHED = "SEARCH_LIMIT_REACHED"
SETTING_CACHE_TTL = "youtube_search_cache_ttl_hours"
SETTING_USER_LIMIT = "youtube_search_user_limit_per_hour"

LINK_PLATFORMS = ("youtube", "twitch", "tiktok")
_RETRY_HINT = "colle directement le lien de la vidéo"
_MAX_LOCKS = 1000

# Local pause after a failed connection to the Pi (monotonic clock): stops us relaunching yt-dlp on
# every request while the Pi is unreachable.
_cooldown_until = 0.0
_locks: dict[str, asyncio.Lock] = {}  # one per query, so identical searches run one at a time


class SearchError(ClipperError):
  """A search error: `{code, message, action, retry_after_seconds?}`."""

  def __init__(self, code: str, message: str, action: Optional[str] = None, retry_after_seconds: Optional[int] = None):
    super().__init__(code, message, action)
    self.retry_after_seconds = retry_after_seconds

  def to_dict(self) -> dict:
    out = super().to_dict()
    if self.retry_after_seconds is not None:
      out["retry_after_seconds"] = self.retry_after_seconds
    return out


def _response(mode: str, query: str, items: list[dict], page: int, page_size: int, has_more: bool, *,
              cached: bool, stale: bool = False, fetched_at: Optional[datetime] = None) -> dict:
  return {"mode": mode, "query": query, "items": items, "page": page, "page_size": page_size, "has_more": has_more,
          "cached": cached, "stale": stale, "fetched_at": fetched_at}


# ── Cache and per-user limit ─────────────────────────────────────────────────

async def _cache_row(key: str) -> Optional[dict]:
  return await pg.fetch_one("SELECT * FROM orphee_youtube_search_cache WHERE query_key = %s", (key,))


async def _cache_store(key: str, query: str, results: list[dict], exhausted: bool) -> None:
  await pg.fetch_one(
    "INSERT INTO orphee_youtube_search_cache (query_key, query, results, exhausted) VALUES (%s, %s, %s, %s) "
    "ON CONFLICT (query_key) DO UPDATE SET results = EXCLUDED.results, exhausted = EXCLUDED.exhausted, fetched_at = now()",
    (key, query, Jsonb(results), exhausted))


async def _cache_ttl() -> timedelta:
  hours = await admin_settings.get_effective(SETTING_CACHE_TTL, config.YOUTUBE_SEARCH_CACHE_TTL_HOURS)
  return timedelta(hours=float(hours))


async def _check_user_limit(user: dict, key: str) -> None:
  """Refuse when the user already ran their limit of REAL searches this hour, else record this one.

  Admin accounts are exempt."""
  if user.get("is_admin"):
    return

  limit = int(await admin_settings.get_effective(SETTING_USER_LIMIT, config.YOUTUBE_SEARCH_USER_LIMIT_PER_HOUR))
  if limit > 0:
    row = await pg.fetch_one(
      "SELECT count(*) AS n, min(created_at) AS oldest FROM orphee_youtube_search_log "
      "WHERE user_id = %s AND created_at > now() - interval '1 hour'", (str(user["id"]),))
    if row["n"] >= limit:
      wait = max(1, math.ceil((row["oldest"] + timedelta(hours=1) - datetime.now(timezone.utc)).total_seconds()))
      raise SearchError(
        SEARCH_LIMIT_REACHED, f"Tu as lancé {limit} recherches cette heure-ci.",
        action=f"Réessaie dans {max(1, math.ceil(wait / 60))} min, ou {_RETRY_HINT}.",
        retry_after_seconds=wait)

  await pg.fetch_one("INSERT INTO orphee_youtube_search_log (user_id, query_key) VALUES (%s, %s)", (str(user["id"]), key))


# ── Is the Pi reachable? ─────────────────────────────────────────────────────

def _unavailable(retry_after: Optional[int] = None) -> SearchError:
  return SearchError(
    SEARCH_UNAVAILABLE, "La recherche YouTube est momentanément indisponible.",
    action=f"Réessaie dans quelques minutes, ou {_RETRY_HINT}.", retry_after_seconds=retry_after)


async def _pi_unavailable_for() -> Optional[int]:
  """Seconds before retrying when the Pi is known to be offline (local pause, or the shared circuit
  breaker open), else None. Without a configured proxy the Pi is not involved."""
  remaining = _cooldown_until - time.monotonic()
  if remaining > 0:
    return math.ceil(remaining)
  if not os.getenv("YTDLP_PROXY"):
    return None

  breaker = await task_queue.get_circuit_breaker_state(task_queue.RESOURCE_PI_DOWNLOAD)
  if breaker and breaker["state"] == "open" and breaker.get("opened_at"):
    left = config.PI_CIRCUIT_BREAKER_OPEN_SECONDS - (datetime.now(timezone.utc) - breaker["opened_at"]).total_seconds()
    if left > 0:
      return math.ceil(left)
  return None


async def _record_outcome(ok: bool, message: Optional[str] = None) -> None:
  """Tell the shared circuit breaker how the call went, and start the local pause on a connection failure."""
  global _cooldown_until
  if not ok and message and PI_CONNECTIVITY_ERROR_PATTERN.search(message):
    _cooldown_until = time.monotonic() + config.YOUTUBE_SEARCH_COOLDOWN_SECONDS
  await record_pi_download_outcome(bool(os.getenv("YTDLP_PROXY")), ok, message)


# ── Pasted link ──────────────────────────────────────────────────────────────

async def _lookup_link(url: str) -> dict:
  """The metadata of a pasted link, without searching."""
  url = normalize_url(url)
  platform = detect_platform(url)
  if platform not in LINK_PLATFORMS:
    raise ClipperError("SOURCE_UNSUPPORTED", "Ce lien n'est pas pris en charge.", action="Colle un lien YouTube, Twitch ou TikTok.")

  through_proxy = platform in config.YTDLP_PROXY_PLATFORMS
  try:
    info = await yt_dlp.get_source_info(url, apply_proxy=through_proxy)
  except RuntimeError as e:
    if through_proxy:
      await _record_outcome(False, str(e))
    print(f"[yt-dlp] lecture du lien impossible : {e}")
    raise map_read_error(str(e))
  if through_proxy:
    await _record_outcome(True)
  if info["is_live"]:
    raise ClipperError("SOURCE_UNSUPPORTED", "Les lives en cours ne sont pas pris en charge.")

  duration = info.get("duration")
  item = {
    "id": info.get("id"), "title": info["title"], "channel": info["channel_name"],
    "duration_seconds": int(duration) if duration else None,
    "view_count": info.get("view_count"), "published_at": published_at(info),
    "thumbnail_url": info["thumbnail"], "url": info["webpage_url"], "platform": platform,
    "requires_range": bool(duration and duration > config.CLIPPER_MAX_ANALYSIS_SECONDS),
  }
  return _response("link", url, [item], 1, 1, False, cached=False)


# ── Search ───────────────────────────────────────────────────────────────────

class _Page:
  """One requested page of one query, with the cache rules that apply to it."""

  def __init__(self, query: str, page: int, page_size: int, ttl: timedelta):
    self.query, self.page, self.page_size, self.ttl = query, page, page_size, ttl
    self.key = normalize_query(query)
    self.max_results = config.YOUTUBE_SEARCH_MAX_RESULTS
    self.end = page * page_size

  def is_fresh(self, row: Optional[dict]) -> bool:
    return row is not None and datetime.now(timezone.utc) - row["fetched_at"] < self.ttl

  def can_answer(self, row: Optional[dict]) -> bool:
    return row is not None and covers(row["results"], row["exhausted"], self.page, self.page_size, self.max_results)

  def serve(self, row: dict, *, stale: bool = False, cached: bool = True) -> dict:
    items, has_more = page_slice(row["results"], self.page, self.page_size)
    return _response("search", self.query, items, self.page, self.page_size, has_more,
                     cached=cached, stale=stale, fetched_at=row["fetched_at"])

  def empty(self) -> dict:
    return _response("search", self.query, [], self.page, self.page_size, False, cached=True)

  def past_maximum(self) -> bool:
    return self.end - self.page_size >= self.max_results

  def serve_stale_or_raise(self, row: Optional[dict], error: SearchError) -> dict:
    """An expired but sufficient cache entry is served as a fallback (`stale`); otherwise the error."""
    if self.can_answer(row):
      return self.serve(row, stale=True)
    raise error


async def _fetch_and_cache(request: _Page, user: dict, row: Optional[dict]) -> dict:
  """Run the real search (the caller holds the query's lock) and cache what it returns."""
  wait = await _pi_unavailable_for()
  if wait is not None:
    return request.serve_stale_or_raise(row, _unavailable(wait))
  await _check_user_limit(user, request.key)

  count = min(request.max_results, request.end + 1)  # one extra, to know whether a next page exists
  try:
    entries = await yt_dlp.search_entries(request.query, count, config.YOUTUBE_SEARCH_TIMEOUT_SECONDS)
  except RuntimeError as e:
    await _record_outcome(False, str(e))
    return request.serve_stale_or_raise(row, _unavailable(await _pi_unavailable_for()))
  await _record_outcome(True)

  results = [entry_to_item(entry) for entry in entries if entry.get("id")]
  exhausted = len(entries) < count
  await _cache_store(request.key, request.query, results, exhausted)
  fresh_row = {"results": results, "exhausted": exhausted, "fetched_at": datetime.now(timezone.utc)}
  return request.serve(fresh_row, cached=False)


async def search(user: dict, query: str, page: int = 1, page_size: Optional[int] = None) -> dict:
  """One page of results for `query`, or the metadata of a pasted link.

  Raises SearchError (SEARCH_UNAVAILABLE, SEARCH_LIMIT_REACHED), or ClipperError for a link."""
  query = query.strip()
  link = link_of(query)
  if link:
    return await _lookup_link(link)

  request = _Page(query, page, page_size or config.YOUTUBE_SEARCH_PAGE_SIZE, await _cache_ttl())

  row = await _cache_row(request.key)
  if request.is_fresh(row) and request.can_answer(row):
    return request.serve(row)
  if request.past_maximum():  # beyond the maximum there is nothing left to show
    return request.empty()

  if len(_locks) > _MAX_LOCKS:  # locks of old queries: start afresh
    _locks.clear()
  async with _locks.setdefault(request.key, asyncio.Lock()):  # one real search per query at a time
    row = await _cache_row(request.key)  # another request may have filled it while we waited
    if request.is_fresh(row) and request.can_answer(row):
      return request.serve(row)
    return await _fetch_and_cache(request, user, row)
